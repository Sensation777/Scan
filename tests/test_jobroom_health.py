from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import jobroom_health


class ParisDayTests(unittest.TestCase):
    def test_winter_and_summer_midnight(self):
        self.assertEqual(jobroom_health.paris_day("2026-01-21T23:30:00Z"), "2026-01-22")
        self.assertEqual(jobroom_health.paris_day("2026-07-21T22:30:00Z"), "2026-07-22")

    def test_dst_change_boundaries(self):
        cases = {
            "2026-03-28T23:30:00Z": "2026-03-29",
            "2026-03-29T00:59:59Z": "2026-03-29",
            "2026-03-29T01:00:00Z": "2026-03-29",
            "2026-03-29T22:00:00Z": "2026-03-30",
            "2026-10-24T22:30:00Z": "2026-10-25",
            "2026-10-25T00:59:59Z": "2026-10-25",
            "2026-10-25T01:00:00Z": "2026-10-25",
            "2026-10-25T22:30:00Z": "2026-10-25",
            "2026-10-25T23:00:00Z": "2026-10-26",
        }
        for timestamp, expected in cases.items():
            with self.subTest(timestamp=timestamp):
                self.assertEqual(jobroom_health.paris_day(timestamp), expected)

    def test_datetime_input_and_invalid_timestamps(self):
        self.assertEqual(jobroom_health.paris_day(datetime(2026, 10, 21, 23, tzinfo=timezone.utc)), "2026-10-22")
        for value in [None, 42, "not a timestamp", "2026-10-22", datetime(2026, 10, 22)]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                jobroom_health.paris_day(value)


class ReportHealthTests(unittest.TestCase):
    def valid_report(self):
        return {
            "generated_at_utc": "2026-10-21T22:30:00Z",
            "query_count": 1,
            "queries": [{"query": "RAG", "error": ""}],
            "detail_error_count": 0,
            "shortlist_count": 0,
        }

    def assess(self, report=None, shortlist=None, exit_code=0):
        return jobroom_health.assess_report(
            self.valid_report() if report is None else report,
            [] if shortlist is None else shortlist,
            exit_code,
            "2026-10-22",
        )

    def test_valid_empty_scan_succeeds(self):
        self.assertEqual(self.assess(), ("success", []))
        self.assertEqual(self.assess(exit_code="0"), ("success", []))

    def test_reported_query_totals_must_be_accounted_for(self):
        for total, downloaded, expected in (
            (0, 0, "success"), (131, 131, "success"), (131, 100, "partial"),
            (100, 101, "partial"), (3, None, "failure"), (-1, 0, "failure"),
            (3, True, "failure"), ("3", 3, "failure"),
        ):
            with self.subTest(total=total, downloaded=downloaded):
                report = self.valid_report()
                report["queries"][0].update(reported_total=total, downloaded_rows=downloaded)
                self.assertEqual(self.assess(report)[0], expected)

    def test_nonempty_shortlist_succeeds(self):
        report = self.valid_report()
        report["shortlist_count"] = 1
        self.assertEqual(self.assess(report, [{"id": "1"}]), ("success", []))

    def test_query_and_detail_errors_are_partial(self):
        report = self.valid_report()
        report["queries"][0]["error"] = "HTTP 503"
        report["detail_error_count"] = 2
        status, reasons = self.assess(report)
        self.assertEqual(status, "partial")
        self.assertTrue(any("HTTP 503" in reason for reason in reasons))
        self.assertTrue(any("2 job detail" in reason for reason in reasons))

    def test_failure_takes_precedence_over_partial(self):
        report = self.valid_report()
        report["detail_error_count"] = 1
        status, reasons = self.assess(report, exit_code=1)
        self.assertEqual(status, "failure")
        self.assertEqual(len(reasons), 2)

    def test_missing_required_fields_fail(self):
        for key in self.valid_report():
            report = self.valid_report()
            del report[key]
            with self.subTest(key=key):
                self.assertEqual(self.assess(report)[0], "failure")

    def test_invalid_fields_fail(self):
        variants = [
            ("query_count", 0), ("query_count", True), ("query_count", "1"),
            ("query_count", 2), ("queries", None), ("queries", [{}]),
            ("queries", [None]), ("queries", [{"query": "RAG"}]),
            ("queries", [{"query": "", "error": ""}]),
            ("queries", [{"query": 1, "error": ""}]),
            ("queries", [{"query": "RAG", "error": None}]),
            ("detail_error_count", -1), ("detail_error_count", True),
            ("detail_error_count", "0"), ("shortlist_count", 1),
            ("shortlist_count", False), ("shortlist_count", -1),
            ("generated_at_utc", "2026-10-21T12:00:00Z"),
            ("generated_at_utc", "2026-10-22T12:00:00"),
            ("generated_at_utc", "not a date"),
        ]
        for key, value in variants:
            report = self.valid_report()
            report[key] = value
            with self.subTest(key=key, value=value):
                status, reasons = self.assess(report)
                self.assertEqual(status, "failure")
                self.assertTrue(reasons)

    def test_invalid_top_level_values_and_exit_codes_fail(self):
        for report in [None, [], "report", 42]:
            with self.subTest(report=report):
                self.assertEqual(jobroom_health.assess_report(report, [], 0, "2026-10-22")[0], "failure")
        for shortlist in [None, {}, "jobs", [None], ["job"]]:
            with self.subTest(shortlist=shortlist):
                self.assertEqual(jobroom_health.assess_report(self.valid_report(), shortlist, 0, "2026-10-22")[0], "failure")
        for code in [1, "1", None, True, 0.0, "", "invalid"]:
            with self.subTest(code=code):
                self.assertEqual(self.assess(exit_code=code)[0], "failure")
        for day in [None, "2026-99-99", "20261022", datetime(2026, 10, 22)]:
            with self.subTest(day=day):
                self.assertEqual(jobroom_health.assess_report(self.valid_report(), [], 0, day)[0], "failure")


class GuardTests(unittest.TestCase):
    now = "2026-10-22T08:45:00Z"

    def issue(self):
        return {
            "title": "Job-Room scan result 123456",
            "user": {"login": "github-actions[bot]"},
            "created_at": "2026-10-22T06:21:00Z",
            "body": "<!-- jobroom-scan:date=2026-10-22;status=success -->\nA valid report.",
        }

    def decide(self, issues, event="schedule", now=None):
        return jobroom_health.guard_decision(issues, event, now or self.now)

    def test_only_trusted_success_skips(self):
        run, day, reason = self.decide([self.issue()])
        self.assertFalse(run)
        self.assertEqual(day, "2026-10-22")
        self.assertIn("successful scan", reason)

    def test_non_schedule_always_runs(self):
        for event in ["workflow_dispatch", "push", "pull_request"]:
            with self.subTest(event=event):
                self.assertTrue(self.decide([self.issue()], event)[0])

    def test_yesterday_even_less_than_six_hours_old_runs(self):
        issue = self.issue()
        issue["created_at"] = "2026-10-21T21:50:00Z"
        issue["body"] = "<!-- jobroom-scan:date=2026-10-21;status=success -->"
        self.assertTrue(self.decide([issue], now="2026-10-21T22:10:00Z")[0])

    def test_previous_utc_day_same_paris_day_skips(self):
        issue = self.issue()
        issue["created_at"] = "2026-10-21T22:10:00Z"
        self.assertFalse(self.decide([issue])[0])

    def test_untrusted_incomplete_or_future_issues_never_skip(self):
        variants = [
            {"title": "Job-Room scan result other"},
            {"title": "Job-Room scan result 123456 extra"},
            {"user": {"login": "Sensation777"}},
            {"user": None}, {"pull_request": {}},
            {"body": "Legacy report without marker"},
            {"body": "<!-- jobroom-scan:date=2026-10-22;status=partial -->"},
            {"body": "<!-- jobroom-scan:date=2026-10-22;status=failure -->"},
            {"body": "<!-- jobroom-scan:date=2026-10-21;status=success -->"},
            {"created_at": "2026-10-21T10:00:00Z"},
            {"created_at": "2026-10-22T08:45:01Z"},
            {"created_at": "2026-10-22T06:21:00"},
            {"created_at": None}, {"body": None},
        ]
        for changes in variants:
            issue = self.issue()
            issue.update(changes)
            with self.subTest(changes=changes):
                self.assertTrue(self.decide([issue])[0])

    def test_missing_fields_and_malformed_history_run(self):
        for key in self.issue():
            issue = self.issue()
            del issue[key]
            with self.subTest(key=key):
                self.assertTrue(self.decide([issue])[0])
        for issues in [[], None, {}, "bad", [None, 3, {}]]:
            with self.subTest(issues=issues):
                self.assertTrue(self.decide(issues)[0])

    def test_cli_writes_outputs_and_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            issues = root / "issues.json"
            issues.write_text(json.dumps([self.issue()]), encoding="utf-8")
            real_decision = jobroom_health.guard_decision
            with patch.dict(os.environ, {
                "GITHUB_OUTPUT": str(root / "outputs"),
                "GITHUB_STEP_SUMMARY": str(root / "summary"),
            }), patch.object(jobroom_health, "guard_decision", side_effect=lambda rows, event: real_decision(rows, event, self.now)):
                self.assertEqual(jobroom_health.main(["guard", "--issues", str(issues), "--event", "schedule"]), 0)
            self.assertEqual((root / "outputs").read_text(), "should_run=false\nscan_day=2026-10-22\n")
            self.assertIn("skip this duplicate schedule", (root / "summary").read_text())

    def test_cli_missing_history_and_manual_event_still_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for event in ["schedule", "workflow_dispatch"]:
                output = root / event
                with patch.dict(os.environ, {"GITHUB_OUTPUT": str(output), "GITHUB_STEP_SUMMARY": ""}):
                    self.assertEqual(jobroom_health.main(["guard", "--issues", str(root / "missing.json"), "--event", event]), 0)
                self.assertIn("should_run=true", output.read_text())

    def test_cli_invalid_json_runs_with_explanation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            issues = root / "issues.json"
            issues.write_text("not JSON", encoding="utf-8")
            with patch.dict(os.environ, {
                "GITHUB_OUTPUT": str(root / "outputs"),
                "GITHUB_STEP_SUMMARY": str(root / "summary"),
            }):
                self.assertEqual(jobroom_health.main(["guard", "--issues", str(issues), "--event", "schedule"]), 0)
            self.assertIn("should_run=true", (root / "outputs").read_text())
            self.assertIn("JSONDecodeError", (root / "summary").read_text())


if __name__ == "__main__":
    unittest.main()
