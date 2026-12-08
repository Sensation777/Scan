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


class IncrementalCoverageTests(unittest.TestCase):
    day = "2026-11-30"

    def report(self):
        from scan_jobroom import QUERIES
        return {"started_at_utc": "2026-11-30T09:30:00Z", "generated_at_utc": "2026-11-30T09:40:00Z",
                "api": {"online_since_days": 7},
                "queries": [{"query": name, "reported_total": 0, "downloaded_rows": 0}
                            for name in QUERIES]}

    def issue(self, created="2026-11-25T17:13:59Z", number=139):
        day = jobroom_health.paris_day(created)
        return {"title": "Job-Room scan result 45661422323", "number": number,
                "user": {"login": "github-actions[bot]"}, "created_at": created,
                "body": f"# Job-Room scan result\n\n<!-- jobroom-scan:date={day};status=success -->\n- Scan health: success\n\n## Counts"}

    def test_legacy_result_and_latest_anchor(self):
        first = self.issue("2026-11-23T23:00:00Z", 138)
        cutoff = self.issue("2026-11-30T09:40:01Z", 140)
        coverage, reasons = jobroom_health.check_incremental_coverage(
            self.report(), [cutoff, self.issue(), first], self.day)
        self.assertEqual(reasons, [])
        self.assertEqual(coverage, {"start": "2026-11-24", "end": self.day,
                                    "previous_issue": 139, "previous_day": "2026-11-25"})
        self.assertFalse(jobroom_health.check_incremental_coverage(self.report(), [first], self.day)[1])

    def test_gap_unknown_history_and_untrusted_anchors(self):
        issue = self.issue()
        cases = (None, [], [self.issue("2026-11-23T22:59:59Z")],
                 [self.issue("2026-11-30T09:30:01Z")],
                 [dict(issue, number=0)], [dict(issue, user={"login": "other"})],
                 [dict(issue, pull_request={})], [dict(issue, title="Job-Room scan diagnostic 451")],
                 [dict(issue, created_at="2026-11-26T17:00:00Z")],
                 [dict(issue, body=issue["body"].replace("health: success", "health: partial"))])
        for history in cases:
            with self.subTest(history=history):
                self.assertTrue(jobroom_health.check_incremental_coverage(self.report(), history, self.day)[1])

    def test_real_seven_day_setting_and_report_day_required(self):
        for days in (None, True, 0, "7", 7.0, 30):
            report = self.report()
            report["api"]["online_since_days"] = days
            with self.subTest(days=days):
                self.assertTrue(jobroom_health.check_incremental_coverage(report, [self.issue()], self.day)[1])
        self.assertTrue(jobroom_health.check_incremental_coverage(self.report(), [self.issue()], "2026-11-29")[1])
        for started in (None, "2026-11-29T22:59:59Z", "2026-11-30T09:40:01Z"):
            with self.subTest(started=started):
                report = dict(self.report(), started_at_utc=started)
                self.assertTrue(jobroom_health.check_incremental_coverage(report, [self.issue()], self.day)[1])
        anchor = self.issue("2026-11-30T09:30:00Z")
        self.assertFalse(jobroom_health.check_incremental_coverage(self.report(), [anchor], self.day)[1])

    def test_missing_scan_report_needs_no_scanner_import(self):
        with patch.dict("sys.modules", {"scan_jobroom": None}):
            for report in (None, {}, {"api": {"online_since_days": 0}}):
                with self.subTest(report=report):
                    self.assertTrue(jobroom_health.check_incremental_coverage(report, [], self.day)[1])

    def test_anchor_status_must_be_in_header(self):
        issue = self.issue()
        body = issue["body"]
        for untrusted in (body.replace("- Scan health: success", ""),
                          body.replace("- Scan health: success", "## Listing\n- Scan health: success"),
                          "## Listing\n" + body):
            with self.subTest(body=untrusted):
                self.assertTrue(jobroom_health.check_incremental_coverage(
                    self.report(), [dict(issue, body=untrusted)], self.day)[1])

    def test_all_keywords_once_with_known_equal_counts(self):
        for change in ("missing", "duplicate", "extra", "unknown", "boolean", "mismatch"):
            report = self.report()
            queries = report["queries"]
            if change == "missing":
                queries.pop()
            elif change == "duplicate":
                queries[-1] = queries[0]
            elif change == "extra":
                queries.append(dict(queries[0], query="unexpected"))
            elif change == "unknown":
                queries[0]["reported_total"] = None
            elif change == "boolean":
                queries[0]["downloaded_rows"] = False
            else:
                queries[0]["reported_total"] = 1
            with self.subTest(change=change):
                self.assertTrue(jobroom_health.check_incremental_coverage(report, [self.issue()], self.day)[1])


class GuardTests(unittest.TestCase):
    now = "2026-10-22T08:45:00Z"

    def issue(self):
        return {
            "title": "Job-Room scan result 123456",
            "user": {"login": "github-actions[bot]"},
            "created_at": "2026-10-22T06:21:00Z",
            "body": "<!-- jobroom-scan:date=2026-10-22;status=success -->\n- Scan health: success\n\n## Counts",
        }

    def decide(self, issues, event="schedule", now=None):
        return jobroom_health.guard_decision(issues, event, now or self.now)

    def test_only_trusted_success_skips(self):
        run, day, reason = self.decide([self.issue()])
        self.assertFalse(run)
        self.assertEqual(day, "2026-10-22")
        self.assertIn("successful scan", reason)

    def test_quoted_or_contradictory_health_does_not_skip(self):
        issue = self.issue()
        body = issue["body"]
        for untrusted in ("## Jobs\n" + body,
                          body.replace("- Scan health: success", ""),
                          body.replace("- Scan health: success", "- Scan health: partial\n- Scan health: success"),
                          body.replace("- Scan health: success", "## Jobs\n- Scan health: success")):
            with self.subTest(body=untrusted):
                self.assertTrue(self.decide([dict(issue, body=untrusted)])[0])

    def recovery_event(self):
        return {"action": "opened", "issue": {"number": 42,
                "created_at": "2026-10-21T22:10:00Z", "user": {"login": "Sensation777"},
                "title": "Job-Room scan request 2026-10-22"}}

    def test_owner_request_uses_the_existing_daily_guard(self):
        event = self.recovery_event()
        now = datetime.fromisoformat(self.now)
        for history, expected_run in (([], True), (None, True), ([self.issue()], False),
                ([dict(self.issue(), title="Job-Room scan diagnostic 123456")], True),
                ([dict(self.issue(), body="- Scan health: partial")], True)):
            with self.subTest(history=history):
                run, day, _, number = jobroom_health.recovery_guard(history, event, "Sensation777", now)
                self.assertEqual((run, day, number), (expected_run, "2026-10-22", 42))

    def test_invalid_request_neither_runs_nor_emits_a_number_to_close(self):
        event = self.recovery_event()
        issue = event["issue"]
        invalid = [
            dict(event, action="edited"), {"action": "opened"}, dict(event, issue=None),
            *[dict(event, issue=dict(issue, **change)) for change in (
                {"user": {"login": "someone-else"}}, {"user": None}, {"pull_request": {}},
                {"number": True}, {"created_at": "2026-10-21T21:59:00Z"},
                {"created_at": "2026-10-22T08:46:00Z"}, {"created_at": None},
                {"title": "Job-Room scan request 2026-10-21"},
                {"title": issue["title"] + "\n"}, {"title": "Job-Room scan result 123456"})],
        ]
        for payload in invalid:
            with self.subTest(payload=payload):
                run, _, _, number = jobroom_health.recovery_guard(
                    [], payload, "Sensation777", datetime.fromisoformat(self.now))
                self.assertFalse(run)
                self.assertIsNone(number)

    def test_issue_cli_reads_event_and_history_before_emitting_close_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            event = self.recovery_event()
            created = datetime.now(timezone.utc)
            day = jobroom_health.paris_day(created)
            event["issue"].update(title=f"Job-Room scan request {day}", created_at=created.isoformat())
            history = [dict(self.issue(), created_at=created.isoformat(),
                            body=self.issue()["body"].replace("2026-10-22", day))]
            (root / "issues").write_text(json.dumps(history))
            (root / "event").write_text(json.dumps(event))
            with patch.dict(os.environ, {
                "GITHUB_EVENT_PATH": str(root / "event"), "GITHUB_REPOSITORY_OWNER": "Sensation777",
                "GITHUB_OUTPUT": str(root / "outputs"), "GITHUB_STEP_SUMMARY": "",
            }):
                self.assertEqual(jobroom_health.main(["guard", "--issues", str(root / "issues"),
                                                      "--event", "issues"]), 0)
            self.assertEqual((root / "outputs").read_text().splitlines(),
                             ["should_run=false", f"scan_day={day}", "request_number=42"])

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
