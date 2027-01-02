"""Second independent review: path, language, and routing regressions."""
from pathlib import Path
import os
import tempfile
import unittest

from li.rc_documents import handle_document_request


@unittest.skipUnless(os.name == 'posix', 'Linux document boundary')
class DocumentReviewTwoTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='rcdocreview2-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.folder = self.base / 'allowed'
        self.folder.mkdir()
        self.state = self.base / 'state'

    def ask(self, text, **kwargs):
        return handle_document_request(text, state_dir=self.state, **kwargs)

    def grant(self):
        for op in ('allow-search', 'allow-read'):
            self.ask('/documents ' + op + ' "' + str(self.folder) + '"', allow_changes=True)

    def test_explicit_filename_punctuation_and_directory_prefix(self):
        (self.folder / 'invoice-acme.txt').write_text('Invoice Acme\nTotal TTC: 70 EUR\n', encoding='utf-8')
        (self.folder / 'invoice-globex.txt').write_text('Invoice Globex\nTotal TTC: 90 EUR\n', encoding='utf-8')
        (self.folder / '2025').mkdir()
        (self.folder / '2025' / 'budget.txt').write_text('Budget 2025: 777\n', encoding='utf-8')
        self.grant()
        exact = self.ask('Summarize invoice-globex.txt.')
        self.assertIn('90 EUR', exact)
        self.assertNotIn('70 EUR', exact)
        self.assertIn('No match', self.ask('Read /other/invoice-acme.txt'))
        self.assertIn('No match', self.ask('Read 2026/budget.txt'))
        self.assertIn('777', self.ask('Read 2025/budget.txt'))
        self.assertIn('70 EUR', self.ask('Read ' + str(self.folder / 'invoice-acme.txt')))

    def test_french_search_wording_english_resume_and_literal_open_source(self):
        (self.folder / 'budget.txt').write_text('Budget: 450 EUR\nOpen source migration\n', encoding='utf-8')
        (self.folder / 'resume.txt').write_text('Example curriculum vitae\n', encoding='utf-8')
        (self.folder / 'facture-ZX-INV-1394.txt').write_text('Facture ZX-INV-1394\nTotal TTC: 65 EUR\n', encoding='utf-8')
        (self.folder / 'devis-ZX-QUO-2468.txt').write_text('Devis ZX-QUO-2468\nClient: Fiction SARL\nObjet: migration\nTotal TTC: 300 EUR\n', encoding='utf-8')
        self.grant()
        self.assertIn('450 EUR', self.ask('Trouve les fichiers dans mon dossier de budget'))
        self.assertIn('65 EUR', self.ask('Trouve ma facture ZX-INV-1394'))
        self.assertIn('65 EUR', self.ask('What is the price of invoice ZX-INV-1394?'))
        self.assertIn('Open source migration', self.ask('/find open source'))
        result = self.ask('Rédige un courriel professionnel de relance basé sur le devis dans mon dossier')
        self.assertIn('Brouillon uniquement', result)
        self.assertIn('ZX-QUO-2468', result.split('Passages cités :')[0])
        refusal = self.ask('Supprime le fichier budget.txt')
        self.assertIn('Je ne peux pas', refusal)
        self.assertNotIn('I cannot', refusal)
        resume = self.ask('Find my resume in my folder')
        self.assertIn('Source:', resume)
        self.assertIn('Example curriculum vitae', resume)
        self.assertNotIn('Passages cités', resume)

    def test_task_bullet_is_not_an_invoice_and_tax_labels(self):
        invoice = self.folder / 'invoice-acme.txt'
        invoice.write_text('Invoice Acme\nTotal (excl. VAT): 100 EUR\nVAT: 30 EUR\n'
                           'Total (incl. VAT): 140 EUR\n', encoding='utf-8')
        (self.folder / 'tasks.txt').write_text('Task list\n- Invoice Acme: verify payment\n', encoding='utf-8')
        quote = self.folder / 'quotation-ZX-QUO-2468.txt'
        quote.write_text('Quotation ZX-QUO-2468\nClient: Fiction SARL\nSubject: migration\n'
                         'Total (incl. VAT): 420 EUR\n', encoding='utf-8')
        self.grant()
        result = self.ask('What is the total of my Acme invoice?')
        self.assertIn('Printed total', result)
        self.assertIn('140 EUR', result)
        self.assertIn('Discrepancy', result)
        self.assertNotIn('Several documents', result)
        invoice.write_text('Invoice Acme\nTotal hors taxes: 100 EUR\nTVA: 30 EUR\nTotal TTC: 140 EUR\n', encoding='utf-8')
        self.assertIn('Discrepancy', self.ask('What is the total of my Acme invoice?'))
        draft = self.ask('Write a professional follow-up email based on the quotation in my folder.')
        self.assertIn('420 EUR', draft.split('Cited passages:')[0])
        self.assertNotIn('[total]', draft.split('Cited passages:')[0])

    def test_general_help_app_drafts_and_disk_probes_defer(self):
        cases = (
            'What is a PDF?', 'What is a file?', 'What is an invoice?',
            'Comment créer un dossier ?', 'Ouvre le gestionnaire de fichiers',
            'Écris un message professionnel pour envoyer la facture le 12 février 2028.',
            'Draft a friendly email to send the invoice on Friday.',
            'Peux-tu rédiger un rappel pour envoyer ma facture demain ?',
            'Show free disk space on /mnt/data', 'Show free disk space on /home/.',
            'How much free space is available on /home?',
        )
        for query in cases:
            with self.subTest(query=query):
                self.assertIsNone(self.ask(query))
        self.assertIsNotNone(self.ask('Read files on /mnt/data'))
        self.assertIsNotNone(self.ask('Write a follow-up email based on the quotation in my folder.'))
        self.assertIsNotNone(self.ask('Write a follow-up email for invoice ZX-INV-1394.'))

    def test_supplied_text_does_not_become_a_document_request(self):
        queries = (
            'Summarize in one sentence: The team moved its files to open-source software to save money.',
            "Résume en une phrase : l'équipe a migré ses fichiers vers un logiciel libre pour économiser de l'argent.",
            'Translate the following sentence: Find files containing budget.',
            'Rewrite this paragraph: Open the file and find notes about the project.',
            'Explain this text: The invoice is sent when the file is ready.',
            'Translate this sentence "Find my files and read the invoice"',
        )
        for query in queries:
            with self.subTest(query=query):
                self.assertIsNone(self.ask(query))
        self.assertIsNotNone(self.ask('Summarize my invoice ZX-INV-1394: what is the total?'))
        self.assertIsNotNone(self.ask('Find files containing budget in my folder'))


if __name__ == '__main__':
    unittest.main()
