"""Meeting answers quote local evidence, without inventing commitments."""
from types import SimpleNamespace
from unittest import TestCase
from li.rc_documents import _meeting_highlights

class MeetingHighlights(TestCase):
    def summarize(self, *lines, french=False):
        doc=SimpleNamespace(path='/documents/board.md',lines=lines)
        return '\n'.join(_meeting_highlights(doc,french))

    def test_structured_notes_with_cross_language_labels(self):
        answer=self.summarize('Compte rendu AB-83','Démonstration avant 2027-05-02',
                              'Budget : 360 EUR (estimation)', 'Responsable : Zoé',
                              'Decision: not yet decided')
        for field in ('Schedule — “Démonstration avant 2027-05-02”','Owner — “Zoé”',
                      'Budget — “360 EUR (estimation)”','Decision — “not yet decided”'):
            self.assertIn(field,answer)
        self.assertNotIn('Compte rendu',answer)
        self.assertIn('[/documents/board.md:3]',answer)
        self.assertIn('[/documents/board.md:2]',answer)

    def test_quotes_both_conflicting_fields_and_refuses_credentials(self):
        result=self.summarize('Action: Review estimates','Owner: A','Owner: B',
                              'Budget: not approved', 'password: a-secret-that-must-never-appear',french=True)
        self.assertIn('Responsable — “A”',result)
        self.assertIn('Responsable — “B”',result)
        self.assertIn('not approved',result)
        self.assertNotIn('a-secret',result)

    def test_bounded_excerpts_and_dates_are_not_inferred(self):
        result=self.summarize('The whiteboard was cleaned','Meeting 02/06/2027',
                              *('sample '+str(i) for i in range(40)), 'Risk: Equipment unavailable')
        self.assertEqual(result.count('[/documents/board.md:'),6)
        self.assertIn('Equipment unavailable',result)
        self.assertNotIn('Schedule —',result)
        self.assertIn('omitted',result)

    def test_secret_values_are_never_selected(self):
        import li.rc_documents as d
        for line in ('Action:password=SENSITIVE', 'Action: (password: SENSITIVE)',
                     'Owner: Alice [mot de passe: SENSITIVE]', 'Budget: api\x07key: SENSITIVE',
                     'Action: pa\x07ssword: SENSITIVE', 'Action: •token=SENSITIVE',
                     '**Action:** **password**: SENSITIVE'):
            with self.subTest(line=line):
                self.assertTrue(d._contains_secret(line))
                self.assertNotIn('SENSITIVE', self.summarize('Owner: Tim',line))
        answer=self.summarize('-----BEGIN PRIVATE KEY-----','SENSITIVE',
                              '-----END PRIVATE KEY-----','Budget: 100 EUR')
        self.assertNotIn('SENSITIVE',answer)
        self.assertIn('100 EUR',answer)

    def test_no_strengthening_of_labels_or_unrelated_dates(self):
        for line in ('Minutes written by Alice on 2027-05-02',
                     'Delay due to outage on 2027-04-10', 'Before 2026-06-01 we expected a delay',
                     'No deadline set for 2027-05-02', 'Meeting 2027-04-01: target before 02/06/2027',
                     'Migration not due before 2027-03-02', 'Migration avant le 31 février 2027'):
            with self.subTest(line=line):
                self.assertNotIn('Schedule —', self.summarize(line))
        answer=self.summarize('Cost: 400 EUR','Conclusion: No agreement','Outcome: None')
        self.assertIn('Cost: 400 EUR',answer)
        self.assertIn('Conclusion: No agreement',answer)
        self.assertIn('Outcome: None',answer)
        self.assertNotIn('Budget —',answer)
        self.assertNotIn('Decision —',answer)

    def test_emphasis_headers_and_french_fields(self):
        a=self.summarize('# Compte-rendu AB-83', '**Décisions :** Tester', '__Budget__: 90 EUR',
                         '- **Échéances** : 2 juin 2027', 'Responsables : Loïc et Luc',
                         'Date limite : 2 juin 2027', 'Assigné à : Léa', french=True)
        for item in ('Décision — “Tester”','Budget — “90 EUR”','Calendrier — “2 juin 2027”',
                     'Responsable — “Loïc et Luc”','Responsable — “Léa”'):
            self.assertIn(item,a)
        self.assertNotIn('AB-83',a)
        self.assertEqual(a.count('Calendrier —'),2)

    def test_revisions_outrank_incidental_prose(self):
        first=['# Meeting notes AB-83','Whiteboard cleaned','Owner: A','Action: Inspect',
               'Decision: Wait','Schedule: next year','Budget: 100 EUR']
        a=self.summarize(*first,'Budget: not approved yet')
        self.assertIn('not approved yet',a)
        self.assertNotIn('Whiteboard',a)
        b=self.summarize(*first,'Risk: unstable','Budget: not approved','Owner: B')
        self.assertEqual(b.count('[/documents/board.md:'),6)
        self.assertIn('Additional entries',b)
        self.assertIn('Budget',b.split('Additional entries')[-1])
        self.assertIn('Owner',b.split('Additional entries')[-1])


class MeetingRequest(TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        from li.rc_documents import handle_document_request
        tmp=tempfile.TemporaryDirectory(prefix='rc4-meeting-')
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)/'board'
        self.root.mkdir()
        self.ask=lambda text,**kw: handle_document_request(text,state_dir=self.root.parent/'state',**kw)
        for mode in ('allow-search','allow-read'):
            self.ask(f'/documents {mode} "{self.root}"',allow_changes=True)
        self.file=self.root/'board.md'
        self.file.write_text('# Meeting notes AB-83\nDecision: Review\nOwner: Lea\n'
            'Action: Travel\nRisk: delivery\nSchedule: March\nBudget: 100 EUR\n'
            'The migration was deferred.\n',encoding='utf8')

    def test_by_name_short_id_language_and_purpose(self):
        for query in ('Summarize board.md', 'Summarise AB-83', 'Show highlights of our meeting'):
            with self.subTest(query=query):self.assertIn('Meeting highlights',self.ask(query) or '')
        for query in ('Résume AB-83','Donne la synthèse de notre réunion',
                      'Quel est le résumé de notre réunion ?'):
            with self.subTest(query=query):self.assertIn('Points clés',self.ask(query) or '')
        self.assertNotIn('Meeting highlights', self.ask('When does our meeting resume?') or '')
        self.assertNotIn('Meeting highlights', self.ask('/find board.md') or '')
        a=self.ask('Summarize the meeting notes: focus on migration')
        self.assertIn('The migration was deferred.',a or '')
        self.assertIn('board.md:8]',a or '')

    def test_meeting_summary_precedes_draft_or_amount_intent(self):
        for name in ('meeting_notes.md','meeting.md','compte_rendu.md'):
            self.file=self.file.rename(self.root/name)
            self.assertIn('Points clés',self.ask('Synthèse de notre '+name) or '')
            for tail in (' about the quote follow-up',' about the invoice amount'):
                a=self.ask('Summarize '+name+tail) or ''
                self.assertIn('Meeting highlights',a)
                self.assertNotIn('Draft',a)
                self.assertNotIn('invoice total',a)

    def test_empty_and_sensitive_documents(self):
        self.file=self.file.rename(self.root/'meeting.md')
        self.file.write_text('',encoding='utf8')
        a=self.ask('Summarize meeting.md')
        self.assertIn('empty',a or '')
        self.assertNotIn('No readable passages',a or '')
        self.file.write_text('Meeting notes\nOwner: Lea (password: SENSITIVE)\n',encoding='utf8')
        a=self.ask('Summarize meeting.md')
        self.assertNotIn('SENSITIVE',a or '')
        self.assertNotIn('Owner —',a or '')
