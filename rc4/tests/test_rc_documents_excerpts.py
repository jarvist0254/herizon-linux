"""Synthetic checks for honest, bounded document excerpts."""
from datetime import date
import hashlib
import sys
import types
import unittest
from unittest.mock import patch

try:
    import fcntl  # noqa: F401 -- provided by Linux in production
except ImportError:
    # Only the in-memory answer logic is exercised on Windows.
    with patch.dict(sys.modules, {'fcntl': types.ModuleType('fcntl')}):
        from li import rc_documents as documents
else:
    from li import rc_documents as documents


class BoundedExcerptTests(unittest.TestCase):
    def document(self, lines, name='report.txt'):
        checksum = hashlib.sha256('\n'.join(lines).encode('utf-8')).hexdigest()
        return documents._Document('/synthetic/scope', name, tuple(lines), checksum)

    def answer(self, doc, query, *, explicit_find=False):
        scan = documents._Scan([doc], search_only=doc.lines is None)
        with patch.object(documents, '_scan_roots', return_value=scan):
            return documents._answer(query, [{}], date(2027, 1, 2), explicit_find=explicit_find)

    def test_thirteen_matching_lines_disclose_omission_in_both_languages(self):
        rows = ['River birch observation %02d: fictional note.' % i for i in range(1, 13)]
        rows.append('River birch closing balance: 7 654 EUR.')
        doc = self.document(rows)
        cases = (
            ('Summarize river birch in my document.', 'showing 8 of 13 nonblank lines',
             'other lines were omitted', 'not a complete summary', 'Cited passages:'),
            ('Résume river birch dans mon document.', '8 lignes non vides sur 13',
             'les autres lignes ont été omises', 'pas un résumé complet', 'Passages cités :'),
        )
        for query, count, omitted, summary, title in cases:
            with self.subTest(query=query):
                answer = self.answer(doc, query)
                self.assertIn(count, answer)
                self.assertIn(omitted, answer)
                self.assertIn(summary, answer)
                self.assertLess(answer.index(count), answer.index(title))
                self.assertLess(answer.index(count), answer.index('[%s:1]' % doc.path))
                for i in range(1, 9):
                    self.assertIn(rows[i - 1] + ' [%s:%d]' % (doc.path, i), answer)
                self.assertNotIn('7 654 EUR', answer)
                self.assertNotIn('[%s:13]' % doc.path, answer)

    def test_eight_nonblank_lines_with_blanks_do_not_warn(self):
        rows = ['']
        for i in range(1, 9):
            rows.extend(('River birch note %02d.' % i, '   '))
        doc = self.document(rows)
        for query in ('Find river birch in my document.', 'Cherche river birch dans mon fichier.'):
            with self.subTest(query=query):
                answer = self.answer(doc, query)
                self.assertNotIn('omitted', answer)
                self.assertNotIn('omises', answer)
                self.assertNotIn('Selected excerpts only', answer)
                self.assertNotIn('Extraits sélectionnés uniquement', answer)
                for i in range(1, 9):
                    self.assertIn('River birch note %02d. [%s:%d]' % (i, doc.path, i * 2), answer)

    def test_ninth_nonblank_line_triggers_warning(self):
        lines = ['River birch entry %d.' % i for i in range(1, 10)]
        answer = self.answer(self.document(lines), 'Find river birch in my document.')
        self.assertIn('showing 8 of 9 nonblank lines', answer)
        self.assertNotIn('River birch entry 9.', answer)

    def test_line_truncation_and_bounded_warning_are_both_visible(self):
        lines = ['Amber harbour ' + ('ordinary fictional text ' * 40) + 'HIDDEN-AT-END']
        lines.extend('Neutral appendix entry %d.' % i for i in range(1, 9))
        doc = self.document(lines)
        answer = self.answer(doc, 'Find amber harbour in my document.')
        self.assertIn('showing 8 of 9 nonblank lines', answer)
        self.assertIn('[truncated] [%s:1]' % doc.path, answer)
        self.assertNotIn('HIDDEN-AT-END', answer)
        self.assertLess(answer.index('other lines were omitted'), answer.index('[truncated]'))

    def test_changed_content_is_not_stale_and_keeps_citation(self):
        def make(value):
            return self.document(['Solar lantern allocation: ' + value + '.'] +
                                 ['Neutral archival entry %d.' % i for i in range(1, 10)])
        before = make('4 321 EUR')
        after = make('5 987 EUR')
        original = self.answer(before, 'Find solar lantern in my document.')
        changed = self.answer(after, 'Trouve solar lantern dans mon document.')
        self.assertIn('4 321 EUR. [%s:1]' % before.path, original)
        self.assertIn('5 987 EUR. [%s:1]' % after.path, changed)
        self.assertNotIn('4 321 EUR', changed)
        self.assertIn(before.digest[:16], original)
        self.assertIn(after.digest[:16], changed)
        self.assertIn('10', changed)
        self.assertIn('omises', changed)

    def test_warning_precedes_specialized_invoice_result(self):
        lines = ['Invoice ZX-INV-1394', 'Total: 200 EUR'] + ['Note %d.' % i for i in range(1, 9)]
        doc = self.document(lines, 'invoice-ZX-INV-1394.txt')
        answer = self.answer(doc, 'What is the total amount of invoice ZX-INV-1394?')
        self.assertIn('Printed total:', answer)
        self.assertLess(answer.index('other lines were omitted'), answer.index('Printed total:'))
        self.assertIn('200 EUR [%s:2]' % doc.path, answer)

    def test_search_only_and_no_grant_do_not_expose_text(self):
        doc = documents._Document('/synthetic/scope', 'report.txt', None, None)
        result = self.answer(doc, 'report.txt', explicit_find=True)
        self.assertIn('Filename found:', result)
        self.assertIn('Text reading is not permitted', result)
        self.assertNotIn('Selected excerpts only', result)
        no_scope = documents._answer('report.txt', [], date(2027, 1, 2), explicit_find=True)
        self.assertIn('No document folder is permitted', no_scope)
        self.assertNotIn('report.txt', no_scope)


if __name__ == '__main__':
    unittest.main()
