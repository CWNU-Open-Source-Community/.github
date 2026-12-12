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
# Fixed Kai captions are outlines, so the Linux runner and phone need no fonts.
CAPTIONS = (ASSETS / "metrics-labels.svg").read_text(encoding="utf-8")
PORTRAITS = json.loads((ASSETS / "member-avatars.json").read_text(encoding="utf-8"))

STYLE = """<style>
svg{--ink:#48352d;--soft:#79594a;--title:#801212;--red:#ad261f;--gold:#c68c30;--rule:#c39858;--wash:#ffe4a0;--ground:#f6ebdc;--edge:#dec8a9}
@media(prefers-color-scheme:dark){
svg{--ink:#faecd9;--soft:#dfc4af;--title:#ffe0b9;--red:#ffa99d;--gold:#ffc861;--rule:#d9a85b;--wash:#80562b;--ground:#493830;--edge:#624838}}
text{font-family:"Segoe Print","Bradley Hand","Comic Sans MS","Kaiti SC",cursive;font-weight:600}
</style>"""

# Original pen strokes for changing figures. Coordinates are on a 12 x 20 grid.
DIGITS = {
    "0": "M9 1C4-1 0 10 1 16S9 20 11 10Q13 2 8 1",
    "1": "M2 7Q6 4 9 1L6 19M1 19Q6 18 11 18",
    "2": "M1 5Q6-1 10 2C15 6 5 14 1 19Q6 18 12 18",
    "3": "M1 3Q11-2 11 3Q11 6 5 9C16 8 10 23 1 18",
    "4": "M8 1Q4 6 0 13L12 12M10 6L8 19",
    "5": "M12 1L4 2L2 10C14 3 13 19 4 19L1 18",
    "6": "M11 1C4 3-3 19 5 19C12 19 14 5 3 11",
    "7": "M1 2Q8 1 12 1Q6 9 4 19",
    "8": "M6 9C-1 5 5 0 9 1S11 7 6 9C-7 15 4 23 10 17Q13 13 6 9",
    "9": "M11 6C11-3 1 1 1 8Q2 15 11 7L6 19",
    ".": "M2 18L2.4 17", ",": "M3 17L1 21", ":": "M2 6L2.4 5M1 16L1.4 15",
}

# Matching desk calendar, ginkgo leaf and a paper plane over the commit history.
CALENDAR = """<g transform="translate(6 12) rotate(-8 24 22)" stroke="#513529" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round">
<path d="M6 6L44 5L51 43L10 44Z" fill="#dfb775"/>
<path d="M4 6Q26 4 45 5L41 40L6 42L1 40Z" fill="#fff2d4"/>
<path d="M1 40L5 5Q31 3 45 5L40 32L32 39Z" fill="#fffaf0"/>
<path d="M4 14L5 5Q31 3 45 5L44 14Q22 12 4 14" fill="#c4442f"/>
<path d="M32 39L33 32L40 32Z" fill="#edbc60"/>
<path d="M12 9Q10-4 16 1L16 5M32 8Q31-3 36 1L36 5" fill="none" stroke-width="2.6"/>
<path d="M10 24L18 31Q23 23 34 18Q24 27 19 35Z" fill="#e9a538" stroke="#ae4f24" stroke-width="1.2"/>
<path d="M4 46Q25 48 45 45M18 50L39 48" stroke="#af845e" opacity=".7"/></g>"""
LEAF = """<g transform="rotate(26)" stroke="#a56624" stroke-width="1.05" stroke-linecap="round">
<path d="M-1 3Q-4 0-12 0C-15-6-6-13-2-12Q0-12 0-7Q2-14 7-11Q14-7 12-1Q3 0-1 3Z" fill="#f7c558"/>
<path d="M-3 12Q0 7-1 2Q-3-3-8-6M-1 2Q1-4 7-7M-1 2Q-1-3-3-7" fill="none"/></g>"""
PLANE = """<g transform="translate(297 38) rotate(-12)" stroke="#9f7139" stroke-linejoin="round">
<path d="M-96 1C-66-8-54 29-31 12C-21 3-43-5-43 9Q-41 27 0 7" fill="none" stroke-dasharray="3 3"/>
<path d="M-7-3L35-8L3 5Z" fill="#fff4d9"/><path d="M3 5L35-8L6 12Z" fill="#d6a555"/>
<path d="M6 12L10 5L35-8L6 7Z" fill="#b08654"/><path d="M6 7L35-8L20 14Z" fill="#fff0cb"/></g>"""


def draw_calendar(days, start, today, maximum):
    """Draw the same 182 days as an isometric field, back rows first."""
    palette = ["var(--ground)", "#f6d58a", "#eea64d", "#e56c39", "#c83728", "#8e181b"]
    parts = [PLANE]
    # Use a log scale so quieter days remain legible next to a busy release.
    first = start - timedelta(days=(start.weekday() + 1) % 7)
    weeks = (today - first).days // 7 + 1
    dx = 348 / (weeks + 6)
    dy = dx * .43
    for i in range((today - first).days + 1):
        day = first + timedelta(days=i)
        if day < start:
            continue
        count = days.get(day.isoformat(), 0)
        level = math.log1p(count) / math.log1p(max(1, maximum))
        color = palette[math.ceil(level * 5)]
        week, weekday = divmod(i, 7)
        x, y = (week + weekday + 1) * dx, 86 + (week - weekday) * dy
        h = 47 * level
        parts.append(f'<g transform="translate({x:.1f} {y-h:.1f})" fill="{color}"><title>{day} · {count} 次提交</title>')
        if count:
            side = f'M{-dx:.1f} {dy:.1f}v{h:.1f}l{dx:.1f} {dy:.1f}v{-h:.1f}Z'
            parts.append(f'<path d="{side}"/><path d="{side}" fill="#7f2815" opacity=".22"/>'
                         f'<path d="{side}" transform="scale(-1 1)"/><path d="{side}" transform="scale(-1 1)" fill="#732015" opacity=".47"/>')
        parts.append(f'<path d="M0 0L{dx:.1f} {dy:.1f}L0 {2*dy:.1f}L{-dx:.1f} {dy:.1f}Z" '
                     f'stroke="{"#fff1cc" if count else "var(--edge)"}" stroke-width=".7"/></g>')
    for i, color in enumerate(palette):
        parts.append(f'<path transform="translate({16*i+31} 174) rotate({i%3-2})" fill="{color}" '
                     'd="M0 1Q4 0 12 0L12 12L0 13Z"/>')
    return "".join(parts)


def render(data, narrow=False):
    """Draw a responsive spread, with the same sections stacked for phones."""
    now = datetime.fromisoformat(data["generated_at"])
    start, today = date.fromisoformat(data["start"]), now.date()
    current, best, peak, mean = streaks(data["days"], today, start)
    width = 376 if narrow else 832
    out = [STYLE, CAPTIONS, CALENDAR]
    add = out.append

    def word(x, y, label, size=19, tone="ink", weight=4, center=False):
        if center:
            x -= len(label) * size / 2
        add(f'<use href="#w-{label}" aria-label="{label}" transform="translate({x:g} {y}) scale({size/256:.5f})" '
            f'fill="var(--{tone})" stroke="var(--{tone})" stroke-width="{weight}" stroke-linejoin="round"/>')

    def number(x, y, value, size, tone="ink", align="start", limit=None):
        s = str(value)
        advances = [7 if ch in ".,:" else 15 for ch in s]
        w = sum(advances) - 3
        scale = min(size / 20, limit / w) if limit else size / 20
        x -= scale * w * {"start": 0, "middle": .5, "end": 1}[align]
        path, cursor = [], 0
        for i, ch in enumerate(s):
            path.append(f'<path transform="translate({cursor} {(.25,0,-.25)[i%3]})" d="{DIGITS[ch]}"/>')
            cursor += advances[i]
        add(f'<g aria-label="{s}" transform="translate({x:.1f} {y-size}) scale({scale:.4f} {size/20})" '
            f'stroke="var(--{tone})" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.9" fill="none">{"".join(path)}</g>')

    def name(x, y, value, size=16, tone="ink", extra=""):
        add(f'<text x="{x}" y="{y}" fill="var(--{tone})" font-size="{size}" {extra}>{escape(value)}</text>')

    def line(x, y, end):
        add(f'<path d="M{x} {y}Q{(x+end)/2} {y-2} {end} {y}" fill="none" stroke="var(--rule)" '
            'stroke-width="1.3" stroke-dasharray="1.6 6" stroke-linecap="round" opacity=".75"/>')

    def mark(x, y, length):
        add(f'<g transform="translate({x} {y}) scale({length/100} 1)">'
            '<path d="M0 1Q47-4 100-1L96 1L100 2Q56 0 2 5L5 3Z" fill="var(--wash)"/>'
            '<path d="M1 5Q40 1 98 2" stroke="var(--gold)" stroke-width=".9" fill="none"/></g>')

    def leaf(x, y, scale=1):
        add(f'<g transform="translate({x} {y}) scale({scale})">{LEAF}</g>')

    def portrait(x, y, size, uri):
        key = f"portrait-{x}-{y}"
        add(f'<g transform="translate({x} {y})"><clipPath id="{key}"><circle r="{size/2}"/></clipPath>'
            f'<image x="{-size/2}" y="{-size/2}" width="{size}" height="{size}" clip-path="url(#{key})" href="{escape(uri, quote=True)}"/>'
            f'<circle r="{size/2+1.5}" fill="none" stroke="var(--rule)" stroke-width="1" opacity=".75"/></g>')

    def heading(x, y, label):
        mark(x, y, 96)
        word(x, y, label, 24, "title", 9)

    # Title and total counts.
    mark(71, 48, 146)
    word(70, 47, "社区足迹", 36, "title", 12)
    leaf(228, 19, .66)
    if not narrow:
        line(248, 37, width-122)
    word(width-104, 43, "查看明细", 19, "red", 6)
    add(f'<path transform="translate({width-22} 28)" d="M1 13L13 1M3 2L13 1L12 11" fill="none" '
        'stroke="var(--red)" stroke-width="2" stroke-linecap="round"/>')
    totals = [(data["activity"].get("commits", 0), "提交"), (data["activity"].get("prs", 0), "PR"),
              (data["activity"].get("issues", 0), "议题"), (data["stars"], "星标"), (data["repositories"], "仓库")]
    for i, (value, label) in enumerate(totals):
        x = (i + .5) * width / 5
        number(x, 110, f"{value:,}", 25 if narrow else 31, "red", "middle", width/5-10)
        if label == "PR":
            name(x, 139, label, 17, extra='text-anchor="middle"')
        else:
            word(x, 139, label, 19, center=True)
        if i:
            add(f'<path transform="translate({x-width/10} 115)" d="M0-6Q1-1 4 0Q1 1 0 6Q-1 1-4 0Q-1-1 0-6" fill="var(--gold)"/>')

    # The calendar and the streak values share one time window.
    left, right = (14, 14) if narrow else (27, 456)
    add(f'<g transform="translate({left} 155)">{draw_calendar(data["days"], start, today, peak)}</g>')
    word(left+6, 343, "少", 16, "soft")
    word(left+132, 343, "多", 16, "soft")
    y = 409 if narrow else 203
    heading(right, y, "提交日历")
    number(right+172, y-2, start.strftime("%m.%d"), 15, "soft")
    add(f'<path d="M{right+232} {y-8}l21-1" stroke="var(--gold)" stroke-width="2"/>')
    number(right+263, y-2, today.strftime("%m.%d"), 15, "soft")
    leaf(right+338, y-10, .72)
    for i, (caption, value, unit) in enumerate([("连续提交", current, "天"), ("最长连续", best, "天"),
                                                ("单日最多", peak, "次"), ("日均提交", f"{mean:.2f}", "次")]):
        baseline = y+46+i*36
        word(right, baseline, caption, 20)
        line(right+94, baseline-6, right+210)
        number(right+309, baseline, value, 19, "red", "end", 88)
        word(right+322, baseline, unit, 18, "soft")
    y += 211

    # Names and contribution totals come exclusively from public memberships.
    heading(left, y, "对外贡献")
    word(left+111, y, "近一年", 16, "soft")
    word(left+254, y, "提交", 17, "soft", center=True)
    name(left+326, y, "PR", 15, "soft", 'text-anchor="middle"')
    for i, item in enumerate(data["notable"]):
        baseline = y+46+i*37
        if item.get("avatar"):
            portrait(left+13, baseline-6, 23, item["avatar"])
        label = item["name"]
        if len(label) > 20:
            label = label[:19]+"…"
        stretch = 'textLength="169" lengthAdjust="spacingAndGlyphs"' if len(label) > 16 else ""
        name(left+37, baseline, label, 15 if stretch else 16, extra=stretch)
        for x, key in [(254, "commits"), (326, "prs")]:
            number(left+x, baseline, item[key], 15, "ink", "middle", 54)
    if not data["notable"]:
        name(left, y+46, "—")
    end = y + 52 + 37 * max(0, len(data["notable"])-1)
    if narrow:
        y = end + 57

    def group(y, title, count, images, columns, diameter):
        heading(right, y, title)
        number(right+114, y-1, count, 19, "red", limit=79)
        line(right+210, y-8, right+311)
        leaf(right+335, y-11, .82)
        for i, uri in enumerate(images):
            row, col = divmod(i, columns)
            portrait(right+24+col*(300//(columns-1)), y+46+row*(diameter+10), diameter, uri)
        return y+46+(max(0, len(images)-1)//columns)*(diameter+10)+diameter//2 if images else y

    members_end = group(y, "组织成员", len(PORTRAITS), PORTRAITS, 7, 40)
    followers = data["people_avatars"][:min(12, len(data["followers"]))]
    followers_end = group(members_end+48, "关注者", len(data["followers"]), followers, 6, 34)
    foot = max(end, followers_end)+42
    line(14, foot-6, width-298)
    word(width-278, foot, "更新于", 15, "soft")
    number(width-225, foot, now.strftime("%Y.%m.%d"), 13, "soft")
    number(width-121, foot, now.strftime("%H:%M"), 13, "soft")
    name(width-63, foot, "UTC+8", 12, "soft")
    height = foot+18
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" '
            f'role="img" aria-labelledby="title"><title id="title">社区足迹 · {start} 至 {today}，'
            f'{len(PORTRAITS)} 位组织成员，{len(data["followers"])} 位关注者</title>\n'
            + "\n".join(out) + "\n</svg>\n")


def activity_report(data):
    """Searchable details, from the same observation as the two illustrations."""
    now = datetime.fromisoformat(data["generated_at"])
    start = date.fromisoformat(data["start"])
    current, best, peak, mean = streaks(data["days"], now.date(), start)
    a, social = data["activity"], data["social"]
    size = data["size_kb"] / 1024
    storage = f"{size/1024:.2f} GB" if size >= 1024 else f"{size:.0f} MB"
    lines = [
        "# 社区足迹", "", f"更新于 {now:%Y-%m-%d %H:%M}（UTC+8） · [返回主页](./README.md)", "",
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
    files = {
        output: render(data),
        output.with_name(output.stem + "-small.svg"): render(data, narrow=True),
        output.with_suffix(".md"): activity_report(data),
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
        pattern = re.escape(prefix) + r"(?:main|[0-9a-f]{40})" + re.escape(path) + r'(?:\?[^\s"<>]*)?'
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
