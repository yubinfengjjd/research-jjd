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

    def test_fullwidth_parentheses_and_adjacent_labels(self):
        text = '（PMID: 12345678）；PMID:11111111;PMID:22222222；DOI:10.5555/a;b(1)'
        self.assertEqual(['PMID:12345678', 'PMID:11111111', 'PMID:22222222', 'DOI:10.5555/a;b(1)'],
                         audit.extract_identifiers(text))

    def test_relationships_do_not_change_publication_type(self):
        for publication, relation, expected in [
            ('Journal Article', 'Preprint in', []),
            ('Retraction of Publication', 'Retraction of', []),
            ('Journal Article', 'Retraction in', ['RETRACTION']),
        ]:
            with self.subTest(publication=publication, relation=relation):
                record = {'source': 'MED', 'pubType': publication, 'commentCorrectionList': {
                    'commentCorrection': [{'type': 'Preprint in'}, {'type': relation}]}}
                self.assertEqual(expected, [r['code'] for r in audit._europe_risks(record)])

    def test_preprint_signals_independently(self):
        for record in [{'source': 'PPR'}, {'source': 'SRC:PPR'}, {'pubType': 'Preprint'},
                       {'pubTypeList': {'pubType': ['preprint-removal']}}]:
            with self.subTest(record=record):
                self.assertEqual(['PREPRINT_UNREVIEWED'], [r['code'] for r in audit._europe_risks(record)])

    def test_empty_or_unavailable_input_is_unverified(self):
        self.router = lambda request: FakeResponse(status=503)
        for ids in [[], ['PMID:1'], ['PMID:1', 'DOI:10.5555/a', 'arXiv:2401.01234']]:
            with self.subTest(ids=ids):
                report = self._run(ids, 'MANUAL_REVIEW')
                self.assertEqual(1, report['exit_code'])
                self.assertEqual(1, report['summary']['exit_code'])
                self.assertEqual(len(ids), report['counts'].get('FETCH_ERROR', 0))

    def test_incomplete_europe_result_shapes_are_fetch_errors(self):
        cases = [
            ('resultList missing', b'{}'),
            ('result missing', b'{"hitCount":0,"resultList":{}}'),
            ('resultList and hitCount missing', b'{"resultList":{}}'),
            ('hitCount missing with empty result', b'{"resultList":{"result":[]}}'),
            ('positive hitCount with empty result', b'{"hitCount":1,"resultList":{"result":[]}}'),
        ]
        for identifier in ('PMID:1', 'DOI:10.5555/a'):
            for label, body in cases:
                with self.subTest(identifier=identifier, label=label):
                    if identifier.startswith('DOI:'):
                        self.router = lambda request: (FakeResponse(body) if 'europepmc' in request.full_url
                                                       else FakeResponse(status=404))
                    else:
                        self.router = lambda request: FakeResponse(body)
                    report = self._run([identifier], 'MANUAL_REVIEW')
                    self.assertEqual('FETCH_ERROR', report['citations'][0]['status'])

    def test_bad_response_bodies_are_not_negative_search_results(self):
        for identifier, body in [('PMID:1', b'{'), ('PMID:1', b'\xff'),
                                 ('PMID:1', b'{"resultList":{"result":[null]}}'),
                                 ('DOI:10.5555/a', b'{'), ('arXiv:2401.01234', b'<feed'),
                                 ('arXiv:2401.01234', b'<html/>')]:
            with self.subTest(identifier=identifier, body=body):
                self.router = lambda request: FakeResponse(body)
                report = self._run([identifier], 'MANUAL_REVIEW')
                self.assertEqual('FETCH_ERROR', report['citations'][0]['status'])

    def test_only_complete_hitcount_zero_empty_result_is_not_found(self):
        self.router = lambda request: FakeResponse(b'{"hitCount":0,"resultList":{"result":[]}}')
        self.assertEqual('NOT_FOUND', self._run(['PMID:1'])['citations'][0]['status'])

    def test_cli_reports_partial_failure_and_counts_risks(self):
        def route(request):
            if 'EXT_ID:1%' in request.full_url:
                return FakeResponse(europe_result())
            return FakeResponse(status=503)

        self.router = route
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'source.md'
            path.write_text('PMID:1;PMID:2', encoding='utf-8')
            with contextlib.redirect_stdout(io.StringIO()) as stdout:
                code = audit.main(['--input', str(path), '--output-dir', temp])
            self.assertEqual(1, code)
            self.assertIn('risk_count: 1', stdout.getvalue())
            report = json.loads((Path(temp) / 'citation_audit_report.json').read_text(encoding='utf-8'))
            self.assertEqual({'VERIFIED': 1, 'FETCH_ERROR': 1}, report['counts'])

    def test_doi_requires_conclusive_absence_from_both_sources(self):
        empty = '{"hitCount":0,"resultList":{"result":[]}}'
        for europe, crossref, expected in [(empty, 404, 'NOT_FOUND'), ('{', 404, 'FETCH_ERROR'),
                                            (empty, 503, 'FETCH_ERROR'), (empty, 200, 'FETCH_ERROR')]:
            with self.subTest(europe=europe, crossref=crossref):
                self.router = lambda request: (FakeResponse(europe) if 'europepmc' in request.full_url
                                               else FakeResponse(b'{', status=crossref))
                report = self._run(['DOI:10.5555/a'])
                self.assertEqual(expected, report['citations'][0]['status'])
                self.assertNotEqual(0, report['exit_code'])

    def test_doi_crossref_malformed_shapes_are_fetch_errors(self):
        europe_empty = '{"hitCount":0,"resultList":{"result":[]}}'
        cases = [
            ('message missing', b'{}'),
            ('Europe-style hitCount shape', b'{"hitCount":0,"resultList":{"result":[]}}'),
            ('empty message object', b'{"message":{}}'),
        ]
        for label, crossref_body in cases:
            with self.subTest(label=label):
                self.router = lambda request: (FakeResponse(europe_empty) if 'europepmc' in request.full_url
                                               else FakeResponse(crossref_body, status=200))
                report = self._run(['DOI:10.5555/a'], 'MANUAL_REVIEW')
                self.assertEqual('FETCH_ERROR', report['citations'][0]['status'])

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
        self.assertEqual(1, report['summary']['risk_count'])
        self.assertIn('risk_count: 1', audit.format_markdown(report))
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
        self.assertEqual(1, report['summary']['risk_count'])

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
