import contextlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock


SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
import sys

sys.path.insert(0, str(SCRIPT_DIR))
import audit_citations as audit


class FakeResponse:
    def __init__(self, body=b"", status=200):
        self.body = body if isinstance(body, bytes) else body.encode("utf-8")
        self.status = status
        self.closed = False

    def read(self):
        return self.body

    def close(self):
        self.closed = True

    def getcode(self):
        return self.status


def europe_result(**fields):
    result = {
        "id": "12345678",
        "title": "A reproducible paper",
        "authorString": "A. Author",
        "journalTitle": "Journal of Tests",
        "pubYear": "2025",
        "abstractText": "A concise abstract.",
        "pubTypeList": {"pubType": ["Journal Article"]},
    }
    result.update(fields)
    return json.dumps({"hitCount": 1, "resultList": {"result": [result]}})


class CitationAuditTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.sleeps = []
        self.router = lambda request: FakeResponse(b"{}")

        def fake_urlopen(request, timeout=0):
            url = request.full_url if hasattr(request, "full_url") else str(request)
            headers = dict(getattr(request, "headers", {}))
            self.calls.append((url, float(timeout), headers))
            return self.router(request)

        self.urlopen_patch = mock.patch.object(audit.urllib.request, "urlopen", side_effect=fake_urlopen)
        self.sleep_patch = mock.patch.object(audit.time, "sleep", side_effect=self.sleeps.append)
        self.urlopen_patch.start()
        self.sleep_patch.start()

    def tearDown(self):
        self.sleep_patch.stop()
        self.urlopen_patch.stop()

    def _run(self, identifiers, expected_status=None):
        with tempfile.TemporaryDirectory() as temp:
            report = audit.audit_citations(identifiers, output_dir=temp, retries=2)
            self.assertTrue((Path(temp) / "citation_audit_report.json").is_file())
            self.assertTrue((Path(temp) / "citation_audit_report.md").is_file())
            if expected_status:
                self.assertEqual(expected_status, report["status"])
            return report

    def test_mixed_dirty_text_extraction_is_deduplicated(self):
        text = """
        PMID: 12345678; doi:10.5555/ABC?x=1&y=2. PMID:12345678.
        (arXiv:2401.01234v2), DOI:10.5555/abc?x=1&y=2 and PMID: bad.
        """
        identifiers = audit.extract_identifiers(text)
        self.assertEqual(
            ["PMID:12345678", "DOI:10.5555/abc?x=1&y=2", "arXiv:2401.01234v2"],
            identifiers,
        )

    def test_normal_pmid_uses_core_and_src_med(self):
        def route(request):
            self.assertIn("resultType=core", request.full_url)
            self.assertIn("SRC:MED", request.full_url)
            return FakeResponse(europe_result())

        self.router = route
        report = self._run(["PMID:12345678"], "PASS")
        citation = report["citations"][0]
        self.assertEqual("VERIFIED", citation["status"])
        self.assertEqual("A reproducible paper", citation["metadata"]["title"])
        self.assertEqual("A concise abstract.", citation["abstract"])

    def test_retraction_is_blocker(self):
        self.router = lambda request: FakeResponse(
            europe_result(pubTypeList={"pubType": ["Retracted Publication"]})
        )
        report = self._run(["PMID:12345678"], "BLOCKER")
        self.assertEqual("BLOCKER", report["citations"][0]["status"])
        self.assertEqual("RETRACTION", report["citations"][0]["risks"][0]["code"])
        self.assertEqual(2, report["exit_code"])

    def test_erratum_is_major_risk_without_blocking(self):
        self.router = lambda request: FakeResponse(
            europe_result(commentCorrectionList={"commentCorrection": [{"type": "Erratum"}]})
        )
        report = self._run(["PMID:12345678"], "PASS")
        citation = report["citations"][0]
        self.assertEqual("MAJOR_RISK", citation["status"])
        self.assertEqual("ERRATUM", citation["risks"][0]["code"])
        self.assertEqual(0, report["exit_code"])

    def test_missing_abstract_falls_back_to_ncbi(self):
        def route(request):
            if "europepmc" in request.full_url:
                return FakeResponse(europe_result(abstractText=""))
            return FakeResponse(
                '<PubmedArticle><AbstractText Label="BACKGROUND">NCBI abstract.</AbstractText></PubmedArticle>'
            )

        self.router = route
        report = self._run(["PMID:12345678"], "PASS")
        self.assertEqual("BACKGROUND: NCBI abstract.", report["citations"][0]["abstract"])
        self.assertFalse(any(r["code"] == "ABSTRACT_UNAVAILABLE" for r in report["citations"][0]["risks"]))

    def test_missing_abstract_emits_abstract_unavailable(self):
        self.router = lambda request: FakeResponse(europe_result(abstractText=""))
        report = self._run(["PMID:12345678"], "MANUAL_REVIEW")
        citation = report["citations"][0]
        self.assertEqual("ABSTRACT_UNAVAILABLE", citation["status"])
        self.assertIn("ABSTRACT_UNAVAILABLE", [risk["code"] for risk in citation["risks"]])
        self.assertEqual("MANUAL_REVIEW", report["overall_status"])
        self.assertEqual(1, report["exit_code"])

    def test_abstract_unavailable_propagates_to_overall_gate(self):
        self.router = lambda request: FakeResponse(europe_result(abstractText=""))
        report = self._run(["PMID:12345678"], "MANUAL_REVIEW")
        self.assertNotEqual("PASS", report["status"])
        self.assertNotEqual(0, report["summary"]["exit_code"])
        self.assertEqual("MANUAL_REVIEW", report["summary"]["status"])

    def test_doi_quotes_slash_and_special_characters_and_crossref_agent(self):
        doi = "DOI:10.5555/a/b?x=1&y=2"

        def route(request):
            if "europepmc" in request.full_url:
                expected = (
                    audit.EUROPE_PMC_SEARCH
                    + "?query=DOI:%2210.5555%2Fa%2Fb%3Fx%3D1%26y%3D2%22&resultType=core&format=json"
                )
                self.assertEqual(expected, request.full_url)
                return FakeResponse(json.dumps({"hitCount": 0, "resultList": {"result": []}}))
            self.assertEqual("EditorialQA/1.0 (mailto:editorial-qa@local)", request.get_header("User-agent"))
            self.assertIn("10.5555%2Fa%2Fb%3Fx%3D1%26y%3D2", request.full_url)
            return FakeResponse(json.dumps({"message": {"title": ["Posted work"], "type": "posted-content"}}))

        self.router = route
        report = self._run([doi], "PASS")
        citation = report["citations"][0]
        self.assertEqual("PREPRINT_UNREVIEWED", citation["status"])
        self.assertIn("POSTED_CONTENT", [risk["code"] for risk in citation["risks"]])

    def test_crossref_updated_by_retraction_is_blocker(self):
        def route(request):
            if "europepmc" in request.full_url:
                return FakeResponse(json.dumps({"hitCount": 0, "resultList": {"result": []}}))
            return FakeResponse(
                json.dumps({"message": {"relation": {"updated-by": [{"type": "retraction"}]}}})
            )

        self.router = route
        report = self._run(["DOI:10.5555/retracted"], "BLOCKER")
        self.assertIn("RETRACTION", [risk["code"] for risk in report["citations"][0]["risks"]])

    def test_crossref_top_level_updated_by_retraction_is_blocker(self):
        def route(request):
            if "europepmc" in request.full_url:
                return FakeResponse(json.dumps({"hitCount": 0, "resultList": {"result": []}}))
            return FakeResponse(
                json.dumps({"message": {"updated-by": [{"type": "retraction", "id": "10.5555/ret"}]}})
            )

        self.router = route
        report = self._run(["DOI:10.5555/top-level-retraction"], "BLOCKER")
        citation = report["citations"][0]
        self.assertEqual("BLOCKER", citation["status"])
        self.assertIn("RETRACTION", [risk["code"] for risk in citation["risks"]])

    def test_europe_doi_preprint_pub_types_and_ppr_source_are_explicit_risks(self):
        def route(request):
            if "europepmc" in request.full_url:
                return FakeResponse(
                    europe_result(
                        source="PPR",
                        pubTypeList={"pubType": ["Preprint", "preprint-removal"]},
                        abstractText="Preprint abstract.",
                    )
                )
            return FakeResponse(json.dumps({"message": {"title": ["Preprint work"], "type": "journal-article"}}))

        self.router = route
        report = self._run(["DOI:10.5555/preprint"], "PASS")
        citation = report["citations"][0]
        self.assertEqual("PREPRINT_UNREVIEWED", citation["status"])
        self.assertIn("PREPRINT_UNREVIEWED", [risk["code"] for risk in citation["risks"]])
        self.assertEqual(["Preprint", "preprint-removal"], citation["metadata"]["pub_types"])
        self.assertEqual("PPR", citation["metadata"]["source"])

    def test_arxiv_is_preprint_unreviewed(self):
        atom = """
        <feed xmlns="http://www.w3.org/2005/Atom">
          <entry><title> An arXiv result </title><summary>Abstract text.</summary>
          <published>2024-01-01T00:00:00Z</published><updated>2024-02-01T00:00:00Z</updated>
          <author><name>Researcher</name></author></entry>
        </feed>
        """
        self.router = lambda request: FakeResponse(atom)
        report = self._run(["arXiv:2401.01234"], "PASS")
        citation = report["citations"][0]
        self.assertEqual("PREPRINT_UNREVIEWED", citation["status"])
        self.assertEqual("An arXiv result", citation["metadata"]["title"])

    def test_timeout_retries_exponentially_then_404_is_not_found(self):
        attempts = {"count": 0}

        def route(request):
            attempts["count"] += 1
            if attempts["count"] < 3:
                raise TimeoutError("local timeout")
            return FakeResponse(b"", status=404)

        self.router = route
        report = self._run(["PMID:99999999"], "NOT_FOUND")
        self.assertEqual(3, attempts["count"])
        self.assertEqual([1, 2], self.sleeps)
        self.assertEqual(2, report["exit_code"])

    def test_ids_json_pending_claims_and_stdout_json(self):
        self.router = lambda request: FakeResponse(europe_result())
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            ids_path = root / "ids.json"
            output = root / "out"
            ids_path.write_text(
                json.dumps(
                    {
                        "citations": [{"type": "PMID", "value": "12345678"}, "PMID:12345678"],
                        "pending_claims": ["Claim awaits source"],
                    }
                ),
                encoding="utf-8",
            )
            before = sorted(path.name for path in root.iterdir())
            with mock.patch.object(audit.urllib.request, "urlopen", side_effect=lambda request, timeout=0: FakeResponse(europe_result())):
                stdout = io.StringIO()
                with contextlib.redirect_stdout(stdout):
                    code = audit.main(["--ids-json", str(ids_path), "--output-dir", str(output), "--json", "--retries", "0"])
            self.assertEqual(0, code)
            summary = json.loads(stdout.getvalue())
            self.assertEqual("PASS", summary["status"])
            self.assertEqual(["Claim awaits source"], summary["pending_claims"])
            self.assertEqual(1, len(summary["citations"]))
            self.assertEqual(before, sorted(path.name for path in root.iterdir() if path.name != "out"))
            self.assertEqual([], [path for path in root.iterdir() if path.name == "citation_audit_report.json"])

    def test_docx_input_is_read_without_writing_source_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            manuscript = root / "manuscript.docx"
            document_xml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                '<w:body><w:p><w:r><w:t>PMID:12345678</w:t></w:r></w:p></w:body></w:document>'
            )
            with zipfile.ZipFile(manuscript, "w") as archive:
                archive.writestr("word/document.xml", document_xml)
            self.assertEqual(["PMID:12345678"], audit.load_inputs(manuscript)[0])
            self.assertEqual(["manuscript.docx"], [path.name for path in root.iterdir()])


if __name__ == "__main__":
    unittest.main()
