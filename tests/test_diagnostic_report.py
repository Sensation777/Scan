import json
import os
from pathlib import Path
import tempfile
import textwrap
import unittest

from scan_jobroom import QUERIES
from unittest.mock import patch


WORKFLOW = Path(__file__).resolve().parents[1] / '.github/workflows/jobroom-scan.yml'
SOURCE = WORKFLOW.read_text(encoding='utf-8').split("python - <<'PY'\n", 1)[1]
SOURCE = textwrap.dedent(SOURCE.split('\n          PY', 1)[0])
SOURCE = SOURCE.replace('${{ github.run_id }}', '999')


class DiagnosticReportTests(unittest.TestCase):
    def render(self, report, shortlist, code='0'):
        previous = Path.cwd()
        with tempfile.TemporaryDirectory() as tmp:
            try:
                os.chdir(tmp)
                Path('results').mkdir()
                day = '2026-10-21'
                Path('issues.json').write_text(json.dumps([{
                    'title': 'Job-Room scan result 998',
                    'number': 42,
                    'created_at': day + 'T08:00:00Z',
                    'user': {'login': 'github-actions[bot]'},
                    'body': f'<!-- jobroom-scan:date={day};status=success -->\n- Scan health: success',
                }]), encoding='utf-8')
                if report is not None:
                    Path('results/scan_report.json').write_text(json.dumps(report), encoding='utf-8')
                if shortlist is not None:
                    Path('results/shortlist.json').write_text(json.dumps(shortlist), encoding='utf-8')
                with patch.dict(os.environ, {
                    'SCANNER_EXIT_CODE': code, 'SCAN_DAY': '2026-10-22',
                    'GITHUB_OUTPUT': str(Path(tmp) / 'outputs'),
                    'GITHUB_STEP_SUMMARY': str(Path(tmp) / 'summary'),
                }):
                    exec(compile(SOURCE, str(WORKFLOW), 'exec'), {})
                return Path('outputs').read_text(), Path('issue_body.md').read_text(encoding='utf-8')
            finally:
                os.chdir(previous)

    def valid_report(self):
        return {
            'generated_at_utc': '2026-10-22T01:30:00Z',
            'started_at_utc': '2026-10-22T01:00:00Z',
            'api': {'online_since_days': 7},
            'query_count': len(QUERIES), 'queries': [
                {'query': q, 'error': '', 'downloaded_rows': 0, 'reported_total': 0} for q in QUERIES
            ],
            'detail_error_count': 0, 'unique_job_count': 0, 'shortlist_count': 0,
            'downloaded_rows_before_dedup': 0,
        }

    def test_valid_empty_scan_has_success_marker(self):
        outputs, body = self.render(self.valid_report(), [])
        self.assertIn('health=success', outputs)
        self.assertIn('<!-- jobroom-scan:date=2026-10-22;status=success -->', body)

    def test_complete_shortlist_index_survives_preview_limit(self):
        report = self.valid_report()
        jobs = [{'id': f'id-{i}'} for i in range(41)]
        report.update(shortlist_count=41, unique_job_count=41, downloaded_rows_before_dedup=41)
        report['queries'][0].update(reported_total=41, downloaded_rows=41)
        outputs, body = self.render(report, jobs)
        self.assertIn('health=success', outputs)
        index = body.split('## Complete shortlist ID index')[1].split('## Query diagnostics')[0]
        self.assertIn('id-40', index)
        self.assertIn('preview (40 of 41)', body)

    def test_every_candidate_has_a_summary_even_beyond_preview(self):
        report = self.valid_report()
        jobs = [
            {'id': f'id-{i}', 'title': f'Job {i}', 'company': 'Lab', 'city': 'Bern',
             'canton': 'BE', 'publication_start': '2026-10-18', 'relevance_score': 6,
             'best_application_url': f'https://example.org/apply/{i}?a=1&b=2',
             'description': 'very long description ' * 80}
            for i in range(79)
        ]
        report.update(shortlist_count=79, unique_job_count=79, downloaded_rows_before_dedup=79)
        report['queries'][0].update(reported_total=79, downloaded_rows=79)
        outputs, body = self.render(report, jobs)
        self.assertIn('health=success', outputs)
        self.assertLessEqual(len(body.encode('utf-8')), 60000)
        self.assertIn('## Complete shortlist (79 jobs)', body)
        self.assertIn('preview (40 of 79)', body)
        rows = [line for line in body.splitlines() if line.startswith('| ') and 'id-' in line]
        self.assertEqual(len(rows), 79)
        for i, row in enumerate(rows):
            self.assertIn(f'| {i+1} | `id-{i}` | Job {i} | Lab | Bern, BE | 2026-10-18 | 6 |', row)
            self.assertIn(jobs[i]['best_application_url'], row)

    def test_oversized_single_link_cannot_be_a_truncated_success(self):
        report = self.valid_report()
        report.update(shortlist_count=1, unique_job_count=1, downloaded_rows_before_dedup=1)
        report['queries'][0].update(reported_total=1, downloaded_rows=1)
        job = {'id': 'a', 'apply_form_url': 'https://example.org/' + 'x' * 61000}
        outputs, body = self.render(report, [job])
        self.assertIn('health=partial', outputs)
        self.assertIn('status=partial', body)
        self.assertNotIn('Scan health: success', body)
        self.assertIn('Shortlist row 1 exceeds', body)

    def test_missing_shortlist_id_keeps_diagnostic(self):
        report = self.valid_report()
        report.update(shortlist_count=1, unique_job_count=1, downloaded_rows_before_dedup=1)
        report['queries'][0].update(reported_total=1, downloaded_rows=1)
        outputs, _ = self.render(report, [{}])
        self.assertIn('health=partial', outputs)

    def test_partial_scan_keeps_diagnostics(self):
        report = self.valid_report()
        report['queries'][0]['error'] = 'HTTP 503'
        outputs, body = self.render(report, [])
        self.assertIn('health=partial', outputs)
        self.assertIn('HTTP 503', body)
        self.assertNotIn('status=success', body)

    def test_crash_without_report_still_has_diagnostic(self):
        outputs, body = self.render(None, None, code='1')
        self.assertIn('health=failure', outputs)
        self.assertIn('No report file was produced', body)

    def test_malformed_report_still_has_diagnostic(self):
        outputs, body = self.render({'queries': 42}, [])
        self.assertIn('health=failure', outputs)
        self.assertIn('status=failure', body)

    def test_malformed_job_fields_do_not_hide_partial_diagnostic(self):
        report = self.valid_report()
        report['queries'][0]['error'] = 'HTTP 503'
        report['shortlist_count'] = 1
        outputs, body = self.render(report, [{'city': 42, 'description': 123, 'matched_queries': 42}])
        self.assertIn('health=partial', outputs)
        self.assertIn('HTTP 503', body)


if __name__ == '__main__':
    unittest.main()
