import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import lint_manuscript
import manuscript_check


class ManuscriptTests(unittest.TestCase):
    def test_allowlist_only_exempts_lexical_warnings(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'Results_EN.md'
            path.write_text('Section 2 reports tumour size [1].', encoding='utf-8')
            findings = manuscript_check.check('results', path, medical_allowlist=['[1]', 'tumour', 'Section 2'])
            levels = {item['rule']: item['level'] for item in findings}
            self.assertEqual('ERROR', levels['numeric-citation'])
            self.assertEqual('WARN', levels['section-number'])
            self.assertEqual('INFO', levels['medical-context-allowlist'])
            self.assertNotIn('british-spelling', levels)

    def test_lint_preserves_source_and_remains_diagnostic(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'Results_EN.md'
            text = 'The primary endpoint did not improve.'
            path.write_text(text, encoding='utf-8')
            report = lint_manuscript.analyze(lint_manuscript.load_input(path))
            self.assertTrue(report['diagnostic_only'])
            self.assertEqual(text, path.read_text(encoding='utf-8'))

    def test_semantic_and_structural_warnings_cannot_be_allowlisted(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'Discussion_EN.md'
            path.write_text('This proves benefit. We report this in the Results section.', encoding='utf-8')
            findings = manuscript_check.check('discussion', path,
                                               medical_allowlist=['proves', 'Results section'])
            levels = {item['rule']: item['level'] for item in findings}
            self.assertEqual('WARN', levels['overclaim'])
            self.assertEqual('WARN', levels['section-mention'])
            self.assertNotIn('medical-context-allowlist', levels)
