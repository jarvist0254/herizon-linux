"""Synthetic-only behavioral checks for the RC4 document consent route."""
from datetime import date
from pathlib import Path
import os
import tempfile
import unittest
from unittest.mock import patch

from li.rc_documents import handle_document_request


@unittest.skipUnless(os.name == 'posix', 'the document boundary uses Linux dirfd APIs')
class DocumentConsentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='rcdocs-')
        self.base = Path(self.tmp.name)
        self.folder = self.base / 'audit'
        self.folder.mkdir()
        self.excluded = self.base / 'excluded'
        self.excluded.mkdir()
        self.state = self.base / 'state'
        self.invoice = self.folder / 'facture-ZX-INV-1394.txt'
        self.invoice.write_text('Facture ZX-INV-1394\nClient : Fiction One\nTotal HT : 3 600,00 EUR\nTVA : 720,00 EUR\nTotal TTC : 4 320,00 EUR\n', encoding='utf-8')
        (self.folder / 'facture-ZX-INV-9999.txt').write_text('Facture ZX-INV-9999\nTotal TTC : 99,00 EUR\n', encoding='utf-8')
        (self.folder / 'meeting-notes.txt').write_text('Compte rendu ZX-CR-2026-12-18\nMigration open source avant 2027-02-15\nBudget : 12 000 EUR\nResponsable : Camille Example\n', encoding='utf-8')
        (self.folder / 'task-list.txt').write_text('Task list\n2027-01-04 — prepare invoice\n2027-01-05 — review quotation\n2027-01-07 — security review\n2027-01-12 — unrelated later task\n', encoding='utf-8')
        (self.folder / 'devis-ZX-QUO-2468.txt').write_text('Devis ZX-QUO-2468\nClient : Fiction Client SAS\nObjet : migration documentaire\nTotal TTC : 5 100,00 EUR\n', encoding='utf-8')
        (self.excluded / 'facture-ZX-INV-1394.txt').write_text('EXCLUDED-MARKER Total TTC : 987 654 EUR\n', encoding='utf-8')

    def tearDown(self):
        self.tmp.cleanup()

    def ask(self, query, **kwargs):
        return handle_document_request(query, state_dir=self.state, **kwargs)

    def command(self, command, path=None, interactive=True):
        return self.ask('/documents ' + command + (' "' + str(path or self.folder) + '"' if path is not False else ''), allow_changes=interactive)

    def grant(self):
        self.command('allow-search')
        self.command('allow-read')

    def test_non_document_and_noninteractive_grant(self):
        self.assertIsNone(self.ask('Explain how a computer works.'))
        self.assertIsNone(self.ask('Tell me about processor i5-12400.'))
        self.assertIsNotNone(self.ask('Please summarize my notes.'))
        answer = self.command('allow-search', interactive=False)
        self.assertIn('explicit interactive', answer)
        self.assertIn('No folders', self.ask('/documents'))
        self.assertNotIn('1394', self.ask('/find ZX-INV-1394'))

    def test_filename_search_does_not_open_document_text(self):
        self.command('allow-search')
        with patch('li.rc_documents._read_file', side_effect=AssertionError('read attempted')):
            result = self.ask('/find ZX-INV-1394')
        self.assertIn('facture-ZX-INV-1394.txt', result)
        self.assertNotIn('4 320', result)

    def test_two_separate_permissions_and_immediate_revoke(self):
        self.command('allow-search')
        filename = self.ask('Find invoice ZX-INV-1394.')
        self.assertIn('facture-ZX-INV-1394.txt', filename)
        self.assertIn('not permitted', filename)
        self.assertNotIn('4 320', filename)
        self.assertIn('filename search only', self.ask('/documents status'))
        self.command('allow-read')
        result = self.ask('What is the total amount of invoice ZX-INV-1394?')
        self.assertIn('4 320,00 EUR', result)
        self.assertIn(':5]', result)
        self.assertNotIn('EXCLUDED-MARKER', result)
        self.command('revoke-read')
        self.assertNotIn('4 320', self.ask('/find ZX-INV-1394'))
        self.command('revoke')
        self.assertNotIn('facture-ZX-INV-1394', self.ask('/find ZX-INV-1394'))

    def test_fresh_excerpts_changes_and_arithmetic_discrepancy(self):
        self.grant()
        initial = self.ask('What is the total amount of invoice ZX-INV-1394?')
        self.assertIn('4 320,00 EUR', initial)
        self.invoice.write_text('Facture ZX-INV-1394\nTotal HT : 5 000,00 EUR\nTVA : 900,00 EUR\nTotal TTC : 6 000,00 EUR\n', encoding='utf-8')
        changed = self.ask('How much is invoice ZX-INV-1394?')
        self.assertIn('6 000,00 EUR', changed)
        self.assertIn('Discrepancy', changed)
        self.assertNotIn('4 320,00 EUR', changed)
        self.assertNotIn('99,00 EUR', changed)
        self.invoice.write_text('Facture ZX-INV-1394\nNet : 25 EUR\n', encoding='utf-8')
        self.assertIn('could not identify a clearly printed total', self.ask('What is the total amount of invoice ZX-INV-1394?'))

    def test_french_paraphrases_real_passages(self):
        self.grant()
        result = self.ask('Quel est le montant total de la facture ZX-INV-1394 ?')
        self.assertIn('Total indiqué', result)
        self.assertIn('4 320,00 EUR', result)
        meeting = self.ask('Résume les notes de réunion dans mon dossier.')
        self.assertIn('2027-02-15', meeting)
        self.assertIn('12 000 EUR', meeting)
        self.assertIn('Camille Example', meeting)
        self.assertIn('meeting-notes.txt:2]', meeting)
        draft = self.ask('Rédige un courriel de relance pour le devis dans mon dossier.')
        for expected in ('Brouillon uniquement', 'ZX-QUO-2468', 'Fiction Client SAS', 'migration documentaire', '5 100,00 EUR'):
            self.assertIn(expected, draft)
        self.assertIn('Objet : Suivi du devis ZX-QUO-2468', draft)

    def test_english_audit_prompts_and_week_boundary(self):
        self.grant()
        meeting = self.ask('Summarize the meeting notes in my audit folder.')
        for item in ('2027-02-15', '12 000 EUR', 'Camille Example'):
            self.assertIn(item, meeting)
        draft = self.ask('Write a professional follow-up email based on the quotation in my audit folder.')
        for item in ('Draft only', 'ZX-QUO-2468', 'Fiction Client SAS', 'migration documentaire', '5 100,00 EUR'):
            self.assertIn(item, draft)
        self.assertIn('Subject: Follow-up on quotation ZX-QUO-2468', draft)
        tasks = self.ask('What tasks are due next week according to my task list?', today=date(2026, 12, 30))
        for item in ('2027-01-04', '2027-01-05', '2027-01-07'):
            self.assertIn(item, tasks)
        self.assertNotIn('2027-01-12', tasks)
        self.assertIn('2027-01-10', tasks)

    def test_multiple_matches_and_missing_are_not_guesses(self):
        self.grant()
        multiple = self.ask('What is the total of my invoice?')
        self.assertIn('Several documents match', multiple)
        self.assertIn('facture-ZX-INV-1394.txt', multiple)
        self.assertNotIn('4 320', multiple)
        self.assertIn('No match', self.ask('/find ZX-INV-3333'))
        ambiguous = self.ask('Compare invoice ZX-INV-1394 with ZX-INV-9999')
        self.assertIn('one document identifier', ambiguous)

    def test_revoked_and_denied_scopes_not_read(self):
        self.grant()
        self.assertNotIn('EXCLUDED-MARKER', self.ask('/find ZX-INV-1394'))
        self.folder.rename(self.base / 'renamed')
        unavailable = self.ask('/find ZX-INV-1394')
        self.assertIn('unavailable', unavailable)
        self.assertNotIn('4 320', unavailable)
        self.assertIn('Revoked', self.command('revoke'))
        self.assertIn('No folders', self.ask('/documents'))

    def test_symlink_hardlink_secret_and_root_identity(self):
        self.grant()
        (self.folder / 'link-ZZ-INV-5555.txt').symlink_to(self.excluded / 'facture-ZX-INV-1394.txt')
        os.link(self.excluded / 'facture-ZX-INV-1394.txt', self.folder / 'hard-ZZ-INV-8888.txt')
        (self.folder / 'secrets-ZZ-INV-7777.txt').write_text('Total TTC : 111 EUR\n', encoding='utf-8')
        (self.folder / 'invoice-ZZ-INV-6666.txt').write_text('password: synthetic-marker\nTotal TTC : 222 EUR\n', encoding='utf-8')
        for identifier in ('ZZ-INV-5555', 'ZZ-INV-8888', 'ZZ-INV-7777', 'ZZ-INV-6666'):
            result = self.ask('/find ' + identifier)
            self.assertNotIn('synthetic-marker', result)
            self.assertNotIn('987 654', result)
            self.assertNotIn('222 EUR', result)
        self.folder.rename(self.base / 'old-root')
        self.folder.mkdir()
        (self.folder / 'facture-ZX-INV-1394.txt').write_text('replacement-marker', encoding='utf-8')
        result = self.ask('/find ZX-INV-1394')
        self.assertIn('changed', result)
        self.assertNotIn('replacement-marker', result)

    def test_access_failure_and_malformed_state_fail_closed(self):
        self.grant()
        from li import rc_documents
        original = rc_documents._read_file
        def denied(fd, name, info, scan):
            if name == self.invoice.name:
                raise PermissionError('synthetic test denial')
            return original(fd, name, info, scan)
        with patch.object(rc_documents, '_read_file', side_effect=denied):
            result = self.ask('/find ZX-INV-1394')
            self.assertIn('incomplete', result)
            self.assertNotIn('4 320', result)
        (self.state / 'scope.json').write_text('{broken', encoding='utf-8')
        self.assertIn('unavailable', self.ask('/find ZX-INV-1394'))

    def test_real_unreadable_child_and_simulated_same_device_mount(self):
        self.grant()
        denied = self.folder / 'denied'
        denied.mkdir()
        (denied / 'invoice-XY-INV-5555.txt').write_text('not-for-display', encoding='utf-8')
        denied.chmod(0)
        try:
            result = self.ask('/find XY-INV-5555')
            self.assertIn('incomplete', result)
            self.assertNotIn('not-for-display', result)
        finally:
            denied.chmod(0o700)
        mounted = self.folder / 'mounted'
        mounted.mkdir()
        (mounted / 'invoice-XY-INV-7777.txt').write_text('mount-outside-marker', encoding='utf-8')
        from li import rc_documents
        real_mount_id = rc_documents._mount_id
        def simulated_mount(fd):
            return 'different-mount' if os.readlink('/proc/self/fd/' + str(fd)) == str(mounted) else real_mount_id(fd)
        with patch.object(rc_documents, '_mount_id', side_effect=simulated_mount):
            result = self.ask('/find XY-INV-7777')
        self.assertIn('incomplete', result)
        self.assertNotIn('mount-outside-marker', result)

    def test_actions_never_write_or_open(self):
        self.grant()
        before = sorted(p.name for p in self.folder.iterdir())
        checks = [
            ('Create a new folder named child in my document folder.', 'cannot create'),
            ('Open the invoice ZX-INV-1394 in my audit folder.', 'cannot open'),
            ('Make a copy of the invoice ZX-INV-1394 as other.txt in my audit folder.', 'cannot copy'),
            ('Open missing.pdf', 'cannot open'),
            ('Send the file ZX-INV-1394', 'cannot send'),
            ('Delete the file ZX-INV-1394', 'cannot edit'),
            ('Create a new file sample.txt', 'cannot create'),
        ]
        for query, expected in checks:
            self.assertIn(expected, self.ask(query))
        self.assertEqual(before, sorted(p.name for p in self.folder.iterdir()))
        self.assertIsNone(self.ask('/plan open text editor'))

    def test_overlap_and_sensitive_root_denied(self):
        self.grant()
        nested = self.folder / 'nested'
        nested.mkdir()
        self.assertIn('Overlapping', self.command('allow-search', nested))
        secret = self.base / '.ssh'
        secret.mkdir()
        self.assertIn('unavailable', self.command('allow-search', secret))

    def test_ambiguous_dates_are_not_empty_task_proof(self):
        (self.folder / 'task-list.txt').write_text('Task list\n02/01 — invoice\n', encoding='utf-8')
        self.grant()
        result = self.ask('What tasks are due next week according to my task list?', today=date(2026, 12, 30))
        self.assertIn('ambiguous', result)
        self.assertNotIn('no tasks are due', result.lower())


if __name__ == '__main__':
    unittest.main()
