#!/usr/bin/env python3
"""One-off scanner for Job-Room's public job-search API.

The script searches recent Swiss job advertisements with multilingual terms,
fetches full details, and writes deterministic JSON/CSV outputs under results/.
It uses only the public API used by the Job-Room web frontend.
"""

from __future__ import annotations

import csv
import html
import json
import re
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

import requests

BASE_URL = "https://www.job-room.ch"
SEARCH_URL = BASE_URL + "/jobadservice/api/jobAdvertisements/_search"
DETAIL_URL = BASE_URL + "/jobadservice/api/jobAdvertisements/{job_id}"
RESULTS_DIR = Path("results")
ONLINE_SINCE_DAYS = 7
# Match the public job-search UI. Keep the existing 500-row safety budget.
PAGE_SIZE = 20
MAX_PAGES_PER_QUERY = 500 // PAGE_SIZE
REQUEST_TIMEOUT = 40

# Search title families and content families in English, German, and French.
QUERIES = [
    "machine learning",
    "artificial intelligence",
    "data scientist",
    "research engineer",
    "applied scientist",
    "NLP",
    "natural language processing",
    "information retrieval",
    "search engineer",
    "semantic search",
    "knowledge graph",
    "RAG",
    "retrieval augmented generation",
    "reranking",
    "data engineer",
    "Python engineer",
    "maschinelles Lernen",
    "künstliche Intelligenz",
    "Datenwissenschaft",
    "Forschungsingenieur",
    "Informationsretrieval",
    "semantische Suche",
    "Wissensgraph",
    "intelligence artificielle",
    "apprentissage automatique",
    "science des données",
    "ingénieur de recherche",
    "traitement du langage naturel",
    "recherche d'information",
    "recherche sémantique",
    "graphe de connaissances",
]

RELEVANCE_TERMS = {
    "retrieval": 7,
    "information retrieval": 9,
    "search": 4,
    "semantic search": 8,
    "ranking": 7,
    "reranking": 9,
    "re-ranking": 9,
    "relevance": 6,
    "embedding": 5,
    "vector search": 7,
    "vector database": 5,
    "rag": 6,
    "retrieval-augmented": 8,
    "knowledge graph": 8,
    "graph rag": 9,
    "graphrag": 9,
    "ontology": 5,
    "sparql": 7,
    "natural language": 5,
    "nlp": 5,
    "language model": 4,
    "llm": 3,
    "evaluation": 5,
    "benchmark": 4,
    "information extraction": 6,
    "document understanding": 6,
    "multimodal": 6,
    "machine learning": 4,
    "data pipeline": 4,
    "decision support": 4,
    "wissensgraph": 8,
    "semantische suche": 8,
    "informationsretrieval": 9,
    "traitement du langage naturel": 6,
    "recherche sémantique": 8,
    "graphe de connaissances": 8,
}

NEGATIVE_TITLE_TERMS = [
    "senior", "staff", "principal", "lead ", "head of", "director", "manager",
    "consultant", "sales", "commercial", "medical", "radiology", "clinical",
]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/126 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-CH,en;q=0.9,de;q=0.7,fr;q=0.6",
    "Content-Type": "application/json",
    "Origin": BASE_URL,
    "Referer": BASE_URL + "/job-search",
}


def strip_html(value: Any) -> str:
    text = str(value or "")
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def description_list(job_content: dict[str, Any]) -> list[dict[str, Any]]:
    value = job_content.get("jobDescriptions") or []
    return value if isinstance(value, list) else []


def pick_description(job_content: dict[str, Any]) -> tuple[str, str, str]:
    descs = description_list(job_content)
    for preferred in ("en", "de", "fr", "it"):
        for item in descs:
            if isinstance(item, dict) and str(item.get("languageIsoCode", "")).lower() == preferred:
                return (
                    strip_html(item.get("title")),
                    strip_html(item.get("description")),
                    preferred,
                )
    if descs and isinstance(descs[0], dict):
        first = descs[0]
        return (
            strip_html(first.get("title")),
            strip_html(first.get("description")),
            str(first.get("languageIsoCode") or ""),
        )
    return "", "", ""


def normalize_job(raw: dict[str, Any], matched_queries: list[str]) -> dict[str, Any]:
    wrapper = raw.get("jobAdvertisement") if isinstance(raw, dict) else None
    job = wrapper if isinstance(wrapper, dict) else raw
    content = job.get("jobContent") or {}
    if not isinstance(content, dict):
        content = {}

    title, description, description_language = pick_description(content)
    company = content.get("company") or content.get("employer") or {}
    if not isinstance(company, dict):
        company = {}
    location = content.get("location") or {}
    if not isinstance(location, dict):
        location = {}
    employment = content.get("employment") or {}
    if not isinstance(employment, dict):
        employment = {}
    publication = job.get("publication") or {}
    if not isinstance(publication, dict):
        publication = {}
    apply_channel = content.get("applyChannel") or {}
    if not isinstance(apply_channel, dict):
        apply_channel = {}

    languages = content.get("languageSkills") or []
    if not isinstance(languages, list):
        languages = []

    job_id = str(job.get("id") or job.get("stellennummerEgov") or "")
    external_url = str(content.get("externalUrl") or "").strip()
    form_url = str(apply_channel.get("formUrl") or "").strip()
    email = str(apply_channel.get("emailAddress") or "").strip()
    detail_url = f"{BASE_URL}/job-search/detail/{job_id}" if job_id else ""

    text = f"{title} {description}".lower()
    score = sum(weight for term, weight in RELEVANCE_TERMS.items() if term in text)
    title_lower = title.lower()
    negative_flags = [term.strip() for term in NEGATIVE_TITLE_TERMS if term in title_lower]

    return {
        "id": job_id,
        "stellennummer_egov": job.get("stellennummerEgov"),
        "status": job.get("status"),
        "source_system": job.get("sourceSystem"),
        "title": title,
        "company": str(company.get("name") or "").strip(),
        "city": str(location.get("city") or location.get("communalName") or "").strip(),
        "postal_code": str(location.get("postalCode") or location.get("zipCode") or "").strip(),
        "canton": str(location.get("cantonCode") or "").strip(),
        "country": str(location.get("countryIsoCode") or "CH").strip(),
        "description_language": description_language,
        "language_skills": languages,
        "description": description,
        "publication_start": publication.get("startDate") or job.get("createdTime"),
        "publication_end": publication.get("endDate"),
        "employment_start": employment.get("startDate"),
        "employment_end": employment.get("endDate"),
        "permanent": employment.get("permanent"),
        "immediately": employment.get("immediately"),
        "workload_min": employment.get("workloadPercentageMin"),
        "workload_max": employment.get("workloadPercentageMax"),
        "work_forms": employment.get("workForms") or [],
        "reporting_obligation": bool(job.get("reportingObligation")),
        "company_website": company.get("website"),
        "apply_form_url": form_url,
        "apply_email": email,
        "external_url": external_url,
        "jobroom_detail_url": detail_url,
        "best_application_url": form_url or external_url or (f"mailto:{email}" if email else detail_url),
        "matched_queries": sorted(set(matched_queries)),
        "relevance_score": score,
        "negative_title_flags": negative_flags,
    }


def unpack_search_response(response: requests.Response) -> tuple[list[dict[str, Any]], int | None]:
    payload = response.json()
    total_header = response.headers.get("X-Total-Count")
    total = int(total_header) if total_header and total_header.isdigit() else None

    if isinstance(payload, list):
        if not all(isinstance(x, dict) for x in payload):
            raise ValueError('Search response contains non-object job entries')
        return payload, total
    if isinstance(payload, dict):
        for key in ("content", "jobs", "results"):
            value = payload.get(key)
            if isinstance(value, list):
                if total is None:
                    candidate_total = payload.get("totalElements")
                    if candidate_total is None:
                        candidate_total = payload.get("total")
                    if candidate_total is not None and (type(candidate_total) is not int or candidate_total < 0):
                        raise ValueError("Invalid Job-Room result count")
                    total = candidate_total
                if not all(isinstance(x, dict) for x in value):
                    raise ValueError('Search response contains non-object job entries')
                return value, total
    raise ValueError('Unrecognized Job-Room search response schema')


def listed_job_id(item: dict[str, Any]) -> str:
    wrapped = item.get("jobAdvertisement")
    job = wrapped if isinstance(wrapped, dict) else item
    return str(job.get("id") or job.get("stellennummerEgov") or "")


def next_search_url(response: requests.Response, expected_page: int) -> str | None:
    link = response.links.get("next")
    if link is None:
        return None
    target = urljoin(response.url, link["url"])
    parts = urlsplit(target)
    # A pagination link can point to the gateway's internal path and omit sort.
    # Use its page number, keeping the public UI's original sort and language.
    if target == response.url:
        raise ValueError("Job-Room returned a repeated pagination link")
    query = parse_qs(parts.query, keep_blank_values=True)
    if query.get("page") != [str(expected_page)] or query.get("size", [str(PAGE_SIZE)]) != [str(PAGE_SIZE)]:
        raise ValueError("Unexpected destination without the expected page and size in Job-Room pagination link")
    if query.get("sort", ["date_desc"]) != ["date_desc"]:
        raise ValueError("Job-Room pagination link changed the search order")
    params = {"page": expected_page, "size": PAGE_SIZE, "sort": "date_desc", "_ng": "ZW4="}
    return SEARCH_URL + "?" + urlencode(params)


def search_http_error(response: requests.Response, page_number: int, used_link: bool) -> str:
    # Issues are public. Keep only protocol metadata, never response bodies or cookies.
    media_type = response.headers.get("Content-Type", "").partition(";")[0].lower()
    kinds = {
        "application/json": "JSON",
        "application/problem+json": "problem JSON",
        "text/html": "HTML",
        "text/plain": "text",
    }
    route = "server next link" if used_link else "numbered page"
    message = f"HTTP {response.status_code} on page {page_number} ({route}, {kinds.get(media_type, 'other/unspecified')} response)"
    if media_type == "application/problem+json":
        try:
            problem = response.json()
        except ValueError:
            problem = None
        if isinstance(problem, dict):
            fields = ("type", "title", "detail", "message", "errorKey", "code", "reason")
            description = " ".join(problem[key][:2048].lower() for key in fields if isinstance(problem.get(key), str))
            markers = (
                (("captcha", "human verification"), "human verification"),
                (("authentication", "not authenticated", "login required", "sign in"), "authentication"),
                (("forbidden", "access denied", "restricted access"), "access restrictions"),
                (("if-match", "if-unmodified-since", "etag"), "a conditional request header"),
                (("rate limit", "too many requests", "retry later"), "a request limit"),
                (("page size", "pagination", "page limit", "result limit"), "a pagination limit"),
                (("please make use of provided filters to narrow your search result",), "a request to narrow the search filters"),
                (("maintenance", "temporarily unavailable"), "temporary unavailability"),
            )
            labels = [label for words, label in markers if any(word in description for word in words)]
            if labels:
                message += "; problem mentions " + ", ".join(labels)
            elif problem.get("title") == "Precondition Failed" and problem.get("message") == "error.http.412":
                message += "; generic Precondition Failed (error.http.412), no recognized cause"
            else:
                message += "; no specific cause identified in problem fields"
    request_id = response.headers.get("X-Request-ID", "")
    if re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", request_id):
        message += f", request ID {request_id}"
    return message


def search_query(session: requests.Session, query: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    reported_total: int | None = None
    error = ""

    body = {
        "workloadPercentageMin": 20,
        "workloadPercentageMax": 100,
        "permanent": None,
        "companyName": None,
        "onlineSince": ONLINE_SINCE_DAYS,
        "displayRestricted": False,
        "professionCodes": [],
        "keywords": [query],
        "communalCodes": [],
        "cantonCodes": [],
    }

    seen_ids: set[str] = set()
    seen_urls: set[str] = set()
    next_url = None
    for page in range(MAX_PAGES_PER_QUERY):
        try:
            params = None if next_url else {
                "sort": "date_desc", "_ng": "ZW4=", "page": page, "size": PAGE_SIZE,
            }
            response = session.post(next_url or SEARCH_URL, params=params, json=body, timeout=REQUEST_TIMEOUT)
            response.raise_for_status()
            seen_urls.add(response.url)
            page_rows, total = unpack_search_response(response)
            if reported_total is None:
                reported_total = total
            elif total is not None and total != reported_total:
                raise ValueError(f"Result count changed from {reported_total} to {total} while paging")

            page_ids = {listed_job_id(row) for row in page_rows}
            if "" in page_ids or len(page_ids) != len(page_rows) or seen_ids.intersection(page_ids):
                raise ValueError("Missing or duplicate job ID in search results")
            seen_ids.update(page_ids)
            rows.extend(page_rows)
            if reported_total is not None:
                if len(rows) == reported_total:
                    break
                if len(rows) > reported_total:
                    raise ValueError(f"Received more jobs than the reported {reported_total}")

            next_url = next_search_url(response, page + 1)
            if next_url in seen_urls:
                raise ValueError("Job-Room returned a repeated pagination link")
            if not page_rows or (not next_url and len(page_rows) < PAGE_SIZE):
                if reported_total is not None:
                    raise ValueError(f"Search ended after {len(rows)} of {reported_total} jobs")
                if next_url:
                    raise ValueError("Empty search page still advertises a next page")
                break
            time.sleep(0.35)
        except requests.HTTPError as exc:
            if exc.response is not None:
                error = search_http_error(exc.response, page + 1, next_url is not None)
            else:
                error = f"HTTPError: {exc}"
            break
        except Exception as exc:  # Preserve completed pages and continue with other queries.
            error = f"{type(exc).__name__}: {exc}"
            break
    else:
        error = f"Reached the {MAX_PAGES_PER_QUERY}-page limit before confirming the end of results"

    return rows, {
        "query": query,
        "reported_total": reported_total,
        "downloaded_rows": len(rows),
        "error": error,
    }


def fetch_detail(session: requests.Session, job_id: str) -> tuple[dict[str, Any] | None, str]:
    try:
        response = session.get(DETAIL_URL.format(job_id=job_id), timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict) or not payload:
            raise ValueError('Invalid Job-Room detail response schema')
        job = payload.get('jobAdvertisement', payload)
        if not isinstance(job, dict) or not isinstance(job.get('jobContent'), dict):
            raise ValueError('Job-Room detail response is missing jobContent')
        return payload, ""
    except Exception as exc:
        return None, f"{type(exc).__name__}: {exc}"


def write_csv(path: Path, jobs: list[dict[str, Any]]) -> None:
    fields = [
        "relevance_score", "title", "company", "city", "canton", "publication_start",
        "publication_end", "permanent", "workload_min", "workload_max", "status",
        "description_language", "negative_title_flags", "matched_queries",
        "best_application_url", "jobroom_detail_url", "id",
    ]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for job in jobs:
            row = {field: job.get(field) for field in fields}
            row["negative_title_flags"] = ",".join(job.get("negative_title_flags") or [])
            row["matched_queries"] = " | ".join(job.get("matched_queries") or [])
            writer.writerow(row)


def main() -> None:
    started_at_utc = datetime.now(timezone.utc).isoformat()
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    session = requests.Session()
    session.headers.update(HEADERS)

    raw_by_id: dict[str, dict[str, Any]] = {}
    matched_by_id: defaultdict[str, set[str]] = defaultdict(set)
    query_reports: list[dict[str, Any]] = []

    for index, query in enumerate(QUERIES, start=1):
        print(f"[{index}/{len(QUERIES)}] Searching: {query}", flush=True)
        rows, report = search_query(session, query)
        query_reports.append(report)
        print(json.dumps(report, ensure_ascii=False), flush=True)
        for item in rows:
            job_id = listed_job_id(item)
            raw_by_id.setdefault(job_id, item)
            matched_by_id[job_id].add(query)
        time.sleep(0.15)

    detailed_jobs: list[dict[str, Any]] = []
    detail_errors: dict[str, str] = {}
    total_unique = len(raw_by_id)
    print(f"Unique search results: {total_unique}", flush=True)

    for index, (job_id, summary) in enumerate(raw_by_id.items(), start=1):
        detail, error = fetch_detail(session, job_id)
        if error:
            detail_errors[job_id] = error
        normalized = normalize_job(detail or summary, sorted(matched_by_id[job_id]))
        detailed_jobs.append(normalized)
        if index % 50 == 0 or index == total_unique:
            print(f"Fetched details: {index}/{total_unique}; errors={len(detail_errors)}", flush=True)
        time.sleep(0.08)

    detailed_jobs.sort(
        key=lambda x: (
            -int(x.get("relevance_score") or 0),
            str(x.get("publication_start") or ""),
            str(x.get("title") or ""),
        ),
        reverse=False,
    )
    # Correct date ordering within identical relevance bands.
    detailed_jobs = sorted(
        detailed_jobs,
        key=lambda x: (int(x.get("relevance_score") or 0), str(x.get("publication_start") or "")),
        reverse=True,
    )

    shortlist = [
        job for job in detailed_jobs
        if int(job.get("relevance_score") or 0) >= 4
        and not job.get("negative_title_flags")
    ]

    report = {
        "started_at_utc": started_at_utc,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "api": {
            "search_url": SEARCH_URL,
            "detail_url_template": DETAIL_URL,
            "online_since_days": ONLINE_SINCE_DAYS,
            "page_size": PAGE_SIZE,
            "max_pages_per_query": MAX_PAGES_PER_QUERY,
        },
        "query_count": len(QUERIES),
        "queries": query_reports,
        "downloaded_rows_before_dedup": sum(int(x["downloaded_rows"]) for x in query_reports),
        "unique_job_count": len(detailed_jobs),
        "detail_error_count": len(detail_errors),
        "shortlist_count": len(shortlist),
        "status_counts": dict(Counter(str(job.get("status") or "UNKNOWN") for job in detailed_jobs)),
        "language_counts": dict(Counter(str(job.get("description_language") or "unknown") for job in detailed_jobs)),
        "detail_errors": detail_errors,
    }

    (RESULTS_DIR / "scan_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (RESULTS_DIR / "jobs_detailed.json").write_text(
        json.dumps(detailed_jobs, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (RESULTS_DIR / "shortlist.json").write_text(
        json.dumps(shortlist, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    write_csv(RESULTS_DIR / "shortlist.csv", shortlist)

    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
