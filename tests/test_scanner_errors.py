import unittest
from unittest.mock import Mock

import requests

from scan_jobroom import fetch_detail, search_query, unpack_search_response


def response(payload):
    result = Mock()
    result.json.return_value = payload
    result.headers = {}
    return result


class ScannerErrorTests(unittest.TestCase):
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


if __name__ == '__main__':
    unittest.main()
