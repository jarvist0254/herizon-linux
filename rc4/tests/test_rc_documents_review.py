"""Independent-review regressions, using only disposable synthetic files."""
from datetime import date, datetime
from pathlib import Path
import os
import tempfile
import unittest
from unittest.mock import patch

from li import rc_documents


@unittest.skipUnless(os.name == 'posix', 'the document boundary uses Linux dirfd APIs')
class DocumentReviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='rcdocreview-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.state = self.base / 'state'
        self.folder = self.base / 'scope'
        self.folder.mkdir()

    def ask(self, text, **kwargs):
        return rc_documents.handle_document_request(text, state_dir=self.state, **kwargs)

    def cmd(self, verb, path):
        return self.ask('/documents ' + verb + ' "' + str(path) + '"', allow_changes=True)

    def grant(self):
        self.cmd('allow-search', self.folder)
        self.cmd('allow-read', self.folder)

    def test_double_slash_canonicalization_denied_roots_overlap_and_revoke(self):
        for candidate in ('//run/user/' + str(os.getuid()), '//var/tmp/rc-doc-synthetic'):
            self.assertIn('unavailable', self.cmd('allow-search', candidate))
        self.assertIn('No folders', self.ask('/documents'))
        self.assertIn('permitted', self.cmd('allow-search', self.folder))
        alias = '/' + str(self.folder)
        self.assertIn('already permits', self.cmd('allow-search', alias))
        nested = self.folder / 'nested'
        nested.mkdir()
        self.assertIn('Overlapping', self.cmd('allow-search', '/' + str(nested)))
        other = self.base / 'alias'
        other.mkdir()
        def same_identity(_):
            fd = os.open(self.folder, os.O_RDONLY | os.O_DIRECTORY)
            return fd, os.fstat(fd)
        with patch.object(rc_documents, '_open_root', side_effect=same_identity):
            self.assertIn('identity is already permitted', self.cmd('allow-search', other))
        self.assertIn('Revoked', self.cmd('revoke', self.folder))
        self.assertIn('No folders', self.ask('/documents'))

    def test_quote_reference_in_actual_draft_with_hyphens_and_filename_fallback(self):
        quote_dir = self.folder / '2026-q4'
        quote_dir.mkdir()
        quote = quote_dir / 'devis-ZX-QUO-2468.txt'
        quote.write_text('Devis ZX-QUO-2468\nClient : Fiction Client SAS\nObjet : migration documentaire\n'
                         'Total TTC : 5 100,00 EUR\nValid for 30-day period.\n', encoding='utf-8')
        self.grant()
        result = self.ask('Write a professional follow-up email based on the quotation in my folder.')
        draft = result.split('Cited passages:')[0]
        self.assertIn('Subject: Follow-up on quotation ZX-QUO-2468', draft)
        self.assertIn('I am following up on quotation ZX-QUO-2468', draft)
        self.assertNotIn('[quote reference]', draft)
        quote.write_text('Quotation\nClient: Other Synthetic\nSubject: migration\nTotal TTC: 6 500 EUR\n', encoding='utf-8')
        draft = self.ask('Write a professional follow-up email based on the quotation in my folder.').split('Cited passages:')[0]
        self.assertIn('Subject: Follow-up on quotation ZX-QUO-2468', draft)

    def test_distinguishing_names_exact_filenames_and_no_fabricated_match(self):
        (self.folder / 'invoice-acme.txt').write_text('Invoice\nClient: Acme\nTotal TTC: 44 EUR\n', encoding='utf-8')
        (self.folder / 'invoice-globex.txt').write_text('Invoice\nClient: Globex\nTotal TTC: 91 EUR\n', encoding='utf-8')
        self.grant()
        acme = self.ask('What is the total of my Acme invoice?')
        self.assertIn('44 EUR', acme)
        self.assertNotIn('91 EUR', acme)
        globex = self.ask('/find invoice-globex.txt')
        self.assertIn('91 EUR', globex)
        self.assertNotIn('44 EUR', globex)
        (self.folder / 'invoice-acme.txt').unlink()
        self.assertIn('No match', self.ask('What is the total of my Acme invoice?'))
        self.assertNotIn('91 EUR', self.ask('What is the total of my Acme invoice?'))

    def test_word_boundaries_directory_names_and_content_ambiguity(self):
        nested = self.folder / 'invoices'
        nested.mkdir()
        (nested / 'manufacture.txt').write_text('Manufacture\nSynthetic value 555 EUR\n', encoding='utf-8')
        (self.folder / 'devises.txt').write_text('Liste de devises\nSynthetic value 777 EUR\n', encoding='utf-8')
        (self.folder / 'attachement.txt').write_text('Attachement\nSynthetic value 888 EUR\n', encoding='utf-8')
        self.grant()
        self.assertIn('No match', self.ask('Find my invoices'))
        self.assertIn('No match', self.ask('Find my quotes'))
        self.assertIn('No match', self.ask('Find my tasks'))
        (self.folder / 'meeting-notes.txt').write_text('Meeting notes\nDate: 2027-01-05\n', encoding='utf-8')
        (self.folder / 'compte-rendu-2027.txt').write_text('Compte rendu\nBudget: 900 EUR\n', encoding='utf-8')
        result = self.ask('Summarize my meeting notes')
        self.assertIn('Several documents match', result)
        self.assertIn('meeting-notes.txt', result)
        self.assertIn('compte-rendu-2027.txt', result)
        (self.folder / 'compte-rendu-2027.txt').unlink()
        (self.folder / 'agenda.txt').write_text('Discussion\nThese meeting notes discuss the migration.\n', encoding='utf-8')
        content_candidate = self.ask('Summarize my meeting notes')
        self.assertIn('Several documents match', content_candidate)
        self.assertIn('agenda.txt', content_candidate)

    def test_general_questions_reminders_and_action_adjectives(self):
        for text in ('Explain UTF-8', 'What is 64-bit Linux?',
                     'Write a polite reminder to send my invoice tomorrow.',
                     'Rédige un rappel pour envoyer ma facture demain.',
                     'Write a reminder to send invoice ZX-INV-1394 tomorrow.'):
            self.assertIsNone(self.ask(text), text)
        (self.folder / 'meeting.txt').write_text('Meeting notes\nOpen source migration by 2027-02-15\n', encoding='utf-8')
        (self.folder / 'facture-ZX-INV-1394.txt').write_text('Invoice ZX-INV-1394\nTotal TTC: 45 EUR\n', encoding='utf-8')
        self.grant()
        meeting = self.ask('Summarize the open source meeting notes in my folder')
        self.assertIn('Open source migration', meeting)
        self.assertNotIn('cannot open', meeting)
        found = self.ask('/find open invoice ZX-INV-1394')
        self.assertIn('Total TTC: 45 EUR', found)
        self.assertNotIn('cannot open', found)
        answer = self.ask('Give me a 3-sentence summary of invoice ZX-INV-1394')
        self.assertIn('Total TTC: 45 EUR', answer)
        self.assertNotIn('one document identifier', answer)

    def test_french_task_and_permission_warnings_remain_french(self):
        (self.folder / 'taches.txt').write_text('Liste des tâches\n2027-01-04 : planifier\n05-01-2027 : relancer\n', encoding='utf-8')
        self.grant()
        answer = self.ask('Quelles tâches sont dues la semaine prochaine dans mon dossier ?', today=date(2026, 12, 30))
        self.assertIn('du lundi au dimanche', answer)
        self.assertIn('ambigu', answer)
        self.assertNotIn('Monday', answer)
        self.assertNotIn('local date', answer)
        missing = self.folder / 'inaccessible'
        missing.mkdir()
        missing.chmod(0)
        try:
            result = self.ask('/find facture-inexistante-1234')
            self.assertIn('incomplète', result)
            self.assertNotIn('Search was incomplete', result)
        finally:
            missing.chmod(0o700)

    def test_invoice_metadata_and_inclusive_total_discrepancy(self):
        invoice = self.folder / 'facture-ZX-INV-1394.txt'
        invoice.write_text('Invoice ZX-INV-1394\nTVA intracommunautaire: FR123456\nVAT ID: 123456\n'
                           'Payment terms: Net 30\nTotal HT: 3 600,00 EUR\nTVA: 800,00 EUR\n'
                           'Total (incl. VAT): 4 320,00 EUR\n', encoding='utf-8')
        self.grant()
        result = self.ask('What is the total amount of invoice ZX-INV-1394?')
        self.assertIn('Printed total: Total (incl. VAT): 4 320,00 EUR', result)
        self.assertIn('Discrepancy', result)
        self.assertIn(':5]', result)
        self.assertIn(':6]', result)
        self.assertIn(':7]', result)

    def test_mixed_ambiguous_dates_and_datetime_input(self):
        (self.folder / 'task-list.txt').write_text('Task list\n2027-01-04 prepared; follow-up 05-01-2027\n', encoding='utf-8')
        self.grant()
        result = self.ask('What tasks are due next week according to my task list?', today=datetime(2026, 12, 30, 12, 0))
        self.assertIn('2027-01-04', result)
        self.assertIn('ambiguous', result)
        self.assertNotIn('unavailable', result)


if __name__ == '__main__':
    unittest.main()
