import base64
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

from scripts.community_metrics import (
    PORTRAITS, activity_report, public_member_profiles, render, repository_activity,
    streaks, update_reference, wakatime, write_profile,
)


class CommunityMetricsTests(unittest.TestCase):
    def test_card_reference_updates_without_changing_other_images(self):
        prefix = "https://raw.githubusercontent.com/CWNU-Open-Source-Community/.github/"
        original = (f'<picture><source srcset="{prefix}main/profile/community-activity-small.svg" />'
                    f'<img src="{prefix}main/profile/community-activity.svg?v=2" width="832" /></picture>\n'
                    '![Logo](https://example.com/logo.svg)\n')
        with TemporaryDirectory() as folder:
            readme = Path(folder) / "README.md"
            readme.write_text(original, encoding="utf-8")
            for revision in ("a" * 40, "b" * 40):
                update_reference(revision, readme)
                expected = original.replace(prefix + "main/", prefix + revision + "/").replace("?v=2", "")
                self.assertEqual(readme.read_text(encoding="utf-8"), expected)

    def test_both_references_must_be_present_before_writing(self):
        with TemporaryDirectory() as folder:
            readme = Path(folder) / "README.md"
            link = "https://raw.githubusercontent.com/CWNU-Open-Source-Community/.github/main/profile/community-activity.svg"
            readme.write_text(link, encoding="utf-8")
            with self.assertRaises(ValueError):
                update_reference("a" * 40, readme)
            self.assertEqual(readme.read_text(encoding="utf-8"), link)

    def snapshot(self):
        return {
            "generated_at": "2026-12-12T03:03:00+08:00", "start": "2026-06-14", "days": {},
            "notable": [], "people_avatars": [], "followers": [], "public_members": 0,
            "members": [], "activity": {}, "repositories": 0, "active_repositories": 0,
            "releases": 0, "stars": 0, "license": None, "forks": 0, "watchers": 0,
            "size_kb": 0, "organizations": 0, "following": [], "starred": 0, "watching": 0,
            "social": {k: {"totalCount": 0} for k in ("packages", "sponsorshipsAsMaintainer", "sponsorshipsAsSponsor")},
            "wakatime": {"state": "processing", "label": "Qiyuanqiii"},
        }

    def test_portraits_are_separate_from_public_stats_and_followers(self):
        data = self.snapshot()
        data.update(members=[{"login": "sample-account"}], public_members=1)
        self.assertEqual(len(set(PORTRAITS)), 13)
        for uri in PORTRAITS:
            self.assertRegex(uri, r"^data:image/(png|webp|jpeg);base64,")
            self.assertTrue(base64.b64decode(uri.split(",")[1], validate=True))
        for narrow in [False, True]:
            svg = render(data, narrow)
            card = ET.fromstring(svg)
            self.assertNotIn("sample-account", svg)
            self.assertEqual([i.get("href") for i in card.findall(".//{*}image")], PORTRAITS)
            self.assertEqual(len(card.findall(".//{*}g/{*}title")), 182)
            ids = [e.get("id") for e in card.iter() if "id" in e.attrib]
            self.assertEqual(len(set(ids)), len(ids))
            for tag in card.findall(".//{*}use"):
                self.assertIn(tag.get("href")[1:], ids)
        self.assertIn("1 位公开成员", activity_report(data))

    def test_all_editions_use_the_same_snapshot(self):
        data = self.snapshot()
        data.update(days={"2026-12-12": 154}, activity={"commits": 1000000}, followers=[{}]*14,
                    people_avatars=PORTRAITS[:12], notable=[{"name": "a"*39, "prs": 44, "commits": 0}])
        with TemporaryDirectory() as folder:
            output = Path(folder) / "report.svg"
            write_profile(data, output)
            for svg in (output, output.with_name("report-small.svg")):
                code = svg.read_text(encoding="utf-8")
                self.assertIn("1,000,000", code)
                self.assertIn("2026-12-12 · 154 次提交", code)
                self.assertIn("14 位关注者", code)
                self.assertEqual(len(ET.fromstring(code).findall(".//{*}image")), 25)
            details = output.with_suffix(".md").read_text(encoding="utf-8")
            self.assertIn("1,000,000", details)
            self.assertIn("单日最多 154 次", details)
            self.assertIn("正在统计", details)
            self.assertIn("a"*39, details)

    def test_personal_time_only_appears_in_the_details(self):
        data = self.snapshot()
        data["wakatime"].update(state="ready", total_seconds=0, daily_average=0, languages=[],
                                editors=[], operating_systems=[])
        self.assertIn("暂无编码记录", activity_report(data))
        self.assertNotIn("WakaTime", render(data))
        data["wakatime"].update(total_seconds=5400, languages=[{"name": "Go", "total_seconds": 5400, "percent": 100}])
        self.assertIn("1.5 小时", activity_report(data))
        self.assertIn("| Go | 100.0% |", activity_report(data))

    def test_member_profiles_are_deduplicated_and_exclude_private_repositories(self):
        class FakeGitHub:
            def pages(self, path):
                login, kind = path.split("/")[1:]
                if kind == "following":
                    return [{"login": "shared"}, {"login": login}]
                if kind == "starred":
                    return [{"full_name": "public/project", "private": False}, {"full_name": "private/project", "private": True}]
                return [{"login": "community"}]
            def graphql(self, query, **variables):
                return {"user": {"watching": {
                    "nodes": [{"nameWithOwner": "public/project", "isPrivate": False}, {"nameWithOwner": "private/project", "isPrivate": True}],
                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                }}}
        result = public_member_profiles(FakeGitHub(), [{"login": "first"}, {"login": "second"}])
        self.assertEqual(len(result["following"]), 3)
        self.assertEqual((result["starred"], result["watching"], result["organizations"]), (1, 1, 1))

    def test_wakatime_stale_zero_is_processing_instead_of_recorded_zero(self):
        with patch("scripts.community_metrics.request", return_value=(200, {"data": {"is_up_to_date": False, "total_seconds": 0}})):
            self.assertEqual(wakatime("test-token")["state"], "processing")

    def test_streak_keeps_yesterday_when_today_has_no_commits(self):
        days = {"2026-10-16": 2, "2026-10-17": 3, "2026-10-18": 1}
        current, best, highest, average = streaks(days, date(2026, 10, 19), date(2026, 10, 15))
        self.assertEqual((current, best, highest), (3, 3, 3))
        self.assertAlmostEqual(average, 6 / 5)

    def test_streak_stops_at_a_gap_and_ignores_outside_the_window(self):
        days = {"2026-10-14": 500, "2026-10-15": 1, "2026-10-16": 2, "2026-10-19": 1}
        current, best, highest, average = streaks(days, date(2026, 10, 19), date(2026, 10, 15))
        self.assertEqual((current, best, highest), (1, 2, 2))
        self.assertAlmostEqual(average, 4 / 5)

    def test_reviews_and_comments_include_later_pages_without_duplicating_totals(self):
        class FakeGitHub:
            def graphql(self, query, **variables):
                if "isPrivate" in query:
                    return {"repository": {"isPrivate": False, "defaultBranchRef": None}}
                field = "pullRequests" if "pullRequests(" in query else "issues"
                second_page = variables["cursor"] is not None
                nodes = [{"comments": {"totalCount": 3 if second_page else 2}}]
                if field == "pullRequests":
                    nodes[0]["reviews"] = {"totalCount": 2 if second_page else 0}
                return {"repository": {field: {
                    "totalCount": 2, "nodes": nodes,
                    "pageInfo": {"hasNextPage": not second_page, "endCursor": "next"},
                }}}
        result = repository_activity(FakeGitHub(), {"full_name": "community/project"}, "2026-04-20T00:00:00+08:00")
        self.assertEqual(result["activity"], {"commits": 0, "issues": 2, "prs": 2, "reviewed": 1, "comments": 10})
        self.assertEqual(result["days"], {})


if __name__ == "__main__":
    unittest.main()
