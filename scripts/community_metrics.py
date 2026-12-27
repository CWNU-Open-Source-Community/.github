"""Render the community's public GitHub activity and a named WakaTime account."""

import argparse
import base64
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from html import escape
import json
import math
import os
from pathlib import Path
import re
import subprocess
import urllib.error
import urllib.parse
import urllib.request


ORG = "CWNU-Open-Source-Community"
TZ = timezone(timedelta(hours=8))


def request(url, token=None, payload=None):
    headers = {"User-Agent": "CWNU-Community-Metrics", "Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None if payload is None else json.dumps(payload).encode()
    if data is not None:
        headers["Content-Type"] = "application/json"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers), timeout=60) as response:
            body = response.read()
            return response.status, json.loads(body) if body else None
    except urllib.error.HTTPError as error:
        detail = ""
        if urllib.parse.urlsplit(url).hostname == "api.wakatime.com":
            try:
                result = json.loads(error.read())
                message = result.get("error") or result.get("errors") or result.get("message")
                detail = ": " + json.dumps(message, ensure_ascii=True)[:500]
                if token:
                    detail = detail.replace(token, "[redacted]")
            except (ValueError, AttributeError):
                pass
        raise RuntimeError(f"HTTP {error.code}: {urllib.parse.urlsplit(url).path}{detail}") from None


class GitHub:
    def __init__(self, token):
        self.token = token

    def rest(self, path):
        return request(f"https://api.github.com/{path}", self.token)[1]

    def pages(self, path):
        result = []
        separator = "&" if "?" in path else "?"
        page = 1
        while True:
            batch = self.rest(f"{path}{separator}per_page=100&page={page}")
            if not isinstance(batch, list):
                raise RuntimeError(f"Expected a list from {path}")
            result.extend(batch)
            if len(batch) < 100:
                return result
            page += 1

    def graphql(self, query, **variables):
        result = request("https://api.github.com/graphql", self.token, {"query": query, "variables": variables})[1]
        if result.get("errors"):
            raise RuntimeError("GitHub GraphQL: " + "; ".join(item["message"] for item in result["errors"]))
        return result["data"]


def repository_activity(api, repo, since):
    owner, name = repo["full_name"].split("/")
    metadata = api.graphql("""
      query($owner:String!,$name:String!) {
        repository(owner:$owner,name:$name) {
          isPrivate releases { totalCount } watchers { totalCount }
          defaultBranchRef { target { ... on Commit { history { totalCount } } } }
        }
      }
    """, owner=owner, name=name)["repository"]
    if metadata["isPrivate"]:
        raise RuntimeError("Only public repositories may be included")
    branch = metadata["defaultBranchRef"]
    total_commits = branch["target"]["history"]["totalCount"] if branch else 0
    days = Counter()
    if branch:
        cursor = None
        while True:
            connection = api.graphql("""
              query($owner:String!,$name:String!,$since:GitTimestamp!,$cursor:String) {
                repository(owner:$owner,name:$name) { defaultBranchRef { target { ... on Commit {
                  history(first:100,since:$since,after:$cursor) {
                    nodes { committedDate } pageInfo { hasNextPage endCursor }
                  }
                } } } }
              }
            """, owner=owner, name=name, since=since, cursor=cursor)["repository"]["defaultBranchRef"]["target"]["history"]
            for item in connection["nodes"]:
                day = datetime.fromisoformat(item["committedDate"].replace("Z", "+00:00")).astimezone(TZ).date()
                days[day.isoformat()] += 1
            if not connection["pageInfo"]["hasNextPage"]:
                break
            cursor = connection["pageInfo"]["endCursor"]
    counters = {"commits": total_commits, "issues": 0, "prs": 0, "reviewed": 0, "comments": 0}
    for field in ("issues", "pullRequests"):
        cursor = None
        while True:
            reviews = "reviews(states:[APPROVED,CHANGES_REQUESTED,COMMENTED,DISMISSED]) { totalCount }" if field == "pullRequests" else ""
            connection = api.graphql("""
              query($owner:String!,$name:String!,$cursor:String) {
                repository(owner:$owner,name:$name) {
                  FIELD(first:100,after:$cursor) {
                    totalCount nodes { comments { totalCount } REVIEWS }
                    pageInfo { hasNextPage endCursor }
                  }
                }
              }
            """.replace("FIELD", field).replace("REVIEWS", reviews), owner=owner, name=name, cursor=cursor)["repository"][field]
            counters["prs" if field == "pullRequests" else "issues"] = connection["totalCount"]
            counters["comments"] += sum(item["comments"]["totalCount"] for item in connection["nodes"])
            counters["reviewed"] += sum(item.get("reviews", {}).get("totalCount", 0) > 0 for item in connection["nodes"])
            if not connection["pageInfo"]["hasNextPage"]:
                break
            cursor = connection["pageInfo"]["endCursor"]
    return {"name": name, "days": dict(days), "activity": counters, **metadata}


def external_contributions(api, members):
    totals = defaultdict(lambda: {"commits": 0, "prs": 0})
    for member in members:
        collection = api.graphql("""
          query($login:String!) { user(login:$login) { contributionsCollection {
            commitContributionsByRepository(maxRepositories:100) {
              repository { isPrivate owner { __typename login } } contributions { totalCount }
            }
            pullRequestContributionsByRepository(maxRepositories:100) {
              repository { isPrivate owner { __typename login } } contributions { totalCount }
            }
          } } }
        """, login=member["login"])["user"]["contributionsCollection"]
        for field, metric in (("commitContributionsByRepository", "commits"), ("pullRequestContributionsByRepository", "prs")):
            for item in collection[field]:
                repo = item["repository"]
                owner = repo["owner"]
                if not repo["isPrivate"] and owner["__typename"] == "Organization" and owner["login"].lower() != ORG.lower():
                    totals[owner["login"]][metric] += item["contributions"]["totalCount"]
    return sorted(({"name": key, **value} for key, value in totals.items()), key=lambda item: item["commits"] + item["prs"], reverse=True)[:8]


def public_member_profiles(api, members):
    following, starred, watching, organizations = {}, {}, {}, {}
    for member in members:
        login = member["login"]
        for item in api.pages(f"users/{login}/following"):
            following[item["login"].lower()] = item
        for item in api.pages(f"users/{login}/starred"):
            if not item["private"]:
                starred[item["full_name"].lower()] = item
        for item in api.pages(f"users/{login}/orgs"):
            organizations[item["login"].lower()] = item
        cursor = None
        while True:
            connection = api.graphql("""
              query($login:String!,$cursor:String) { user(login:$login) {
                watching(first:100,after:$cursor) {
                  nodes { nameWithOwner isPrivate } pageInfo { hasNextPage endCursor }
                }
              } }
            """, login=login, cursor=cursor)["user"]["watching"]
            for item in connection["nodes"]:
                if not item["isPrivate"]:
                    watching[item["nameWithOwner"].lower()] = item
            if not connection["pageInfo"]["hasNextPage"]:
                break
            cursor = connection["pageInfo"]["endCursor"]
    return {"following": list(following.values()), "starred": len(starred), "watching": len(watching), "organizations": len(organizations)}


def avatar(url):
    # Avatar requests never receive a GitHub or WakaTime credential.
    if urllib.parse.urlsplit(url).hostname != "avatars.githubusercontent.com":
        raise RuntimeError("Unexpected avatar host")
    separator = "&" if "?" in url else "?"
    with urllib.request.urlopen(f"{url}{separator}s=64", timeout=30) as response:
        content_type = response.headers.get_content_type()
        return f"data:{content_type};base64," + base64.b64encode(response.read()).decode()


def wakatime(token):
    if not token:
        return {"state": "not-connected", "label": "Qiyuanqiii"}
    status, result = request("https://api.wakatime.com/api/v1/users/current/stats/last_year", token)
    if status == 202 or result.get("data", {}).get("is_up_to_date") is False:
        return {"state": "processing", "label": "Qiyuanqiii"}
    stats = result["data"]
    return {
        "state": "ready", "label": "Qiyuanqiii",
        "total_seconds": stats["total_seconds_including_other_language"],
        "daily_average": stats["daily_average_including_other_language"],
        "languages": stats.get("languages", []), "editors": stats.get("editors", []),
        "operating_systems": stats.get("operating_systems", []),
    }


def collect(api, waka_token, now=None):
    now = now or datetime.now(TZ)
    personal_wakatime = wakatime(waka_token)
    start = now.date() - timedelta(days=181)
    since = datetime.combine(start, datetime.min.time(), TZ).isoformat()
    repositories = [repo for repo in api.pages(f"orgs/{ORG}/repos?type=public") if not repo["fork"]]
    members = api.pages(f"orgs/{ORG}/public_members")
    followers = api.pages(f"users/{ORG}/followers")
    profiles = public_member_profiles(api, members)
    following = profiles["following"]
    social = api.graphql("""
      query($login:String!) { organization(login:$login) {
        packages { totalCount }
        sponsorshipsAsMaintainer { totalCount } sponsorshipsAsSponsor { totalCount }
      } }
    """, login=ORG)["organization"]
    with ThreadPoolExecutor(max_workers=4) as pool:
        activity = list(pool.map(lambda repo: repository_activity(api, repo, since), repositories))
        pictures = list(pool.map(avatar, [item["avatar_url"] for item in followers[:12]]))
    days, counts = Counter(), Counter()
    for item in activity:
        days.update(item["days"])
        counts.update(item["activity"])
    notable = external_contributions(api, members)
    for item in notable:
        item["avatar"] = avatar(api.rest(f'users/{item["name"]}')["avatar_url"])
    licenses = Counter(repo["license"]["spdx_id"] for repo in repositories if repo.get("license") and repo["license"]["spdx_id"] != "NOASSERTION")
    return {
        "generated_at": now.isoformat(), "start": start.isoformat(),
        "followers": followers, "following": following, "members": members,
        "people_avatars": pictures, "public_members": len(members), "social": social,
        "starred": profiles["starred"], "watching": profiles["watching"],
        "organizations": profiles["organizations"], "repositories": len(repositories),
        "stars": sum(repo["stargazers_count"] for repo in repositories),
        "forks": sum(repo["forks_count"] for repo in repositories),
        "watchers": sum(item["watchers"]["totalCount"] for item in activity),
        "releases": sum(item["releases"]["totalCount"] for item in activity),
        "size_kb": sum(repo["size"] for repo in repositories),
        "license": licenses.most_common(1)[0][0] if licenses else None,
        "activity": dict(counts), "days": dict(days),
        "active_repositories": sum(bool(item["days"]) for item in activity),
        "notable": notable,
        "wakatime": personal_wakatime,
    }


def streaks(days, today, start):
    values = [days.get((start + timedelta(days=i)).isoformat(), 0) for i in range((today - start).days + 1)]
    best = run = 0
    for count in values:
        run = run + 1 if count else 0
        best = max(best, run)
    cursor = today if values[-1] else today - timedelta(days=1)
    current = 0
    while cursor >= start and days.get(cursor.isoformat(), 0):
        current += 1
        cursor -= timedelta(days=1)
    return current, best, max(values, default=0), sum(values) / len(values)


ASSETS = Path(__file__).resolve().parent
PORTRAITS = json.loads((ASSETS / "member-avatars.json").read_text(encoding="utf-8"))

STYLE = """<style>
svg{--paper:#f5f5f7;--ink:#161619;--rule:#dedee2;--link:#0066c6;--muted:#636368}
@media(prefers-color-scheme:dark){
svg{--paper:#161b22;--ink:#f0f3f6;--rule:#343b45;--link:#79b8ff;--muted:#acb6c1}}
text{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei","Noto Sans CJK SC",sans-serif}
</style>"""


def illustration(width, height, title, parts):
    return "\n".join([
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" '
        'role="img" aria-labelledby="title" lang="zh-CN">',
        f'<title id="title">{escape(title)}</title>', STYLE,
        '<rect width="100%" height="100%" fill="var(--paper)"/>',
        *parts, '</svg>', '',
    ])


def portrait(x, y, size, uri):
    key = f"portrait-{x}-{y}"
    r = size // 2
    return (f'<g transform="translate({x} {y})"><clipPath id="{key}"><circle r="{r}"/></clipPath>'
            f'<image x="{-r}" y="{-r}" width="{size}" height="{size}" clip-path="url(#{key})" href="{escape(uri)}"/>'
            f'<circle r="{r-.5}" fill="none" stroke="var(--ink)" opacity=".12"/></g>')


def render(data, narrow=False):
    """Only the selected portraits belong on the homepage, in their original order."""
    width, height = (340, 156) if narrow else (846, 100)
    center = 28 if narrow else 50
    right = width - 18
    # GitHub's sidebar can put either picture at a tablet-sized rendered width.
    if narrow:
        responsive = """@media(min-width:400px){
.members{font-size:12.5px}.stats{font-size:11.5px}
text{transform:translateY(-1px)}
.arrow{transform-box:fill-box;transform-origin:center;transform:scale(.8)}
g>image,g>circle{transform:scale(.9)}}"""
    else:
        responsive = """@media(max-width:700px){
.members{font-size:22px}.stats{font-size:20px}
text{transform:translateY(1px)}}"""
    parts = [
        f'<style>{responsive}</style>',
        f'<path d="M18 .5H{right}M18 {height-.5}H{right}" stroke="var(--rule)"/>',
        f'<text class="members" x="18" y="{center+6}" fill="var(--ink)" font-size="{16 if narrow else 18}" font-weight="600">组织成员</text>',
        f'<text class="stats" x="{right-13}" y="{center+5}" text-anchor="end" fill="var(--link)" font-size="{15 if narrow else 16}">社区统计</text>',
        f'<path class="arrow" d="M{right-7} {center-5}l5 5-5 5" stroke="var(--link)" stroke-width="1.6" '
        'stroke-linecap="round" stroke-linejoin="round" fill="none"/>',
    ]
    rows = [PORTRAITS[:7], PORTRAITS[7:]] if narrow else [PORTRAITS]
    size, step = (36, 44) if narrow else (38, 46)
    for i, row in enumerate(rows):
        left = (width - (len(row) - 1) * step) // 2
        y = 70 + i * step if narrow else center
        for j, uri in enumerate(row):
            parts.append(portrait(left + j * step, y, size, uri))
    return illustration(width, height, f"组织成员 · {len(PORTRAITS)} 位同学 · 查看社区统计", parts)


def render_detail(data):
    """A Sunday-first calendar and the public profiles behind the two lists."""
    start = date.fromisoformat(data["start"])
    today = datetime.fromisoformat(data["generated_at"]).date()
    first = start - timedelta(days=(start.weekday() + 1) % 7)
    days = data["days"]
    scale = math.log1p(max(1, streaks(days, today, start)[2]))
    parts = [
        '<style>svg{--d0:var(--rule);--d1:#b5c5d7;--d2:#859fbb;--d3:#56789e;--d4:#335475;--d5:#163756}'
        '@media(prefers-color-scheme:dark){svg{--d1:#465c72;--d2:#607e9f;--d3:#83a6ca;--d4:#a4c8ed;--d5:#daecff}}</style>',
        '<text x="22" y="34" font-size="20" font-weight="600" fill="var(--ink)">提交日历</text>',
        '<g font-size="17" fill="var(--muted)">',
        f'<text x="116" y="34">{start:%Y.%m.%d} – {today:%Y.%m.%d}</text>',
        '<text x="388" y="34">少</text><text x="532" y="34">多</text>',
    ]
    for i in range(6):
        parts.append(f'<rect x="{410+20*i}" y="21" width="15" height="15" rx="3" fill="var(--d{i})"/>')
    for row, label in [(1, "一"), (3, "三"), (5, "五")]:
        parts.append(f'<text x="19" y="{87+19*row}">{label}</text>')
    for i in range((today - start).days + 1):
        day = start + timedelta(days=i)
        week, row = divmod((day - first).days, 7)
        x, y = 40 + week * 19, 74 + row * 19
        if day.day == 1 or (day == start and day.day <= 12):
            parts.append(f'<text x="{x+8}" y="64" text-anchor="middle">{day.month}月</text>')
        count = days.get(day.isoformat(), 0)
        # A log scale keeps quiet days legible beside a busy release.
        level = math.ceil(math.log1p(count) / scale * 5)
        parts.append(f'<rect x="{x}" y="{y}" width="16" height="16" rx="3" '
                     f'fill="var(--d{level})"><title>{day} · {count} 次提交</title></rect>')
    parts.append('</g>')
    y = 226
    organizations = [item["avatar"] for item in data["notable"] if item.get("avatar")]
    followers = data["people_avatars"][:min(12, len(data["followers"]))]
    for label, images in [("对外贡献", organizations), ("关注者", followers)]:
        if not images:
            continue
        parts.append(f'<path d="M22 {y}H546" stroke="var(--rule)"/>')
        parts.append(f'<text x="22" y="{y+35}" font-size="18" font-weight="600" fill="var(--ink)">{label}</text>')
        for i, uri in enumerate(images):
            parts.append(portrait(132 + i * 36, y + 29, 30, uri))
        y += 58
    title = f'提交日历 · {start} 至 {today} · {len(data["followers"])} 位关注者'
    return illustration(568, y, title, parts)


def activity_report(data, detail="community-detail.svg"):
    """Searchable totals and the chart share one snapshot."""
    now = datetime.fromisoformat(data["generated_at"])
    start = date.fromisoformat(data["start"])
    current, best, peak, mean = streaks(data["days"], now.date(), start)
    a, social = data["activity"], data["social"]
    size = data["size_kb"] / 1024
    storage = f"{size/1024:.2f} GB" if size >= 1024 else f"{size:.0f} MB"
    lines = [
        "# 社区统计", "", f"更新于 {now:%Y-%m-%d %H:%M}（UTC+8） · [返回主页](./README.md)", "",
        f"![{start} 至 {now.date()} 的每日提交、对外贡献与关注者](./{detail})", "",
        "## 公开仓库", "",
        f'共 {data["repositories"]} 个非 fork 仓库，获得 {data["stars"]:,} 个星标、{data["forks"]:,} 次派生和 {data["watchers"]:,} 个订阅。',
        f'共发布 {data["releases"]} 个版本和 {social["packages"]["totalCount"]} 个包，仓库大小合计约 {storage}。'
        + (f'最常用的许可证是 {data["license"]}。' if data["license"] else ""),
        "", "| 提交 | 发起 PR | 收到评审的 PR | 议题 | 讨论评论 |", "| ---: | ---: | ---: | ---: | ---: |",
        "| " + " | ".join(f"{a.get(key, 0):,}" for key in ("commits", "prs", "reviewed", "issues", "comments")) + " |",
        "", "## 提交日历", "",
        f'{start} 至 {now.date()}，共有 {data["active_repositories"]} 个仓库的默认分支出现提交。',
        f"连续提交 {current} 天，最长连续 {best} 天，单日最多 {peak} 次，日均 {mean:.2f} 次。", "",
        "## 对外贡献", "",
        f'按 {data["public_members"]} 位公开成员近一年向其他组织公开仓库提交的代码和 PR 统计。', "",
        "| 组织 | 提交 | PR |", "| --- | ---: | ---: |",
    ]
    for item in data["notable"]:
        lines.append(f'| {item["name"]} | {item["commits"]} | {item["prs"]} |')
    lines.extend([
        "", "## 社区伙伴", "",
        f'成员栏展示了 {len(PORTRAITS)} 位同学的头像。社区有 {len(data["followers"])} 位关注者，收到 {social["sponsorshipsAsMaintainer"]["totalCount"]} 份赞助。',
        f'公开成员共加入 {data["organizations"]} 个组织，关注 {len(data["following"])} 个账号，'
        f'收藏 {data["starred"]} 个仓库，订阅 {data["watching"]} 个仓库。社区赞助了 {social["sponsorshipsAsSponsor"]["totalCount"]} 个账号。',
    ])
    waka = data["wakatime"]
    lines.extend(["", f'## {waka["label"]} 的 WakaTime 个人记录', ""])
    if waka["state"] != "ready":
        lines.append("正在统计近一年的记录。" if waka["state"] == "processing" else "尚未连接 WakaTime。")
    elif not waka["total_seconds"]:
        lines.append("近一年暂无编码记录。")
    else:
        lines.append(f'近一年编码 {waka["total_seconds"]/3600:,.1f} 小时，日均 {waka["daily_average"]/3600:.1f} 小时。')
        for key, label in (("editors", "编辑器"), ("operating_systems", "操作系统")):
            if waka[key]:
                top = max(waka[key], key=lambda item: item["total_seconds"])
                lines.append(f'最常用的{label}为 {escape(top["name"])}。')
        if waka["languages"]:
            lines.extend(["", "| 语言 | 时间占比 |", "| --- | ---: |"])
            for item in sorted(waka["languages"], key=lambda it: it["total_seconds"], reverse=True)[:5]:
                lines.append(f'| {escape(item["name"])} | {item["percent"]:.1f}% |')
    lines.extend(["", "[统计口径](../README.md) · [文字版主页](./TEXT.md)", ""])
    return "\n".join(lines)


def write_profile(data, output):
    # Render every edition from the same snapshot before writing any of them.
    detail = output.with_name(output.stem.removesuffix("-activity") + "-detail.svg")
    files = {
        output: render(data),
        output.with_name(output.stem + "-small.svg"): render(data, narrow=True),
        detail: render_detail(data),
        output.with_suffix(".md"): activity_report(data, detail.name),
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    for path, content in files.items():
        path.write_text(content, encoding="utf-8")


def update_reference(revision, readme=Path("profile/README.md")):
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("The card reference requires a full commit SHA")
    prefix = f"https://raw.githubusercontent.com/{ORG}/.github/"
    content = readme.read_text(encoding="utf-8")
    for name in ("community-activity.svg", "community-activity-small.svg"):
        path = "/profile/" + name
        raw = re.escape(prefix) + r"(?:main|[0-9a-f]{40})" + re.escape(path)
        local = r"(?<![\w./])\./" + re.escape(name)
        pattern = f"(?:{raw}|{local})" + r'''(?:\?[^\s"'<>)]+)?(?=[\s"'<>)]|$)'''
        content, count = re.subn(pattern, prefix + revision + path, content)
        if count != 1:
            raise ValueError(f"Expected one reference to {name}, found {count}")
    readme.write_text(content, encoding="utf-8")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, help="Render a saved collection without making API requests")
    parser.add_argument("--save-data", type=Path)
    parser.add_argument("--output", type=Path, default=Path("profile/community-activity.svg"))
    parser.add_argument("--update-reference", metavar="COMMIT_SHA", help="Point the README card at an immutable asset commit")
    args = parser.parse_args()
    if args.update_reference:
        update_reference(args.update_reference)
        return
    if args.data:
        data = json.loads(args.data.read_text(encoding="utf-8"))
    else:
        token = os.environ.get("GH_TOKEN") or subprocess.check_output(["gh", "auth", "token"], text=True).strip()
        data = collect(GitHub(token), os.environ.get("WAKATIME_TOKEN"))
    if args.save_data:
        args.save_data.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    write_profile(data, args.output)
    print(f'Generated {args.output}: {data["repositories"]} repositories, {len(data["followers"])} followers, WakaTime {data["wakatime"]["state"]}')


if __name__ == "__main__":
    main()
