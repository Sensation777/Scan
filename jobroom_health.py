"""Validate Job-Room scan results and guard duplicate Paris-calendar-day scans.

This module has no network access. The workflow supplies a flat GitHub issue
list and the scanner's local JSON artifacts.
"""

from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
from typing import Any
from zoneinfo import ZoneInfo


PARIS = ZoneInfo("Europe/Paris")
ISSUE_TITLE = re.compile(r"Job-Room scan result [0-9]+")


def _timestamp(value: datetime | str) -> datetime:
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if not isinstance(value, datetime):
        raise ValueError("timestamp must be an ISO timestamp or datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamp must include a timezone")
    return value


def paris_day(timestamp: datetime | str) -> str:
    """Return the Europe/Paris calendar day, rejecting timezone-free input."""
    return _timestamp(timestamp).astimezone(PARIS).date().isoformat()


def _scan_day(value: Any) -> str:
    if isinstance(value, datetime):
        raise ValueError("scan_day must be a date, not a timestamp")
    if isinstance(value, date):
        return value.isoformat()
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("scan_day must use YYYY-MM-DD")
    return date.fromisoformat(value).isoformat()


def _count(value: Any, minimum: int = 0) -> bool:
    return type(value) is int and value >= minimum


def assess_report(
    report: Any, shortlist: Any, exit_code: Any, scan_day: Any
) -> tuple[str, list[str]]:
    """Return success, partial, or failure and concrete validation reasons.

    An empty shortlist is legitimate. Only a structurally valid, complete scan
    for the requested day can be success. Partial scans remain retryable.
    """
    failures: list[str] = []
    partial: list[str] = []
    if type(exit_code) is int:
        parsed_exit = exit_code
    elif isinstance(exit_code, str) and re.fullmatch(r"[+-]?[0-9]+", exit_code):
        parsed_exit = int(exit_code)
    else:
        parsed_exit = None
    if parsed_exit is None:
        failures.append("Scanner exit code is missing or invalid")
    elif parsed_exit != 0:
        failures.append(f"Scanner exited with code {parsed_exit}")

    try:
        expected_day = _scan_day(scan_day)
    except (TypeError, ValueError):
        expected_day = None
        failures.append("scan_day is missing or invalid")

    if not isinstance(shortlist, list) or any(not isinstance(job, dict) for job in shortlist):
        failures.append("shortlist must be a list of job objects")
        shortlist_length = None
    else:
        shortlist_length = len(shortlist)

    if not isinstance(report, dict):
        failures.append("Scan report is missing or is not an object")
        return "failure", failures

    try:
        generated_day = paris_day(report.get("generated_at_utc"))
        if expected_day is not None and generated_day != expected_day:
            failures.append(f"Report Paris day {generated_day} does not match scan day {expected_day}")
    except (TypeError, ValueError, OverflowError):
        failures.append("generated_at_utc is missing or is not a timezone-aware timestamp")

    query_count = report.get("query_count")
    if not _count(query_count, minimum=1):
        failures.append("query_count must be a positive integer")
    queries = report.get("queries")
    if not isinstance(queries, list):
        failures.append("queries must be a list")
    else:
        if _count(query_count, minimum=1) and len(queries) != query_count:
            failures.append("queries length does not match query_count")
        for index, query in enumerate(queries):
            if not isinstance(query, dict):
                failures.append(f"Query {index + 1} must be an object")
                continue
            name = query.get("query")
            if not isinstance(name, str) or not name.strip():
                failures.append(f"Query {index + 1} has no valid query string")
            error = query.get("error")
            if not isinstance(error, str):
                failures.append(f"Query {index + 1} error must be a string")
            elif error:
                partial.append(f"Query {index + 1} ({name!r}) failed: {error}")

            total = query.get("reported_total")
            if total is not None:
                downloaded = query.get("downloaded_rows")
                if not _count(total) or not _count(downloaded):
                    failures.append(f"Query {index + 1} has invalid reported or downloaded counts")
                elif total != downloaded and not error:
                    partial.append(f"Query {index + 1} ({name!r}) returned {downloaded} of {total} jobs")


    detail_error_count = report.get("detail_error_count")
    if not _count(detail_error_count):
        failures.append("detail_error_count must be a nonnegative integer")
    elif detail_error_count:
        partial.append(f"{detail_error_count} job detail requests failed")

    shortlist_count = report.get("shortlist_count")
    if not _count(shortlist_count):
        failures.append("shortlist_count must be a nonnegative integer")
    elif shortlist_length is not None and shortlist_count != shortlist_length:
        failures.append("shortlist length does not match shortlist_count")

    if failures:
        return "failure", failures + partial
    if partial:
        return "partial", partial
    return "success", []


def _has_success_header(body: Any, day: str) -> bool:
    """Trust only the publisher's header before the first report section."""
    if not isinstance(body, str):
        return False
    header = re.split(r"^##(?:[ \t]+|$)", body, maxsplit=1, flags=re.MULTILINE)[0].splitlines()
    markers = [line for line in header if line.startswith("<!-- jobroom-scan:")]
    statuses = [line for line in header if line.startswith("- Scan health:")]
    return (markers == [f"<!-- jobroom-scan:date={day};status=success -->"]
            and statuses == ["- Scan health: success"])


def check_incremental_coverage(report: Any, issues: Any, expected_day: Any) -> tuple[dict, list[str]]:
    """Check seven Paris calendar days against the latest trusted prior result."""
    coverage = {"start": None, "end": None, "previous_issue": None, "previous_day": None}
    try:
        end = date.fromisoformat(_scan_day(expected_day))
        start = end - timedelta(days=6)
    except (TypeError, ValueError, OverflowError):
        return coverage, ["Incremental coverage requires a valid Paris scan date"]
    coverage.update(start=start.isoformat(), end=end.isoformat())

    if not isinstance(report, dict):
        return coverage, ["Incremental coverage requires a scan report"]
    api = report.get("api")
    days = api.get("online_since_days") if isinstance(api, dict) else None
    if not _count(days) or days != 7:
        return coverage, ["Incremental coverage requires online_since_days=7"]
    try:
        started = _timestamp(report.get("started_at_utc"))
        generated = _timestamp(report.get("generated_at_utc"))
        if (started > generated or paris_day(started) != coverage["end"]
                or paris_day(generated) != coverage["end"]):
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        return coverage, ["Report timestamp does not establish coverage for the scan date"]

    queries = report.get("queries")
    if not isinstance(queries, list):
        return coverage, ["Incremental coverage requires per-query counts"]
    names = []
    for query in queries:
        if not isinstance(query, dict) or not isinstance(query.get("query"), str):
            return coverage, ["Invalid query in seven-day coverage report"]
        name = query["query"]
        names.append(name)
        total = query.get("reported_total")
        downloaded = query.get("downloaded_rows")
        if not _count(total) or not _count(downloaded) or downloaded != total:
            return coverage, [f"Seven-day coverage count is missing or inconsistent for {name!r}"]
    # Collect diagnostics even if dependency installation failed before the scanner ran.
    from scan_jobroom import QUERIES

    if sorted(names) != sorted(QUERIES):
        return coverage, ["Seven-day coverage requires every configured national query exactly once"]

    if not isinstance(issues, list):
        return coverage, ["Prior Job-Room result history is unavailable"]
    latest = None
    for issue in issues:
        if not isinstance(issue, dict) or "pull_request" in issue:
            continue
        title = issue.get("title")
        author = issue.get("user")
        body = issue.get("body")
        if not (isinstance(title, str) and ISSUE_TITLE.fullmatch(title)
                and isinstance(author, dict) and author.get("login") == "github-actions[bot]"
                and isinstance(body, str) and _count(issue.get("number"), minimum=1)):
            continue
        try:
            created = _timestamp(issue.get("created_at"))
            day = paris_day(created)
        except (TypeError, ValueError, OverflowError):
            continue
        if created > started or day < coverage["start"] or not _has_success_header(body, day):
            continue
        if latest is None or created > latest:
            latest = created
            coverage.update(previous_issue=issue["number"], previous_day=day)
    if latest is None:
        return coverage, ["No trusted healthy result overlaps the seven-day national search window"]
    return coverage, []


def guard_decision(
    issues: Any, event: str, now: datetime | str | None = None
) -> tuple[bool, str, str]:
    """Skip a schedule only after a trusted successful issue from today."""
    current = _timestamp(now if now is not None else datetime.now(timezone.utc))
    today = paris_day(current)
    if event != "schedule":
        return True, today, f"Event {event!r} always runs a scan."
    if not isinstance(issues, list):
        return True, today, "Issue history is not a flat list; run a scan to recover."

    for issue in issues:
        if not isinstance(issue, dict) or "pull_request" in issue:
            continue
        title = issue.get("title")
        if not isinstance(title, str) or not ISSUE_TITLE.fullmatch(title):
            continue
        author = issue.get("user")
        if not isinstance(author, dict) or author.get("login") != "github-actions[bot]":
            continue
        body = issue.get("body")
        if not _has_success_header(body, today):
            continue
        try:
            created = _timestamp(issue.get("created_at"))
            if created > current or paris_day(created) != today:
                continue
        except (TypeError, ValueError, OverflowError):
            continue
        return False, today, f"{title} confirms a successful scan for {today} (Europe/Paris); skip this duplicate schedule."
    return True, today, f"No trusted successful scan issue for {today} (Europe/Paris); run the scan."


def recovery_guard(issues: Any, payload: dict, owner: str, now: datetime) -> tuple[bool, str, str, int | None]:
    """Only an issue opened by the owner for the current Paris day may request a scan."""
    today = paris_day(now)
    issue = payload.get("issue", {})
    if (payload.get("action") == "opened" and isinstance(issue, dict)
            and "pull_request" not in issue and issue.get("title") == f"Job-Room scan request {today}"
            and isinstance(issue.get("user"), dict) and owner and issue["user"].get("login") == owner
            and _count(issue.get("number"), minimum=1)):
        try:
            created = _timestamp(issue.get("created_at"))
        except (TypeError, ValueError, OverflowError):
            created = None
        if created is not None and created <= now and paris_day(created) == today:
            run, day, reason = guard_decision(issues, "schedule", now)
            return run, day, reason, issue["number"]
    return False, today, "Ignoring an invalid or stale recovery request.", None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    guard = commands.add_parser("guard", help="decide whether a scheduled scan is needed")
    guard.add_argument("--issues", required=True, type=Path)
    guard.add_argument("--event", required=True)
    args = parser.parse_args(argv)

    issues: Any = []
    read_error = ""
    if args.event in {"schedule", "issues"}:
        try:
            issues = json.loads(args.issues.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            read_error = f"Could not read issue history ({type(exc).__name__}); run the scan."
    request_number = None
    if args.event == "issues":
        payload = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
        should_run, day, reason, request_number = recovery_guard(
            issues, payload, os.environ["GITHUB_REPOSITORY_OWNER"], datetime.now(timezone.utc)
        )
    else:
        should_run, day, reason = guard_decision(issues, args.event)
    if read_error and should_run:
        reason = read_error
    output = f"should_run={str(should_run).lower()}\nscan_day={day}\n"
    if request_number is not None:
        output += f"request_number={request_number}\n"
    output_path = os.environ.get("GITHUB_OUTPUT")
    if output_path:
        with Path(output_path).open("a", encoding="utf-8") as handle:
            handle.write(output)
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with Path(summary_path).open("a", encoding="utf-8") as handle:
            handle.write(f"### Job-Room daily guard\n\n{reason}\n\n{output}\n")
    print(output, end="")
    print(reason)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
