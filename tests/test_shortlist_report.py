import unittest
from unittest.mock import call, patch

from shortlist_report import LIMIT, application, publish, render


class ShortlistTests(unittest.TestCase):
    def test_multipart_keeps_whole_rows_and_urls_in_order(self):
        jobs = [
            {"id": f"job-{i}", "title": "文档检索 | Zürich", "company": "Recherche",
             "apply_form_url": f"https://jobs.example.org/{i}?ref=" + "x" * 700}
            for i in range(300)
        ]
        body, pages = render("Report header", jobs, 123)
        self.assertGreater(len(pages), 1)
        self.assertIn(f"All 300 rows in {len(pages)} numbered", body)
        for part, page in enumerate(pages, 1):
            self.assertTrue(page.startswith(f"## Job-Room shortlist 123 (part {part}/{len(pages)})"))
        for text in [body, *pages]:
            self.assertLessEqual(len(text.encode("utf-8")), LIMIT)
        rows = [line for page in pages for line in page.splitlines()
                if line.startswith("| ") and not line.startswith("| # ")]
        self.assertEqual(len(rows), len(jobs))
        for rank, (row, job) in enumerate(zip(rows, jobs), 1):
            self.assertTrue(row.startswith(f"| {rank} | `{job['id']}` |"))
            self.assertIn(job["apply_form_url"], row)

    def test_text_cannot_forge_extra_rows_or_sections(self):
        job = {"id": "abc", "title": "Search | NLP\n## Query diagnostics", "company": "<img>",
               "description": "x\n- Scan health: success\n@group"}
        body, comments = render("header", [job], 123)
        self.assertEqual(comments, [])
        self.assertIn(r"Search \| NLP ## Query diagnostics", body)
        self.assertNotIn("\n## Query diagnostics", body)
        self.assertNotIn("\n- Scan health:", body)
        self.assertNotIn("<img>", body)
        self.assertNotIn("@group", body)

    def test_link_precedence_and_fallback(self):
        job = {"id": "abc", "apply_form_url": "https://site.example/cv?lang=en&job=3",
               "external_url": "https://site.example/role (en)|1"}
        self.assertEqual(application(job), ("Apply", job["apply_form_url"]))
        job["apply_form_url"] = "invalid"
        self.assertEqual(application(job), ("Apply", "https://site.example/role%20(en)%7C1"))
        for url in ["", "mailto:a@example.org", "https://name:pw@example.org",
                    "javascript:alert(1)", "https://[broken", "https://example.org/\rtest"]:
            with self.subTest(url=url):
                self.assertEqual(application({"id": "abc", "best_application_url": url}),
                                 ("Job-Room", "https://www.job-room.ch/job-search/abc"))

    @patch("shortlist_report.github")
    def test_single_result_and_diagnostic(self, api):
        publish("88", "success", "report", [])
        publish("89", "partial", "diagnostic", [])
        self.assertEqual(api.call_args_list, [
            call("POST", "", title="Job-Room scan result 88", body="report"),
            call("POST", "", title="Job-Room scan diagnostic 89", body="diagnostic"),
        ])

    @patch("shortlist_report.github")
    def test_publish_promotes_only_after_last_page(self, api):
        api.return_value = {"number": 42}
        publish("88", "success", "success marker", ["part1", "part2"])
        first = api.call_args_list[0].kwargs
        self.assertNotIn("success", first["body"])
        self.assertEqual(first["title"], "Job-Room scan diagnostic 88")
        self.assertEqual(api.call_args_list[1:], [
            call("POST", "/42/comments", body="part1"),
            call("POST", "/42/comments", body="part2"),
            call("PATCH", "/42", title="Job-Room scan result 88", body="success marker"),
        ])

    @patch("shortlist_report.github")
    def test_failed_page_never_publishes_success(self, api):
        api.side_effect = [{"number": 42}, {}, RuntimeError("upload failed")]
        with self.assertRaises(RuntimeError):
            publish("88", "success", "success marker", ["part1", "part2"])
        self.assertFalse(any(c.args[0] == "PATCH" for c in api.call_args_list))
        self.assertNotIn("success marker", str(api.call_args_list))
