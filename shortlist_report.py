"""Render the complete shortlist before optional excerpts and publish it from Actions."""

import html
import json
import os
from pathlib import Path
import re
import subprocess
from urllib.parse import quote, urlsplit


LIMIT = 60_000  # Conservative UTF-8 byte budget for each issue or comment.
TABLE = (
    "| # | Job-Room ID | Title | Company | Location | Published | Score | Application |\n"
    "|---|---|---|---|---|---|---|---|\n"
)


def size(text):
    return len(text.encode("utf-8"))


def field(value, limit=250):
    """Keep untrusted listing text in one Markdown field."""
    text = " ".join(str(value or "").split())
    if len(text) > limit:
        text = text[:limit - 1] + "…"
    text = html.escape(text, quote=False).replace("@", "&#64;")
    return re.sub(r"([\\|~*_\x60\[\]])", r"\\\1", text)


def application(job):
    """Prefer a public web application over exposing a recruiter's email."""
    for key in ("apply_form_url", "external_url", "best_application_url"):
        url = str(job.get(key) or "").strip()
        if not url or any(ord(ch) < 32 for ch in url):
            continue
        try:
            parts = urlsplit(url)
            if (parts.scheme not in {"https", "http"} or not parts.hostname
                    or parts.username is not None or "\\" in parts.netloc
                    or any(c.isspace() for c in parts.netloc)):
                continue
        except ValueError:
            continue
        if url == job.get("jobroom_detail_url"):
            continue
        return "Apply", quote(url, safe=":/?#@!$&'()*+,;=%-._~")
    return "Job-Room", "https://www.job-room.ch/job-search/" + job["id"]


def listing(job, rank):
    title = field(job.get("title")) or "Untitled"
    company = field(job.get("company")) or "Unknown company"
    place = ", ".join(field(job[k], 100) for k in ("city", "canton") if job.get(k))
    date = field(job.get("publication_start"), 32)
    score = job.get("relevance_score") or 0
    label, url = application(job)
    row = (f"| {rank} | `{job['id']}` | {title} | {company} | {place} | {date} | "
           f"{score} | [{label}](<{url}>) |\n")
    matched = job.get("matched_queries")
    queries = ", ".join(map(str, matched)) if isinstance(matched, list) else ""
    preview = (
        f"### {rank}. {title} — {company}\n"
        f"- Location: {place}\n- Published: {date}\n"
        f"- API status: {field(job.get('status'))}\n- Relevance score: {score}\n"
        f"- Apply: {url}\n- Job-Room: https://www.job-room.ch/job-search/{job['id']}\n"
        f"- Matched queries: {field(queries, 900)}\n"
    )
    return row, preview


def render(header, jobs, run_id):
    """Return the issue and any overflow pages, without splitting a row or URL."""
    count = len(jobs)
    base = header + f"\n\n## Complete shortlist ({count} jobs)\n\n"
    pages = []
    page = TABLE
    previews = []
    for rank, job in enumerate(jobs, 1):
        row, preview = listing(job, rank)
        if size(TABLE + row) > LIMIT - 128:
            raise ValueError(f"Shortlist row {rank} exceeds the publication limit")
        if size(page) + size(row) > LIMIT - 128:
            pages.append(page)
            page = TABLE
        page += row
        if rank <= 40:
            previews.append((preview, job.get("description")))
    pages.append(page)

    if len(pages) == 1 and size(base) + size(page) <= LIMIT:
        body, comments = base + page, []
    else:
        comments = [f"## Job-Room shortlist {run_id} (part {i}/{len(pages)})\n\n{p}"
                    for i, p in enumerate(pages, 1)]
        body = base + f"All {count} rows in {len(pages)} numbered github-actions[bot] comments.\n"

    # Only the optional preview may shrink. Keep as many complete entries as fit.
    for excerpt_limit in (900, 300, 100, 0):
        entries = []
        for preview, description in previews:
            if excerpt_limit:
                preview += f"- Description excerpt: {field(description, excerpt_limit)}\n"
            entries.append(preview)
        if not excerpt_limit:
            while entries and size(body) + sum(map(size, entries)) + len(entries) + 80 > LIMIT:
                entries.pop()
        preview = f"\n## Automatic match preview ({len(entries)} of {count})\n\n" + "\n".join(entries)
        if size(body + preview) <= LIMIT:
            return body + preview, comments
    if size(body) > LIMIT:
        raise ValueError("Required report sections exceed the publication limit")
    return body, comments


def github(method, path, **fields):
    """Run only on the GitHub runner. Pass listing data as JSON, never as commands."""
    response = subprocess.run(
        ["gh", "api", "--method", method, f"repos/{os.environ['GITHUB_REPOSITORY']}/issues{path}",
         "--input", "-"], input=json.dumps(fields), text=True, stdout=subprocess.PIPE, check=True,
    )
    return json.loads(response.stdout)


def publish(run_id, health, body, comments):
    title = f"Job-Room scan result {run_id}"
    if health != "success":
        github("POST", "", title=f"Job-Room scan diagnostic {run_id}", body=body)
    elif not comments:
        github("POST", "", title=title, body=body)
    else:
        # A partial upload must never satisfy the Paris-day duplicate guard.
        issue = github("POST", "", title=f"Job-Room scan diagnostic {run_id}",
                       body="Shortlist publication incomplete. Do not consume this issue.")
        path = f"/{issue['number']}"
        for comment in comments:
            github("POST", path + "/comments", body=comment)
        github("PATCH", path, title=title, body=body)


if __name__ == "__main__":
    publish(os.environ["GITHUB_RUN_ID"], os.environ["SCAN_HEALTH"],
            Path("issue_body.md").read_text(encoding="utf-8"),
            json.loads(Path("issue_comments.json").read_text(encoding="utf-8")))
