# Scan

Public Job-Room job discovery and diagnostic reporting.

## Daily workflow

The workflow attempts a scan at 00:17, 02:17, 06:17 and 07:17 UTC.
The early attempts allow for the multi-hour GitHub schedule delays observed in
October 2026 before the downstream 10:45 Europe/Paris report. GitHub schedules
are best-effort; these times are not a completion guarantee.

Scheduled attempts skip only when a GitHub Actions bot issue contains a healthy
success marker for the current Europe/Paris date and was created that same day.
The guard writes the reason and matching issue to the Actions summary. A skipped
fallback is not a new scan. Manual dispatches and relevant pushes to main run
immediately, even if there is already a successful result that day.

Only validated complete results use the `Job-Room scan result` issue prefix.
Failed or partial scans publish `Job-Room scan diagnostic`, fail the workflow,
and remain eligible for the next scheduled retry. Missing reports, scanner
crashes, API errors and unexpected response structures cannot count as healthy
empty results. A valid empty API result can still be successful.

## Search coverage

The daily job searches all 31 configured keywords nationwide using the public
Job-Room seven-day filter. It uses the public site's 20-row pages and carries
the original sort order to each subsequent page. The issue lists the conservative
Paris date range (today and six preceding days), the previous healthy issue,
and counts for every keyword. The complete ID index and per-query diagnostics
remain in the issue body.

## Reading the shortlist

Read the `Complete shortlist` table for **every** candidate. Each row has its
rank, stable ID, title, employer, location, publication date, relevance score
and a web application link. When a web link is unavailable, the row links to the
public Job-Room listing instead. Check the employer and the application form
before treating a vacancy as open.

The table appears in the issue whenever it fits. Otherwise the issue specifies
how many numbered comments to read. Collect only comments by
`github-actions[bot]` headed `Job-Room shortlist RUN_ID (part i/n)` on that
issue. Require all parts and verify the ordered IDs and count against the index.
An upload in progress keeps a diagnostic title and no success marker. Only the
last successful upload allows the issue to be promoted to a result.

Each post has a 60,000-byte budget. The optional preview of up to 40 jobs
shrinks before any required data. A row that cannot fit even on its own
produces a diagnostic. Older issues without the table still require individual
lookup for IDs missing from their previews.

## Validation

A result needs exact per-keyword totals, successful detail lookups, and a
trusted healthy scan within the seven-day window. A gap in the history, a
rejected page, or an unknown count produces a diagnostic. A seven-day result
does not certify a 30-day search or postings that went offline between runs.

## Offline regression tests

Use Python 3.12 (and `tzdata` on platforms without an IANA timezone database):

```sh
python -m pip install requests
python -m unittest discover -s tests -v
```

Tests cover Paris dates and DST, deduplication, API error handling, and diagnostic
generation. They make no network calls. The workflow runs them before scanning.

## Health check

Inspect the scanner, report publisher and final health step, plus the dated
result issue. A green fallback run with skipped scanner/publisher steps only
means an earlier healthy result was reused. If no healthy issue exists for the
current Paris day by the report deadline, treat the source as late or failed
as of that check and publish only a temporary supplement. A later result does
not retroactively make an earlier incomplete report complete.
