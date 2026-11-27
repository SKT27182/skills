import json
import os
import subprocess
import sys
import unittest

from support import SCRIPT, Case

import delegate
from delegate import Quota, Window, gate, parse_agy_quota, parse_codex_quota, read_quota


def q(five=100, weekly=100):
    return Quota("codex", [Window("5h", five, "2026-01-01T05:00:00Z"),
                           Window("weekly", weekly, "2026-01-07T00:00:00Z")])


AGY = ("Gemini Models\tWeekly Limit Remaining\t100%\t2026-01-07T00:00:00Z\n"
       "Gemini Models\tFive Hour Limit Remaining\t100%\t2026-01-01T05:00:00Z\n"
       "Claude and GPT models\tWeekly Limit Remaining\t100%\t2026-01-07T00:00:00Z\n"
       "Claude and GPT models\tFive Hour Limit Remaining\t5%\t2026-01-01T04:00:00Z\n")


class ParseTests(unittest.TestCase):
    def test_bands(self):
        for left, band in [(100, "ok"), (30, "ok"), (29, "low"), (10, "low"), (9, "ask"), (0, "ask")]:
            self.assertEqual(q(five=left).band, band, left)

    def test_weekly_can_decide_band(self):
        self.assertEqual(q(five=90, weekly=15).band, "low")

    def test_five_hour_reset(self):
        self.assertEqual(q().five_hour_reset, "2026-01-01T05:00:00Z")

    def test_codex_used_percent_becomes_left(self):
        result = {"rateLimits": {"primary": {"usedPercent": 92, "windowDurationMins": 300,
                                             "resetsAt": 1795689332}, "secondary": None}}
        quota = parse_codex_quota(result)
        self.assertEqual(quota.left, 8)
        self.assertEqual(quota.five_hour_reset, "2026-11-26T10:35:32Z")

    def test_codex_usage_not_allowed_is_zero(self):
        result = {"ordinaryUsageAllowed": False, "rateLimits": {
            "primary": {"usedPercent": 10, "windowDurationMins": 300, "resetsAt": 1795689332}}}
        self.assertEqual(parse_codex_quota(result).left, 0)

    def test_codex_without_windows_is_unknown(self):
        self.assertEqual(parse_codex_quota({"rateLimits": {}}).band, "unknown")
        self.assertEqual(parse_codex_quota({}).band, "unknown")

    def test_agy_group_follows_model(self):
        self.assertEqual(parse_agy_quota(AGY, "gemini-3.8-flash-low").left, 100)
        self.assertEqual(parse_agy_quota(AGY, "claude-sonnet-4-6").left, 5)
        self.assertEqual(parse_agy_quota(AGY, "gpt-oss-120b-medium").left, 5)
        lowest = parse_agy_quota(AGY, None)
        self.assertEqual(lowest.left, 5)
        self.assertEqual(lowest.five_hour_reset, "2026-01-01T04:00:00Z")

    def test_agy_garbage_is_unknown(self):
        quota = parse_agy_quota("nonsense", None)
        self.assertEqual(quota.band, "unknown")
        self.assertTrue(quota.error)


class GateTests(unittest.TestCase):
    def test_ok_band_always_runs(self):
        self.assertIsNone(gate(q(five=50), 5, True, False))

    def test_low_band_allows_two_runs_one_at_a_time(self):
        self.assertIsNone(gate(q(five=20), 1, False, False))
        self.assertIsNotNone(gate(q(five=20), 2, False, False))
        self.assertIsNotNone(gate(q(five=20), 0, True, False))
        self.assertIsNone(gate(q(five=20), 2, True, True))

    def test_ask_and_unknown_need_approval(self):
        for quota in (q(five=5), Quota("codex", [], "x")):
            self.assertIsNotNone(gate(quota, 0, False, False))
            self.assertIsNone(gate(quota, 0, False, True))


class OverviewTests(unittest.TestCase):
    NOW = delegate.parse_iso("2026-01-01T00:00:00Z")

    def codex(self, **extra):
        window = lambda used, mins: {"usedPercent": used, "windowDurationMins": mins,
                                     "resetsAt": 1767243600}
        both = {"primary": window(17, 300), "secondary": window(42, 10080)}
        return parse_codex_quota({
            "rateLimits": both,
            "rateLimitsByLimitId": {
                "codex": {"limitName": None, **both},
                "other": {"limitName": "Other model", "primary": window(90, 300)}},
            "rateLimitResetCredits": {"credits": [
                {"status": "available", "expiresAt": 1767243600, "id": "secret-id"},
                {"status": "redeemed", "expiresAt": 1}]},
            **extra})

    def rows(self, text):
        return [l for l in text.splitlines() if l.startswith(("| Codex |", "| Antigravity |"))]

    def test_time_until(self):
        for reset, text in [("2026-01-01T00:12:00Z", "12m"), ("2026-01-01T04:05:00Z", "4h 05m"),
                            ("2026-01-06T02:00:00Z", "5d 2h"), ("2025-12-31T23:00:00Z", "now"),
                            ("", "unknown"), ("not a date", "unknown")]:
            self.assertEqual(delegate.time_until(reset, self.NOW), text, reset)

    def test_agy_detail_keeps_every_group_when_a_model_is_named(self):
        quota = parse_agy_quota(AGY, "gemini-x")
        self.assertEqual([(w.group, w.name) for w in quota.detail],
                         [("Gemini", "5h"), ("Gemini", "weekly"),
                          ("Claude and GPT", "5h"), ("Claude and GPT", "weekly")])
        self.assertEqual(quota.left, 100)  # gating still follows the model

    def test_codex_detail_and_free_resets(self):
        quota = self.codex()
        self.assertEqual([(w.group, w.name, w.left) for w in quota.detail],
                         [("All models", "5h", 83), ("All models", "weekly", 58),
                          ("Other model", "5h", 10)])
        self.assertEqual(quota.free_resets, ["2026-01-01T05:00:00Z"])
        self.assertEqual(quota.left, 58)  # another model's limit does not gate runs
        self.assertNotIn("secret-id", json.dumps(quota.report()))

    def test_codex_without_per_limit_data_still_has_detail(self):
        quota = parse_codex_quota({"rateLimits": {"primary": {
            "usedPercent": 5, "windowDurationMins": 300, "resetsAt": 1767243600}}})
        self.assertEqual([(w.group, w.name, w.left) for w in quota.detail], [("All models", "5h", 95)])
        self.assertEqual(quota.free_resets, [])

    def test_codex_usage_not_allowed_keeps_real_figures_and_says_so(self):
        quota = self.codex(ordinaryUsageAllowed=False)
        self.assertEqual([w.left for w in quota.detail if w.group == "All models"], [83, 58])
        self.assertEqual(quota.left, 0)  # runs still need a yes
        self.assertIn("not allowing usage", delegate.overview([quota], self.NOW))

    def test_other_window_lengths_are_named_by_length(self):
        quota = parse_codex_quota({"rateLimits": {"primary": {
            "usedPercent": 5, "windowDurationMins": 1440, "resetsAt": 1767243600}}})
        self.assertIn("| 24 hours |", delegate.overview([quota], self.NOW))

    def test_one_table_for_both_tools(self):
        text = delegate.overview([self.codex(), parse_agy_quota(AGY, None)], self.NOW)
        self.assertIn("| Tool | Models | Window | Left | Used | Resets at | Resets in |", text)
        self.assertEqual(len(self.rows(text)), 7)
        self.assertIn("| 5 hours | 5% | 95% |", text)
        self.assertIn("| 5h 00m |", text)
        self.assertIn("Codex: ok", text)
        self.assertIn("Antigravity: ask", text)
        self.assertIn("free resets: 1", text.lower())

    def test_unreadable_tool_gets_a_row_and_the_reason(self):
        text = delegate.overview([Quota("codex", [], "boom")], self.NOW)
        self.assertIn("| Codex | — | — | unreadable | — | — | — |", text)
        self.assertIn("boom", text)


class ResetAdviceTests(unittest.TestCase):
    NOW = delegate.parse_iso("2026-01-01T00:00:00Z")

    def codex(self, five, weekly, resets=2, **extra):
        window = lambda left, mins: {"usedPercent": 100 - left, "windowDurationMins": mins,
                                     "resetsAt": 1767243600}
        credit = {"status": "available", "expiresAt": 1767243600}
        return parse_codex_quota({
            "rateLimits": {"primary": window(five, 300), "secondary": window(weekly, 10080)},
            "rateLimitResetCredits": {"credits": [credit] * resets}, **extra})

    def advice(self, *args, **kwargs):
        return "\n".join(delegate.reset_advice(self.codex(*args, **kwargs), self.NOW))

    def test_nothing_while_weekly_is_above_five(self):
        self.assertEqual(self.advice(100, 6), "")

    def test_warns_from_five_percent(self):
        for left in (5, 3):
            text = self.advice(100, left)
            self.assertIn("WARNING", text, left)
            self.assertIn("2%", text, left)
            self.assertNotIn("RESET NOW", text, left)

    def test_tells_the_user_to_reset_from_two_percent(self):
        for left in (2, 1, 0):
            text = self.advice(100, left)
            self.assertIn("RESET NOW", text, left)
            self.assertIn("yourself", text, left)
            self.assertIn("never uses", text, left)

    def test_five_hour_window_never_suggests_a_reset(self):
        text = self.advice(0, 50)
        self.assertIn("wait", text)
        self.assertNotIn("RESET NOW", text)
        self.assertNotIn("WARNING", text)

    def test_blocked_by_the_five_hour_window_is_not_a_reason_to_reset(self):
        text = self.advice(0, 50, ordinaryUsageAllowed=False)
        self.assertNotIn("RESET NOW", text)

    def test_without_a_free_reset_it_says_to_wait(self):
        for left in (5, 1):
            text = self.advice(100, left, resets=0)
            self.assertIn("no free reset", text.lower(), left)
            self.assertNotIn("RESET NOW", text, left)

    def test_shown_in_the_overview_and_after_runs(self):
        quota = self.codex(100, 2)
        self.assertIn("RESET NOW", delegate.overview([quota], self.NOW))
        self.assertIn("RESET NOW", delegate.describe(quota))

    def test_only_the_weekly_length_can_call_for_a_reset(self):
        for minutes, label in ((None, "Unknown"), (1440, "24 hours")):
            quota = parse_codex_quota({
                "rateLimits": {"primary": {"usedPercent": 99, "windowDurationMins": minutes,
                                           "resetsAt": 1767229200}},
                "rateLimitResetCredits": {"availableCount": 2, "credits": None}})
            self.assertEqual(delegate.reset_advice(quota, self.NOW), [], minutes)
            self.assertIn(f"| {label} |", delegate.overview([quota], self.NOW))
            self.assertEqual(quota.left, 1)  # it still counts towards the band

    def test_available_count_decides_how_many_resets_there_are(self):
        undated = {"status": "available", "expiresAt": None}
        for summary in ({"availableCount": 2, "credits": None},
                        {"availableCount": 2, "credits": [undated]}):
            kwargs = {"rateLimitResetCredits": summary}
            self.assertEqual(len(self.codex(100, 1, **kwargs).free_resets), 2)
            text = self.advice(100, 1, **kwargs)
            self.assertIn("RESET NOW", text)
            self.assertIn("2 free resets", text)
            self.assertIn("no expiry date", text)
            self.assertIn("no expiry date",
                          delegate.overview([self.codex(100, 1, **kwargs)], self.NOW))

    def test_dated_and_undated_resets_are_both_counted(self):
        summary = {"availableCount": 2, "credits": [
            {"status": "available", "expiresAt": 1767243600},
            {"status": "available", "expiresAt": None}]}
        text = self.advice(100, 1, rateLimitResetCredits=summary)
        self.assertIn("2 free resets", text)
        self.assertIn("the first expiring", text)

    def test_antigravity_gets_no_reset_advice(self):
        quota = parse_agy_quota(AGY.replace("100%", "1%"), None)
        self.assertEqual(delegate.reset_advice(quota, self.NOW), [])

    def test_no_script_can_use_a_reset(self):
        for script in SCRIPT.parent.glob("*.py"):
            self.assertNotIn("rateLimitResetCredit/", script.read_text(), script.name)


CLAUDE = ("You are currently using your subscription to power your Claude Code usage\n\n"
          "Current session: 36% used \u00b7 resets Jan 1 at 4:10pm (Asia/Tokyo)\n"
          "Current week (all models): 31% used \u00b7 resets Jan 6 at 9:30am (Asia/Tokyo)\n"
          "Current week (Some Model): 80% used \u00b7 resets Jan 6 at 9am (Asia/Tokyo)\n\n"
          "What's contributing to your usage?\n  94%  Start fresh when you switch tasks\n")


class ClaudeUsageTests(unittest.TestCase):
    NOW = delegate.parse_iso("2026-01-01T00:00:00Z")

    def quota(self, text=CLAUDE, now=None):
        return delegate.parse_claude_usage(text, now or self.NOW)

    def test_reads_each_limit_line_and_nothing_else(self):
        quota = self.quota()
        self.assertEqual([(w.group, w.name, w.left) for w in quota.detail],
                         [("All models", "5h", 64), ("All models", "weekly", 69),
                          ("Some Model", "weekly", 20)])
        self.assertEqual(quota.left, 64)
        self.assertNotIn("Start fresh", json.dumps(quota.report()))

    def test_reset_times_become_utc(self):
        self.assertEqual([w.resets_at for w in self.quota().detail],
                         ["2026-01-01T07:10:00Z", "2026-01-06T00:30:00Z", "2026-01-06T00:00:00Z"])

    def test_time_without_a_date_means_the_next_such_time(self):
        line = "Current session: 5% used \u00b7 resets 4:10pm (Asia/Tokyo)\n"
        self.assertEqual(self.quota(line).detail[0].resets_at, "2026-01-01T07:10:00Z")
        later = delegate.parse_iso("2026-01-01T11:00:00Z")
        self.assertEqual(self.quota(line, later).detail[0].resets_at, "2026-01-02T07:10:00Z")

    def test_january_seen_in_december_is_next_year(self):
        line = "Current week (all models): 5% used \u00b7 resets Jan 3 at 9am (Asia/Tokyo)\n"
        quota = self.quota(line, delegate.parse_iso("2026-12-30T00:00:00Z"))
        self.assertEqual(quota.detail[0].resets_at, "2027-01-03T00:00:00Z")

    def test_unfamiliar_reset_text_is_shown_as_it_is(self):
        for words in ("soon", "Jan 1 at 4pm (Nowhere/Zone)", "Foo 40 at 4pm (Asia/Tokyo)"):
            quota = self.quota(f"Current session: 5% used \u00b7 resets {words}\n")
            self.assertIn(f"| {words} | unknown |", delegate.overview([quota], self.NOW))

    def test_limit_without_a_reset_time(self):
        self.assertEqual(self.quota("Current session: 0% used\n").detail[0].resets_at, "")

    def test_no_limit_lines_is_unknown(self):
        quota = self.quota("Plan usage is not available\n")
        self.assertEqual(quota.band, "unknown")
        self.assertTrue(quota.error)

    def test_overview_shows_it_for_information_only(self):
        text = delegate.overview([self.quota()], self.NOW)
        self.assertIn("| Claude | All models | 5 hours | 64% | 36% |", text)
        self.assertIn("Claude: shown for information", text)
        self.assertNotIn("runs start", text)
        self.assertEqual(delegate.reset_advice(self.quota(), self.NOW), [])


class ClaudeReadTests(Case):
    def cli(self, *args):
        return subprocess.run([sys.executable, str(SCRIPT), *args],
                              capture_output=True, text=True, timeout=30)

    def test_reads_claude(self):
        os.environ["FAKE_LEFT"] = "42"
        quota = read_quota("claude")
        self.assertIsNone(quota.error)
        self.assertEqual(quota.tool, "claude")
        self.assertEqual(quota.left, 42)

    def test_a_reply_that_used_a_model_is_not_trusted(self):
        os.environ["FAKE_CLAUDE"] = "model"
        quota = read_quota("claude")
        self.assertEqual(quota.band, "unknown")
        self.assertIn("model", quota.error)

    def test_unreadable_claude_is_unknown(self):
        for broken in ("garbage", "hang"):
            os.environ["FAKE_QUOTA"] = broken
            self.assertEqual(read_quota("claude", timeout=1).band, "unknown", broken)
        os.environ["CLAUDE_BIN"] = str(self.tmp / "missing")
        self.assertEqual(read_quota("claude").band, "unknown")

    def test_links_to_a_running_claude_session_are_not_passed_on(self):
        seen = self.tmp / "env.txt"
        os.environ.update(FAKE_ENV_OUT=str(seen), CLAUDECODE="1", CLAUDE_CODE_SESSION_ID="x",
                          CLAUDE_CODE_MESSAGING_TOKEN="x", CLAUDE_CODE_OAUTH_TOKEN="keep")
        read_quota("claude")
        names = seen.read_text().split()
        for gone in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_MESSAGING_TOKEN"):
            self.assertNotIn(gone, names)
        self.assertIn("CLAUDE_CODE_OAUTH_TOKEN", names)

    def test_command_shows_claude_with_the_others(self):
        everything = self.cli("quota").stdout
        for tool in ("Codex", "Antigravity", "Claude"):
            self.assertIn(f"| {tool} |", everything)
        self.assertNotIn("| Codex |", self.cli("quota", "claude").stdout)
        self.assertNotIn("| Claude |", self.cli("quota", "codex").stdout)

    def test_claude_is_not_a_tool_to_run(self):
        done = self.cli("prepare", "claude", "--mode", "read", "--dir", ".", "--brief", "x")
        self.assertEqual(done.returncode, 2)
        self.assertIn("invalid choice", done.stderr)


class ReadTests(Case):
    def test_reads_both_tools(self):
        os.environ["FAKE_LEFT"] = "42"
        for tool in ("codex", "agy"):
            quota = read_quota(tool)
            self.assertIsNone(quota.error, tool)
            self.assertEqual(quota.left, 42, tool)

    def test_unreadable_is_unknown(self):
        for tool in ("codex", "agy"):
            os.environ["FAKE_QUOTA"] = "garbage"
            self.assertEqual(read_quota(tool, timeout=2).band, "unknown", tool)
            os.environ["FAKE_QUOTA"] = "hang"
            self.assertEqual(read_quota(tool, timeout=1).band, "unknown", tool)
        os.environ["CODEX_BIN"] = os.environ["AGY_BIN"] = str(self.tmp / "missing")
        for tool in ("codex", "agy"):
            self.assertEqual(read_quota(tool).band, "unknown", tool)

    def test_newer_version_wins(self):
        self.assertGreater(delegate.version_key("codex-cli 0.172.0"),
                           delegate.version_key("codex-cli 0.171.0-alpha.13.2"))

    def test_command_prints_the_table_for_both(self):
        done = subprocess.run([sys.executable, str(SCRIPT), "quota"],
                              capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("| Codex |", done.stdout)
        self.assertIn("| Antigravity |", done.stdout)

    def test_command_prints_json(self):
        os.environ["FAKE_LEFT"] = "20"
        done = subprocess.run([sys.executable, str(SCRIPT), "quota", "codex", "--json"],
                              capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        report = json.loads(done.stdout)
        self.assertEqual(report[0]["tool"], "codex")
        self.assertEqual(report[0]["band"], "low")


if __name__ == "__main__":
    unittest.main()
