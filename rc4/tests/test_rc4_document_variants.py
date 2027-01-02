"""Document request variants, using synthetic content and no model or service."""
from datetime import date
from contextlib import nullcontext
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

try:
    import fcntl  # noqa: F401
except ImportError:
    # Windows runs the in-memory selection and visible-answer tests only.
    with patch.dict(sys.modules, {'fcntl': types.ModuleType('fcntl')}):
        from li import rc_documents as d
        from li import rc_doc_actions as actions
else:
    from li import rc_documents as d
    from li import rc_doc_actions as actions


TODAY = date(2027, 1, 2)


def document(relative, text):
    return d._Document('/synthetic/permitted', relative, tuple(text.splitlines()),
                       hashlib.sha256(text.encode('utf-8')).hexdigest())


def fixture(identifier='NB-INV-3147', amount='2 340,00', owner='Avery Example'):
    return [
        document('audit/facture-' + identifier + '.txt',
                 'Facture ' + identifier + '\nClient : Fiction Acorn\n'
                 'Total HT : 1 950,00 EUR\nTVA : 390,00 EUR\nTotal TTC : ' + amount + ' EUR\n'),
        document('audit/facture-NB-INV-8888.txt',
                 'Facture NB-INV-8888\nClient : Fiction Birch\nTotal TTC : 88,00 EUR\n'),
        document('audit/compte-rendu.txt',
                 'Compte rendu\nMigration open source avant 2027-02-16\n'
                 'Budget : 7 890 EUR\nResponsable : ' + owner + '\n'),
        document('audit/taches.txt',
                 'Priorités de travail\n2027-01-04 : vérifier la facture\n'
                 '2027-01-06 : envoyer le devis\n2027-01-08 : revoir le budget\n'
                 '2027-01-12 : tâche ultérieure\n'),
    ]


class DocumentVariantTests(unittest.TestCase):
    def answer(self, query, docs, *, explicit_find=False, search_only=False,
               folders=(), incomplete=False, root_count=1):
        scan=d._Scan(docs, search_only=search_only, incomplete=incomplete, folders=set(folders))
        roots=[{'path':'/synthetic/permitted'} for _ in range(root_count)]
        with patch.object(d, '_scan_roots', return_value=scan):
            return d._answer(query, roots, TODAY, explicit_find=explicit_find)

    def test_changed_invoice_identifiers_and_english_request_forms(self):
        for identifier, amount in (('NB-INV-3147', '2 340,00'), ('YZ-BILL-6284', '8 765,00')):
            docs = fixture(identifier, amount)
            cases = (
                'Please locate invoice ' + identifier + ' among my documents.',
                'Could you find invoice ' + identifier + ' amongst my files?',
                'What is the full amount including tax on invoice ' + identifier + '?',
                'Tell me the gross total including VAT for invoice ' + identifier + '.',
            )
            for query in cases:
                with self.subTest(query=query):
                    self.assertTrue(d._is_document_request(query))
                    answer = self.answer(query, docs)
                    self.assertIn('facture-' + identifier + '.txt', answer)
                    self.assertIn(amount + ' EUR', answer)
                    self.assertIn('.txt:5]', answer)
                    self.assertNotIn('88,00 EUR', answer)

    def test_meeting_and_task_question_variants_have_real_citations(self):
        docs = fixture()
        for query in ('Give me a summary of the meeting notes saved in my audit folder.',
                      'Please give a short summary of the meeting notes stored in my audit folder.',
                      'Give me a summary of the meeting notes stored in my folder named audit.'):
            with self.subTest(query=query):
                self.assertTrue(d._is_document_request(query))
                answer = self.answer(query, docs)
                for text in ('2027-02-16', '7 890 EUR', 'Avery Example', '.txt:2]', '.txt:3]', '.txt:4]'):
                    self.assertIn(text, answer)
        for query in ('According to my task list, which tasks have deadlines next week?',
                      'Which tasks are scheduled for next week according to my task list?'):
            with self.subTest(query=query):
                self.assertTrue(d._is_document_request(query))
                answer = self.answer(query, docs)
                for text in ('2027-01-04', '2027-01-06', '2027-01-08', '2027-01-10', '.txt:2]', '.txt:3]', '.txt:4]'):
                    self.assertIn(text, answer)
                self.assertNotIn('2027-01-12', answer)

    def test_french_variants_and_folder_after_noun(self):
        docs = fixture()
        for query in ('Trouve la facture NB-INV-3147 parmi mes documents.',
                      'Quel est le montant toutes taxes comprises de la facture NB-INV-3147 ?'):
            with self.subTest(query=query):
                self.assertTrue(d._is_document_request(query))
                answer = self.answer(query, docs)
                self.assertIn('2 340,00 EUR', answer)
                self.assertIn('.txt:5]', answer)
                self.assertNotIn('88,00 EUR', answer)
        meeting = 'Résume les notes de réunion enregistrées dans mon dossier audit.'
        self.assertTrue(d._is_document_request(meeting))
        answer = self.answer(meeting, docs)
        self.assertIn('Avery Example', answer)
        self.assertIn('2027-02-16', answer)
        self.assertIn('.txt:4]', answer)
        tasks = 'Quelles tâches ont une échéance la semaine prochaine selon ma liste de tâches ?'
        self.assertTrue(d._is_document_request(tasks))
        answer = self.answer(tasks, docs)
        self.assertIn('2027-01-04', answer)
        self.assertIn('2027-01-08', answer)
        self.assertIn('.txt:2]', answer)
        self.assertNotIn('2027-01-12', answer)

    def test_missing_id_topic_wrong_folder_and_ambiguity_do_not_guess(self):
        docs = fixture()
        for query in ('Please locate invoice NB-INV-3148 among my documents.',
                      'What is the full amount including tax on invoice NB-INV-3147 for Fiction Maple?',
                      'Give me a summary of the meeting notes saved in my archive folder.',
                      'Give me a summary of the meeting notes stored in my folder named archive.',
                      'Résume les notes de réunion enregistrées dans mon dossier archive.',
                      'Summarize the meeting notes in my archive folder and dans mon dossier audit.',
                      'Summarize the meeting notes dans mon dossier audit et dans mon dossier archive.'):
            with self.subTest(query=query):
                answer = self.answer(query, docs)
                self.assertTrue('No match' in answer or 'Aucun résultat' in answer, answer)
                self.assertNotIn('2 340,00', answer)
                self.assertNotIn('Avery Example', answer)
        duplicate = document('other/facture-NB-INV-3147.txt',
                             'Facture NB-INV-3147\nTotal TTC : 999 EUR\n')
        answer = self.answer('Please locate invoice NB-INV-3147 among my documents.', docs + [duplicate])
        self.assertIn('Several documents match', answer)
        self.assertNotIn('2 340,00', answer)
        self.assertNotIn('999 EUR', answer)
        duplicate_meeting = document('audit/meeting-extra.txt', 'Meeting notes\nBudget: 123 EUR\n')
        answer = self.answer('Give me a summary of the meeting notes saved in my audit folder.', docs + [duplicate_meeting])
        self.assertIn('Several documents match', answer)
        self.assertNotIn('Avery Example', answer)
        other_only = [document('audit-archive/meeting.txt', 'Meeting notes\nBudget: 246 EUR\n')]
        answer = self.answer('Give me a summary of the meeting notes saved in my audit folder.', other_only)
        self.assertIn('No match', answer)
        self.assertNotIn('246 EUR', answer)

    def test_search_only_and_literal_find_preserve_keyword_filtering(self):
        no_read = d._Document('/synthetic/permitted', 'audit/facture-NB-INV-3147.txt', None, None)
        answer = self.answer('Please locate invoice NB-INV-3147 among my documents.', [no_read], search_only=True)
        self.assertIn('Filename found', answer)
        self.assertIn('Text reading is not permitted', answer)
        self.assertNotIn('2 340,00', answer)
        docs = [document('saved-notes.txt', 'Notes saved for later.\n'),
                document('other-notes.txt', 'Other notes.\n')]
        answer = self.answer('saved notes', docs, explicit_find=True)
        self.assertIn('saved-notes.txt', answer)
        self.assertNotIn('other-notes.txt', answer)
        self.assertEqual({'including', 'tax'},
                         d._request_terms('invoice including tax', explicit_find=True))
        self.assertIn('full', d._request_terms('Find invoice containing "full amount including tax"'))
        literal = [document('meeting-filed.txt','Meeting notes\nFiled in 2026\n'),
                   document('meeting-cancelled.txt','Meeting notes\nCancelled in 2026\n')]
        result = self.answer('meeting notes filed in 2026',literal,explicit_find=True)
        self.assertIn('meeting-filed.txt',result)
        self.assertNotIn('meeting-cancelled.txt',result)
        with patch.object(d, '_scan_roots', return_value=d._Scan(docs)):
            self.assertIn('No document folder is permitted', d._answer('saved notes', [], TODAY, explicit_find=True))

    def test_action_selection_retains_folder_boundary(self):
        owner = actions.DocumentActionSession('/synthetic/state', 'variant-test')
        query = 'Open invoice NB-INV-3147 in my audit folder.'
        with patch.object(d, '_scan_roots', return_value=d._Scan(fixture())):
            self.assertTrue(owner._natural_source(query, [{}]).endswith('facture-NB-INV-3147.txt'))
        docs = [document('audit-archive/facture-NB-INV-3147.txt',
                         'Facture NB-INV-3147\nTotal TTC: 300 EUR\n')]
        with patch.object(d, '_scan_roots', return_value=d._Scan(docs)):
            with self.assertRaises(actions._Refusal):
                owner._natural_source(query, [{}])
        conflicting = 'Open invoice NB-INV-3147 in my archive folder and dans mon dossier audit.'
        with patch.object(d, '_scan_roots', return_value=d._Scan(fixture())):
            with self.assertRaises(actions._Refusal):
                owner._natural_source(conflicting, [{}])

    def test_review_named_folder_boundaries_for_retrieval_and_actions(self):
        docs=fixture()
        owner=actions.DocumentActionSession('/synthetic/state','review-folder')
        for phrase in ('in our audit folder', 'in our folder named audit', 'in our "audit" folder',
                       'dans notre dossier audit', 'dans notre dossier "audit"', 'dans notre dossier nommé audit'):
            with self.subTest(phrase=phrase):
                self.assertEqual('audit',d._folder_constraint(phrase))
                self.assertIn('2 340,00',self.answer('What is the full amount including tax on invoice NB-INV-3147 '+phrase+'?',docs))
                with patch.object(d,'_scan_roots',return_value=d._Scan(docs)):
                    self.assertTrue(owner._natural_source('Open invoice NB-INV-3147 '+phrase+'.',[{}]).endswith('facture-NB-INV-3147.txt'))
        for phrase in ('in my folder named archive please', 'in my folder named "archive" please',
                       'in my "archive" folder please', 'in my "archive folder please',
                       'in my folder named archive inside my audit folder',
                       'in my audit folder named archive',
                       'in my folder named archive budget',
                       'in my folder named client for Fiction Acorn',
                       'dans mon dossier archive pour ce client', 'dans mon dossier "archive" pour ce client',
                       'dans mon dossier de archive',
                       'dans mon dossier nommé archive pour ce client'):
            with self.subTest(phrase=phrase):
                query='Open invoice NB-INV-3147 '+phrase+'.'
                with patch.object(d,'_scan_roots',return_value=d._Scan(docs)):
                    with self.assertRaises(actions._Refusal):owner._natural_source(query,[{}])
                self.assertNotIn('2 340,00',self.answer('What is the full amount including tax on invoice NB-INV-3147 '+phrase+'?',docs))
        parsed=actions._parse('Copy invoice NB-INV-3147 as copy.txt in my folder named archive please.')
        self.assertIsInstance(parsed,tuple)
        destination=parsed[2][1]
        self.assertEqual('archive',d._folder_constraint('in '+destination.strip().strip('"\'')))
        self.assertEqual('audit archive',d._folder_constraint('in my folder named "audit archive" please'))
        self.assertEqual('\0',d._folder_constraint('in my folder named "audit archive please'))
        self.assertEqual('\0',d._folder_constraint('in my audit folder and in my archive folder'))
        query=('What is the full amount including tax on invoice NB-INV-3147 '
               'in my audit folder named audit for Fiction Maple?')
        self.assertIn('No match',self.answer(query,docs))

    def test_review_french_focus_short_ids_and_storage_topics(self):
        docs=fixture()
        for query in ('Résume les notes de réunion : concentre-toi sur le budget',
                      'Résume les notes de réunion : focus on budget',
                      'Résumez les notes de réunion : axer sur le budget',
                      'Résume le compte rendu enregistré dans mon dossier audit.'):
            with self.subTest(query=query):
                answer=self.answer(query,docs)
                self.assertIn('7 890 EUR',answer)
                self.assertIn('.txt:3]',answer)
        short=document('audit/meeting-MT-12.txt','Meeting notes MT-12\nBudget: 567 EUR\n')
        for query in ('Résumé de MT-12','Donne-moi un résumé de MT-12'):
            with self.subTest(query=query):
                answer=self.answer(query,[short])
                self.assertIn('567 EUR',answer)
                self.assertIn('.txt:2]',answer)
        distractor=document('meeting.txt','Meeting notes\nCancelled in 2026\n')
        self.assertIn('No match',self.answer('Find meeting notes filed in 2026.',[distractor]))
        self.assertNotIn('Cancelled in 2026',self.answer('Find meeting notes filed in 2026.',[distractor]))

    def test_french_generic_topic_fallback_is_exact_and_folder_first(self):
        query='Trouve les fichiers dans mon dossier de budget'
        rootfile=document('budget.txt','Budget: 450 EUR\n')
        wrong=document('other/budget.txt','OTHER-SUBFOLDER: 880 EUR\n')
        answer=self.answer(query,[rootfile,wrong])
        self.assertIn('Correspondance limitée',answer)
        self.assertIn('450 EUR',answer)
        self.assertNotIn('OTHER-SUBFOLDER',answer)
        for docs,opts in (([wrong],{}), ([rootfile],{'root_count':2}),
                          ([rootfile],{'incomplete':True}),
                          ([rootfile,document('budget.md','Second budget')],{}),
                          ([rootfile],{'folders':{'budget'}})):
            with self.subTest(options=opts,docs=len(docs)):
                self.assertNotIn('450 EUR',self.answer(query,docs,**opts))
        inside=document('budget/report.txt','INSIDE-PREFERRED-FOLDER: 990 EUR\n')
        answer=self.answer(query,[rootfile,inside],folders={'budget'})
        self.assertIn('INSIDE-PREFERRED-FOLDER',answer)
        self.assertNotIn('450 EUR',answer)
        self.assertNotIn('Correspondance limitée',answer)
        action='Open invoice NB-INV-3147 dans mon dossier de budget.'
        owner=actions.DocumentActionSession('/synthetic/state','topic-test')
        with patch.object(d,'_scan_roots',return_value=d._Scan(fixture())):
            with self.assertRaises(actions._Refusal):owner._natural_source(action,[{}])

    def test_review_tax_inclusion_and_negation(self):
        query='What is the full amount including tax on invoice GH-INV-3476?'
        for line in ('Montant total toutes taxes comprises : 120 EUR',
                     'Grand total (inclusive of VAT): 120 EUR',
                     'Grand total (VAT included): 120 EUR'):
            with self.subTest(line=line):
                answer=self.answer(query,[document('invoice-GH-INV-3476.txt','Invoice GH-INV-3476\n'+line+'\n')])
                self.assertIn(line,answer)
                self.assertNotIn('does not clearly state',answer)
        for line in ('Grand total (not including tax): 120 EUR',
                     'Amount due (not including VAT): 120 EUR',
                     'Montant total (non TTC) : 120 EUR'):
            with self.subTest(line=line):
                answer=self.answer(query,[document('invoice-GH-INV-3476.txt','Invoice GH-INV-3476\n'+line+'\n')])
                self.assertIn(line,answer)
                self.assertIn('does not clearly state',answer)

    def test_doc18b_quoted_files_are_not_folder_names(self):
        docs=fixture()
        for query in ('What is the total in "facture-NB-INV-3147.txt"?',
                      'Quel est le montant dans "facture-NB-INV-3147.txt" ?'):
            with self.subTest(query=query):
                self.assertIn('2 340,00 EUR',self.answer(query,docs))
        self.assertIn('7 890 EUR',self.answer('Budget in "compte-rendu.txt"',docs,explicit_find=True))
        self.assertIsNone(d._folder_constraint('Find notes in "annual budget"'))
        notes=document('notes.txt','Notes\nAnnual budget: 777 EUR\n')
        self.assertIn('777 EUR',self.answer('Find my notes in "annual budget"',[notes]))
        self.assertEqual('\0',d._folder_constraint('in my "archive folder please'))
        self.assertEqual('\0',d._folder_constraint('in my “archive.bak” folder'))
        owner=actions.DocumentActionSession('/synthetic/state','quoted-path')
        with patch.object(d,'_scan_roots',return_value=d._Scan(docs)):
            selected=owner._natural_source('Open invoice in "/synthetic/permitted/audit/facture-NB-INV-3147.txt"',[{}])
            self.assertTrue(selected.endswith('facture-NB-INV-3147.txt'))
            for query in ('Open invoice NB-INV-3147 in "/synthetic/permitted/audit/facture-ZZ-INV-9999.txt"',
                          'Open invoice NB-INV-3147 and ZZ-INV-9999'):
                with self.subTest(query=query),self.assertRaises(actions._Refusal):
                    owner._natural_source(query,[{}])

    def test_doc18b_invalid_folders_and_unresolved_connectors_refuse(self):
        owner=actions.DocumentActionSession('/synthetic/state','folder-guard')
        phrases=('dans mon dossier archive/sub', 'dans mon dossier archive.bak',
                 'dans mon dossier audit/client', 'in my folder named audit and archive',
                 'in my folder named audit or archive', 'dans mon dossier audit et archive',
                 'in my folder named audit inside archive', 'in my folder named "audit" and archive')
        for phrase in phrases:
            with self.subTest(phrase=phrase):
                self.assertEqual('\0',d._folder_constraint(phrase))
                query='Open invoice NB-INV-3147 '+phrase+'.'
                with patch.object(d,'_scan_roots',return_value=d._Scan(fixture())):
                    with self.assertRaises(actions._Refusal):owner._natural_source(query,[{}])
                self.assertNotIn('2 340,00',self.answer('What is the total of invoice NB-INV-3147 '+phrase+'?',fixture()))
        self.assertEqual('\0',d._folder_constraint('in my folder named audit and in my archive folder'))
        self.assertEqual('audit',d._folder_constraint('in my folder named audit and in my audit folder'))

    def test_doc18b_generic_folder_storage_and_real_folder_across_roots(self):
        for query in ('Give me a summary of the meeting notes saved in my approved folder.',
                      'Résume les notes de réunion enregistrées dans mon dossier.'):
            with self.subTest(query=query):
                self.assertIn('7 890 EUR',self.answer(query,fixture()))
        self.assertIn('2 340,00 EUR',self.answer('Please locate invoice NB-INV-3147 stored in my folder.',fixture()))
        self.assertIn('No match',self.answer('Find meeting notes filed in 2026.',
                                             [document('meeting.txt','Meeting notes\nCancelled in 2026\n')]))
        preferred=document('budget/report.txt','Folder result: 990 EUR\n')
        rootfile=document('budget.txt','Root fallback: 450 EUR\n')
        answer=self.answer('Trouve les fichiers dans mon dossier de budget',[preferred,rootfile],folders={'budget'},root_count=2)
        self.assertIn('Folder result: 990 EUR',answer)
        self.assertNotIn('Root fallback',answer)
        self.assertNotIn('450 EUR',self.answer('Trouve les fichiers dans mon dossier de budget',[rootfile],root_count=2))
        for root in ('budget-annuel','budget_annuel'):
            with self.subTest(root=root):
                doc=d._Document('/synthetic/'+root,'report.txt',('Exact root: 777 EUR',),'f'*64)
                with patch.object(d,'_scan_roots',return_value=d._Scan([doc])):
                    answer=d._answer('Trouve les fichiers dans mon dossier de '+root,[{'path':'/synthetic/'+root}],TODAY)
                self.assertIn('Exact root: 777 EUR',answer)

    def test_doc18b_qualifiers_and_folder_determiners(self):
        for determinant in ('our','notre'):
            self.assertFalse({'q1','budget','audit'} & d._query_terms('find NB-INV-3147 in '+determinant+' Q1 budget audit folder'))
        query='What is the full amount including tax on invoice GH-INV-3476?'
        for line in ('Total TTC (sans remise) : 120 EUR', 'Total TTC (no discount): 120 EUR',
                     'Invoice No. 42 - Total TTC: 120 EUR'):
            with self.subTest(line=line):
                answer=self.answer(query,[document('invoice-GH-INV-3476.txt','Invoice GH-INV-3476\n'+line+'\n')])
                self.assertIn('120 EUR',answer)
                self.assertNotIn('does not clearly state',answer)
        doc=document('invoice-GH-INV-3476.txt','Invoice GH-INV-3476\nSubtotal: 100 EUR\nVAT: 20 EUR\nAmount due (not including VAT): 100 EUR\n')
        answer=self.answer(query,[doc])
        self.assertIn('does not clearly state',answer)
        self.assertNotIn('Discrepancy',answer)

    def test_doc18b_copy_destination_quoted_names_with_mocked_io(self):
        owner=actions.DocumentActionSession('/synthetic/state','quoted-copy')
        root=actions._absolute('/synthetic/audit')
        source='/synthetic/audit/invoice.txt'
        row={'path':root,'device':1,'inode':2,'grant_id':'a'*32,'read':True}
        info=types.SimpleNamespace(st_dev=1,st_ino=2)
        with patch.object(d,'_locked_state',return_value=nullcontext('fixture')), \
             patch.object(d,'_load',return_value=[row]), \
             patch.object(owner,'_natural_source',return_value=source), \
             patch.object(actions,'_root_for',return_value=row), \
             patch.object(actions,'_parent_fd',return_value=(42,info,'mount')), \
             patch.object(actions,'_source_snapshot',return_value=(b'synthetic\n','b'*64,('identity',))), \
             patch.object(actions,'_absent'), patch.object(actions.os,'close'):
            def propose(location):
                return owner.propose('Copy invoice QM-INV-5724 as copy.txt in '+location+'.',
                                     session_id='quoted-copy',interactive=True)
            for location in ('"archive" folder', 'my folder named "audit',
                             'my folder named audit or archive'):
                with self.subTest(location=location):
                    self.assertIsInstance(propose(location),str)
            self.assertIsInstance(propose('my folder named "audit"'),actions.ActionProposal)

    def test_doc18c_quoted_files_and_folder_modifiers(self):
        docs=[document('my folder/facture-NB-INV-3147.txt','Facture NB-INV-3147\nTotal TTC: 120 EUR\n'),
              document('client folder.txt','Invoice\nTotal TTC: 230 EUR\n'),
              document('notes.txt','Notes\nAnnual folder budget: 777 EUR\n')]
        for query,amount in (('What is the total in "/synthetic/permitted/my folder/facture-NB-INV-3147.txt"?','120 EUR'),
                             ('What is the total in "client folder.txt"?','230 EUR'),
                             ('Find my notes in "annual folder budget"','777 EUR')):
            with self.subTest(query=query):self.assertIn(amount,self.answer(query,docs))
        owner=actions.DocumentActionSession('/synthetic/state','doc18c-modifier')
        for phrase in ('in my "archive" approved folder', 'in my "archive" documents folder'):
            with self.subTest(phrase=phrase):
                self.assertEqual('\0',d._folder_constraint(phrase))
                with patch.object(d,'_scan_roots',return_value=d._Scan(fixture())):
                    with self.assertRaises(actions._Refusal):
                        owner._natural_source('Open invoice NB-INV-3147 '+phrase+'.',[{}])
        self.assertEqual('audit',d._folder_constraint('in "facture.txt" in my audit folder'))

    def test_doc18c_quoted_names_prose_and_conflicts(self):
        docs=fixture()
        for query in ('What is the total of invoice NB-INV-3147 in my folder named "audit" including tax?',
                      'Trouve dans mon dossier "audit" la facture NB-INV-3147.',
                      'Find in my folder named "audit" invoice NB-INV-3147.'):
            with self.subTest(query=query):self.assertIn('2 340,00 EUR',self.answer(query,docs))
        owner=actions.DocumentActionSession('/synthetic/state','doc18c')
        phrases=('in my archive/sub folder','in my archive.bak folder',
                 'in my audit folder or archive','in my "audit" folder and archive',
                 'in my audit folder inside archive','dans mon dossier ..',
                 'dans mon dossier audit\\sub','in my folder named audit\\sub',
                 'dans mon dossier audit..','dans mon dossier audit./sub')
        for phrase in phrases:
            with self.subTest(phrase=phrase):
                self.assertEqual('\0',d._folder_constraint(phrase))
                with patch.object(d,'_scan_roots',return_value=d._Scan(docs)):
                    with self.assertRaises(actions._Refusal):
                        owner._natural_source('Open invoice NB-INV-3147 '+phrase+'.',[{}])
        self.assertEqual('audit',d._folder_constraint('in my audit folder and in my audit folder'))

    def test_doc18c_french_generic_adjectives(self):
        for query,expected in (('Résume les notes de réunion enregistrées dans mon dossier autorisé.','7 890 EUR'),
                               ('Trouve la facture NB-INV-3147 stockée dans mon dossier sélectionné.','2 340,00 EUR')):
            with self.subTest(query=query):self.assertIn(expected,self.answer(query,fixture()))
        self.assertIsNotNone(d._GENERIC_FOLDER.fullmatch('in my dossier autorise'))
        self.assertIsNotNone(d._GENERIC_FOLDER.fullmatch('dans mon dossier selectionne'))

    def test_doc18c_tax_exclusions_are_not_shipping_exclusions(self):
        query='What is the full amount including tax on invoice GH-INV-3476?'
        for line in ('Total TTC (not including shipping): 120 EUR',
                     'Total (incl. VAT, not including delivery): 120 EUR'):
            with self.subTest(line=line):
                doc=document('invoice-GH-INV-3476.txt','Invoice GH-INV-3476\nSubtotal: 80 EUR\nVAT: 20 EUR\n'+line+'\n')
                answer=self.answer(query,[doc])
                self.assertNotIn('does not clearly state',answer)
                self.assertIn('Discrepancy',answer)
        for line in ('Total TTC (taxes non incluses) : 100 EUR','Total TTC (TVA exclue) : 100 EUR',
                     'Total gross (VAT excluded): 100 EUR','Total TTC (without sales tax): 100 EUR',
                     'Total TTC (exclusive of VAT): 100 EUR'):
            with self.subTest(line=line):
                doc=document('invoice-GH-INV-3476.txt','Invoice GH-INV-3476\nSubtotal: 100 EUR\nVAT: 20 EUR\n'+line+'\n')
                answer=self.answer(query,[doc])
                self.assertIn('does not clearly state',answer)
                self.assertNotIn('Discrepancy',answer)

    def test_doc18d_unquoted_file_and_folder_clauses(self):
        docs=fixture()
        for query in ('Quel est le montant dans facture-NB-INV-3147.txt dans mon dossier audit ?',
                      'What is the total in facture-NB-INV-3147.txt in my folder named audit?',
                      'Find invoice NB-INV-3147 in my files. In audit folder.'):
            with self.subTest(query=query):
                self.assertEqual('audit',d._folder_constraint(query))
                self.assertIn('2 340,00 EUR',self.answer(query,docs))
        self.assertIsNone(d._folder_constraint('in facture-NB-INV-3147.txt in my folder'))
        self.assertEqual('\0',d._folder_constraint('in my files. in archive/sub folder'))

    def test_doc18d_dot_backslash_paths_remain_refused(self):
        owner=actions.DocumentActionSession('/synthetic/state','doc18d-path')
        for phrase in ('dans mon dossier audit.\\sub','in my folder named audit.\\sub',
                       'dans mon dossier .\\sub'):
            with self.subTest(phrase=phrase):
                self.assertEqual('\0',d._folder_constraint(phrase))
                with patch.object(d,'_scan_roots',return_value=d._Scan(fixture())):
                    with self.assertRaises(actions._Refusal):
                        owner._natural_source('Open invoice NB-INV-3147 '+phrase+'.',[{}])

    def test_doc18d_output_language_and_length_do_not_hide_folder(self):
        for modifier in ('in French','in 3 sentences','in 3-sentence'):
            query='Summarize the meeting notes saved in my audit folder '+modifier+'.'
            with self.subTest(query=query):
                self.assertEqual('audit',d._folder_constraint(query))
                self.assertIn('7 890 EUR',self.answer(query,fixture()))
        for phrase in ('in my audit folder in french folder','in my audit folder in archive'):
            with self.subTest(phrase=phrase):self.assertEqual('\0',d._folder_constraint(phrase))

    def test_doc18d_tax_negation_determiners_and_coordinators(self):
        query='What is the full amount including tax on invoice GH-INV-3476?'
        for line in ('Total TTC (not including the tax): 100 EUR',
                     'Total TTC (VAT is not included): 100 EUR',
                     'Total TTC (not including shipping or VAT): 100 EUR'):
            with self.subTest(line=line):
                doc=document('invoice-GH-INV-3476.txt','Invoice GH-INV-3476\nSubtotal: 100 EUR\nVAT: 20 EUR\n'+line+'\n')
                answer=self.answer(query,[doc])
                self.assertIn('does not clearly state',answer)
                self.assertNotIn('Discrepancy',answer)

    def test_doc18e_folder_path_tokens_fail_closed(self):
        owner=actions.DocumentActionSession('/synthetic/state','doc18e-path')
        for phrase in ('in my in/sub folder','in my in-progress/sub folder',
                       'in my in.bak folder','in C:\\audit folder','in C:/audit folder','in C: folder','in C:audit folder'):
            with self.subTest(phrase=phrase):
                self.assertEqual('\0',d._folder_constraint(phrase))
                with patch.object(d,'_scan_roots',return_value=d._Scan(fixture())):
                    with self.assertRaises(actions._Refusal):
                        owner._natural_source('Open invoice NB-INV-3147 '+phrase+'.',[{}])

    def test_doc18e_format_modifiers_are_complete_and_unambiguous(self):
        for modifier in ('en français','en anglais','in English','en 3 phrases','in French in 3 sentences'):
            query='Résume les notes de réunion dans mon dossier audit '+modifier+'.'
            with self.subTest(query=query):
                self.assertEqual('audit',d._folder_constraint(query))
                self.assertIn('7 890 EUR',self.answer(query,fixture()))
        for suffix in ('in french/sub','in french-archive','in french archive',
                       'in french and archive','en français/sub','in french in archive'):
            phrase='in my audit folder '+suffix
            with self.subTest(phrase=phrase):
                self.assertEqual('\0',d._folder_constraint(phrase))
                with patch.object(d,'_scan_roots',return_value=d._Scan(fixture())):
                    with self.assertRaises(actions._Refusal):
                        actions.DocumentActionSession('/synthetic/state','doc18e-format')._natural_source(
                            'Open invoice NB-INV-3147 '+phrase+'.',[{}])

    def test_doc18e_tax_coordinated_exclusions_and_shipping(self):
        query='What is the full amount including tax on invoice GH-INV-3476?'
        for line in ('Total TTC (without shipping or VAT): 100 EUR',
                     'Total TTC (excluding shipping or VAT): 100 EUR',
                     'Total TTC (sans livraison ni TVA): 100 EUR',
                     'Total TTC (exclusive of the tax): 100 EUR',
                     'Total TTC (VAT is excluded): 100 EUR'):
            with self.subTest(line=line):
                doc=document('invoice-GH-INV-3476.txt','Invoice GH-INV-3476\nSubtotal: 100 EUR\nVAT: 20 EUR\n'+line+'\n')
                answer=self.answer(query,[doc])
                self.assertIn('does not clearly state',answer)
                self.assertNotIn('Discrepancy',answer)
        for line in ('Total TTC (not including shipping): 120 EUR',
                     'Total TTC (without shipping and VAT included): 120 EUR',
                     'Total TTC (without shipping and VAT is included): 120 EUR'):
            with self.subTest(line=line):
                doc=document('invoice-GH-INV-3476.txt','Invoice GH-INV-3476\nSubtotal: 80 EUR\nVAT: 20 EUR\n'+line+'\n')
                answer=self.answer(query,[doc])
                self.assertNotIn('does not clearly state',answer)
                self.assertIn('Discrepancy',answer)

    def test_changed_content_is_visible_without_stale_answer(self):
        query = 'What is the full amount including tax on invoice NB-INV-3147?'
        before = self.answer(query, fixture(amount='2 340,00'))
        after = self.answer(query, fixture(amount='9 876,00', owner='Riley Sample'))
        self.assertIn('2 340,00 EUR', before)
        self.assertIn('9 876,00 EUR', after)
        self.assertNotIn('2 340,00 EUR', after)
        meeting = self.answer('Give me a summary of the meeting notes saved in my audit folder.',
                              fixture(owner='Riley Sample'))
        self.assertIn('Riley Sample', meeting)
        self.assertNotIn('Avery Example', meeting)

    def test_tax_inclusion_is_not_invented_from_an_unqualified_total(self):
        query = 'What is the full amount including tax on invoice GH-INV-3476?'
        for total in ('Total: 120 EUR', 'Total including discount: 120 EUR'):
            doc = document('audit/invoice-GH-INV-3476.txt', 'Invoice GH-INV-3476\n' + total + '\n')
            answer = self.answer(query, [doc])
            self.assertIn(total, answer)
            self.assertIn('does not clearly state', answer)
            self.assertIn('.txt:2]', answer)
            french = self.answer('Quel est le montant toutes taxes comprises de la facture GH-INV-3476 ?', [doc])
            self.assertIn(total, french)
            self.assertIn('ne précise pas clairement', french)
        doc = document('audit/invoice-GH-INV-3476.txt', 'Invoice GH-INV-3476\nTotal (incl. VAT): 120 EUR\n')
        answer = self.answer(query, [doc])
        self.assertIn('120 EUR', answer)
        self.assertNotIn('does not clearly state', answer)


@unittest.skipUnless(os.name == 'posix', 'production permissions use Linux dirfd and mount APIs')
class DocumentVariantFilesystemTests(unittest.TestCase):
    def test_quoted_folder_copy_refusal_and_real_approved_copy(self):
        with tempfile.TemporaryDirectory(prefix='variant-quoted-copy-') as temporary:
            base=Path(temporary);audit,state=base/'audit',base/'state'
            audit.mkdir()
            source=audit/'invoice-QM-INV-5724.txt';data=b'Invoice QM-INV-5724\nTotal TTC: 110 EUR\n'
            source.write_bytes(data)
            for op in ('allow-search','allow-read'):
                answer=d.handle_document_request('/documents '+op+' "'+str(audit)+'"',state_dir=state,allow_changes=True)
                self.assertIn('permitted',answer)
            owner=actions.DocumentActionSession(state,'foreground')
            def propose(location):
                return owner.propose('Copy invoice QM-INV-5724 as copy.txt in '+location+'.',
                                     session_id='foreground',interactive=True)
            for location in ('"archive" folder', 'my folder named "audit',
                             'my folder named audit or archive'):
                with self.subTest(location=location):
                    self.assertIsInstance(propose(location),str)
                    self.assertFalse((audit/'copy.txt').exists())
            proposal=propose('my folder named "audit"')
            self.assertIsInstance(proposal,actions.ActionProposal)
            self.assertFalse((audit/'copy.txt').exists())
            events=[]
            result=owner.approve(proposal.code,session_id='foreground',interactive=True,
                                 reserve=lambda _:'synthetic-reservation',
                                 finish=lambda token,status:events.append((token,status)))
            self.assertEqual('complete',result.state,result.message)
            self.assertEqual(data,(audit/'copy.txt').read_bytes())
            self.assertEqual([('synthetic-reservation','complete')],events)

    def test_topic_fallback_uses_real_scope_and_prefers_even_empty_folder(self):
        with tempfile.TemporaryDirectory(prefix='variant-topic-') as temporary:
            base=Path(temporary)
            allowed,state=base/'allowed',base/'state'
            allowed.mkdir()
            (allowed/'budget.txt').write_text('Budget: 450 EUR\n',encoding='utf-8')
            other=allowed/'other'
            other.mkdir()
            (other/'budget.txt').write_text('WRONG-SUBFOLDER 880 EUR\n',encoding='utf-8')
            for op in ('allow-search','allow-read'):
                answer=d.handle_document_request('/documents '+op+' "'+str(allowed)+'"',state_dir=state,allow_changes=True)
                self.assertIn('permitted',answer)
            ask=lambda: d.handle_document_request('Trouve les fichiers dans mon dossier de budget',state_dir=state,today=TODAY)
            answer=ask()
            self.assertIn('Correspondance limitée',answer)
            self.assertIn('450 EUR',answer)
            self.assertNotIn('WRONG-SUBFOLDER',answer)
            preferred=allowed/'budget'
            preferred.mkdir()
            answer=ask()
            self.assertNotIn('450 EUR',answer)
            self.assertIn('Aucun résultat',answer)
            (preferred/'report.txt').write_text('PREFERRED-FOLDER 990 EUR\n',encoding='utf-8')
            answer=ask()
            self.assertIn('PREFERRED-FOLDER',answer)
            self.assertNotIn('450 EUR',answer)

    def test_action_folder_names_gate_real_proposals(self):
        with tempfile.TemporaryDirectory(prefix='variant-action-') as temporary:
            base=Path(temporary)
            audit,state=base/'audit',base/'state'
            audit.mkdir()
            invoice=audit/'invoice-QM-INV-5724.txt'
            invoice.write_text('Invoice QM-INV-5724\nTotal TTC: 110 EUR\n',encoding='utf-8')
            for op in ('allow-search','allow-read'):
                answer=d.handle_document_request('/documents '+op+' "'+str(audit)+'"',state_dir=state,allow_changes=True)
                self.assertIn('permitted',answer)
            manager=actions.DocumentActionSession(state,'foreground')
            ask=lambda text:manager.propose(text,session_id='foreground',interactive=True)
            self.assertIsInstance(ask('Open invoice QM-INV-5724 in our folder named audit.'),actions.ActionProposal)
            for query in ('Open invoice QM-INV-5724 in my folder named archive please.',
                          'Copy invoice QM-INV-5724 as copy.txt in my folder named archive please.',
                          'Open invoice QM-INV-5724 in my folder named archive inside my audit folder.'):
                with self.subTest(query=query):
                    self.assertIsInstance(ask(query),str)
                    self.assertFalse((audit/'copy.txt').exists())

    def test_real_grants_read_revoke_and_disallowed_distractor(self):
        with tempfile.TemporaryDirectory(prefix='variant-docs-') as temporary:
            base = Path(temporary)
            allowed, excluded, state = base / 'allowed', base / 'excluded', base / 'state'
            allowed.mkdir()
            excluded.mkdir()
            invoice = allowed / 'facture-QM-INV-5724.txt'
            invoice.write_text('Facture QM-INV-5724\nTotal TTC : 110 EUR\n', encoding='utf-8')
            (excluded / invoice.name).write_text('Facture QM-INV-5724\nTotal TTC : 99999 EUR\n', encoding='utf-8')
            ask = lambda text, **kw: d.handle_document_request(text, state_dir=state, today=TODAY, **kw)
            command = lambda op: ask('/documents ' + op + ' "' + str(allowed) + '"', allow_changes=True)
            query = 'What is the full amount including tax on invoice QM-INV-5724?'
            self.assertIn('No document folder', ask(query))
            self.assertIn('permitted', command('allow-search'))
            self.assertNotIn('110 EUR', ask(query))
            self.assertIn('permitted', command('allow-read'))
            self.assertIn('110 EUR', ask(query))
            self.assertNotIn('99999 EUR', ask(query))
            invoice.write_text('Facture QM-INV-5724\nTotal TTC : 220 EUR\n', encoding='utf-8')
            changed = ask(query)
            self.assertIn('220 EUR', changed)
            self.assertNotIn('110 EUR', changed)
            self.assertIn('Revoked', command('revoke-read'))
            self.assertNotIn('220 EUR', ask(query))
            self.assertIn('Revoked', command('revoke'))
            self.assertIn('No document folder', ask(query))


if __name__ == '__main__':
    unittest.main()
