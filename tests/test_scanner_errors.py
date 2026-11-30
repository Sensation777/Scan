import unittest
from urllib.parse import parse_qs, urlsplit
from unittest.mock import Mock, patch

import requests

from scan_jobroom import SEARCH_URL, fetch_detail, search_query, unpack_search_response


def response(payload):
    result = Mock()
    result.json.return_value = payload
    result.headers = {}
    result.url = SEARCH_URL
    result.links = {}
    return result


class ScannerErrorTests(unittest.TestCase):
    def test_public_ui_pagination_handles_more_than_five_pages(self):
        session = Mock()
        jobs = [{"id": str(n)} for n in range(107)]
        pages = []
        for offset in range(0, len(jobs), 20):
            page = response(jobs[offset:offset + 20])
            page.headers["X-Total-Count"] = str(len(jobs))
            pages.append(page)
        session.post.side_effect = pages
        with patch("scan_jobroom.time.sleep"):
            rows, report = search_query(session, "data engineer")
        self.assertFalse(report["error"])
        self.assertEqual(rows, jobs)
        for index, call in enumerate(session.post.call_args_list):
            self.assertEqual(call.kwargs["params"]["page"], index)
            self.assertEqual(call.kwargs["params"]["size"], 20)

    def test_empty_search_is_valid(self):
        self.assertEqual(unpack_search_response(response([])), ([], None))

    def test_empty_wrapped_search_is_valid(self):
        for key in ('content', 'jobs', 'results'):
            with self.subTest(key=key):
                self.assertEqual(unpack_search_response(response({key: []})), ([], None))

    def test_unknown_search_schema_is_error(self):
        for payload in (None, {}, {'error': 'unavailable'}, 'error'):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                unpack_search_response(response(payload))

    def test_malformed_rows_are_not_silently_dropped(self):
        for payload in ([{}, None], {'content': ['not a job']}):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                unpack_search_response(response(payload))

    def test_http_error_is_recorded(self):
        session = Mock()
        session.post.return_value.raise_for_status.side_effect = requests.HTTPError('503')
        rows, report = search_query(session, 'retrieval')
        self.assertEqual(rows, [])
        self.assertIn('HTTPError', report['error'])

    def test_unknown_schema_is_recorded_as_query_error(self):
        session = Mock()
        session.post.return_value = response({'error': 'upstream unavailable'})
        rows, report = search_query(session, 'retrieval')
        self.assertEqual(rows, [])
        self.assertIn('ValueError', report['error'])

    def test_invalid_detail_is_recorded(self):
        for payload in ([], {}, None, {'error': 'not found'}, {'jobAdvertisement': []}):
            with self.subTest(payload=payload):
                session = Mock()
                session.get.return_value = response(payload)
                detail, error = fetch_detail(session, 'id')
                self.assertIsNone(detail)
                self.assertIn('ValueError', error)

    def test_valid_detail_shapes(self):
        job = {'id': '123', 'jobContent': {}}
        for payload in (job, {'jobAdvertisement': job}):
            with self.subTest(payload=payload):
                session = Mock()
                session.get.return_value = response(payload)
                self.assertEqual(fetch_detail(session, '123'), (payload, ''))


class SearchPaginationTests(unittest.TestCase):
    def setUp(self):
        self.session = Mock()
        size = patch("scan_jobroom.PAGE_SIZE", 2)
        sleep = patch("scan_jobroom.time.sleep")
        size.start()
        sleep.start()
        self.addCleanup(size.stop)
        self.addCleanup(sleep.stop)

    def page(self, ids, total=None, next_link=None, url=SEARCH_URL):
        result = response([{"id": job_id} for job_id in ids])
        result.url = url
        if total is not None:
            result.headers["X-Total-Count"] = str(total)
        if next_link is not None:
            result.links = {"next": {"url": next_link}}
        return result

    def scan(self, *pages):
        self.session.post.side_effect = pages
        return search_query(self.session, "retrieval")

    def test_exact_total_needs_no_extra_request(self):
        _, report = self.scan(self.page(["a", "b"], 2))
        self.assertEqual(report["error"], "")
        self.assertEqual(self.session.post.call_count, 1)

    def test_wrapped_zero_is_preserved(self):
        self.assertEqual(unpack_search_response(response({"content": [], "totalElements": 0})), ([], 0))

    def test_follows_server_link_and_reuses_public_query(self):
        target = SEARCH_URL + "?page=1&size=2&sort=date_desc"
        _, report = self.scan(self.page(["a"], 3, "?page=1&size=2&sort=date_desc"), self.page(["b", "c"], 3, url=target))
        first, second = self.session.post.call_args_list
        self.assertFalse(report["error"])
        self.assertEqual(second.args[0].split("?")[0], SEARCH_URL)
        self.assertEqual(parse_qs(urlsplit(second.args[0]).query),
                         {"page": ["1"], "size": ["2"], "sort": ["date_desc"], "_ng": ["ZW4="]})
        self.assertIsNone(second.kwargs["params"])
        self.assertEqual(second.kwargs["json"], first.kwargs["json"])
        self.assertIs(first.kwargs["json"]["displayRestricted"], False)

    def test_gateway_link_uses_only_paging_metadata_on_public_endpoint(self):
        issued_link = "https://upstream.invalid/api/_search?page=1&size=2&sort=date_desc&displayRestricted=true"
        _, report = self.scan(self.page(["a", "b"], 3, issued_link), self.page(["c"], 3))
        first, second = self.session.post.call_args_list
        self.assertFalse(report["error"])
        self.assertEqual(second.args[0].split("?")[0], SEARCH_URL)
        self.assertEqual(parse_qs(urlsplit(second.args[0]).query),
                         {"page": ["1"], "size": ["2"], "sort": ["date_desc"], "_ng": ["ZW4="]})
        self.assertEqual(first.kwargs["json"], second.kwargs["json"])
        self.assertFalse(second.kwargs["json"]["displayRestricted"])

    def test_gateway_link_without_sort_keeps_original_order_and_language(self):
        _, report = self.scan(self.page(["a", "b"], 3, "/api/_search/jobs?page=1&size=2"), self.page(["c"], 3))
        self.assertFalse(report["error"])
        next_query = parse_qs(urlsplit(self.session.post.call_args_list[1].args[0]).query)
        self.assertEqual(next_query["sort"], ["date_desc"])
        self.assertEqual(next_query["_ng"], ["ZW4="])

    def test_changed_sort_remains_partial(self):
        _, report = self.scan(self.page(["a", "b"], 3, "?page=1&size=2&sort=score"))
        self.assertIn("changed the search order", report["error"])
        self.assertEqual(self.session.post.call_count, 1)

    def test_gateway_page_cannot_skip_results_or_change_page_size(self):
        for query in ("page=2&size=2", "page=1&size=1", "page=1&page=2"):
            with self.subTest(query=query):
                _, report = self.scan(self.page(["a", "b"], 3, "https://upstream.invalid/?" + query))
                self.assertIn("expected page and size", report["error"])

    def test_numbered_fallback_without_server_link(self):
        _, report = self.scan(self.page(["a", "b"], 3), self.page(["c"], 3))
        self.assertFalse(report["error"])
        self.assertEqual(self.session.post.call_args_list[1].kwargs["params"]["page"], 1)

    def test_refuses_unexpected_next_destination(self):
        _, report = self.scan(self.page(["a", "b"], 3, "https://example.org/"))
        self.assertIn("destination", report["error"])
        self.assertEqual(self.session.post.call_count, 1)

    def test_failed_second_page_keeps_first_page_and_stops(self):
        failed = requests.Response()
        failed.status_code = 412
        failed.url = SEARCH_URL + "?page=1"
        failed.headers["Content-Type"] = "text/html; charset=utf-8"
        failed._content = b"private response"
        rows, report = self.scan(self.page(["a", "b"], 3), failed)
        self.assertEqual(len(rows), 2)
        self.assertEqual(report["reported_total"], 3)
        self.assertIn("HTTP 412 on page 2 (numbered page, HTML response)", report["error"])
        self.assertNotIn("private", report["error"])
        self.assertEqual(self.session.post.call_count, 2)

    def test_problem_json_reports_only_recognized_categories(self):
        denied = requests.Response()
        denied.status_code = 412
        denied.url = SEARCH_URL
        denied.headers["Content-Type"] = "application/problem+json"
        for body, expected in (
            (b'{"title":"Precondition failed","detail":"Human verification required: private"}', "human verification"),
            (b'{"title":"Invalid Search Parameters","message":"Please make use of provided filters to narrow your search result."}', "a request to narrow the search filters"),
            (b'{"message":"private"}', "no specific cause identified"),
            (b'not json private', "HTTP 412"),
        ):
            with self.subTest(body=body):
                denied._content = body
                _, report = self.scan(self.page(["a", "b"], 3), denied)
                self.assertIn(expected, report["error"])
                self.assertNotIn("private", report["error"])

    def test_short_page_does_not_prove_completeness(self):
        _, report = self.scan(self.page(["a"], 3))
        self.assertIn("1 of 3", report["error"])

    def test_repeated_or_missing_ids_do_not_prove_completeness(self):
        for last in (["b", "c"], ["", "c"]):
            with self.subTest(last=last):
                _, report = self.scan(self.page(["a", "b"], 4), self.page(last, 4))
                self.assertIn("job ID", report["error"])

    def test_repeated_link_stops_without_requesting_it_twice(self):
        _, report = self.scan(self.page(["a", "b"], 3, SEARCH_URL))
        self.assertIn("repeated pagination link", report["error"])
        self.assertEqual(self.session.post.call_count, 1)

    def test_changing_total_is_reported(self):
        _, report = self.scan(self.page(["a", "b"], 3), self.page(["c", "d"], 4))
        self.assertIn("count changed", report["error"])

    def test_page_cap_requires_evidence_of_completion(self):
        with patch("scan_jobroom.MAX_PAGES_PER_QUERY", 1):
            _, report = self.scan(self.page(["a", "b"]))
        self.assertIn("limit", report["error"])


if __name__ == '__main__':
    unittest.main()
