"""Routing tests: Chat permission cannot fall through to the native index."""
from pathlib import Path
from types import SimpleNamespace
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

from li.os_assistance_dispatch import AssistanceDispatch
from li.os_assistance_protocol import SearchPage
from li.os_controller import CommandCenter
from li.rc_documents import handle_document_request


class RecordingTransport:
    def __init__(self):
        self.calls = []

    def request(self, operation, payload, context, **kwargs):
        self.calls.append((operation, payload))
        result = {'answer': 'synthetic command response', 'state': 'advisory',
                  'heads': {'route': 'local_model'}, 'actions': [], 'citations': []}
        return {'state': 'complete', 'request_id': 'a' * 32, 'payload': {'result': result}}

    def cancel(self, key):
        pass


@unittest.skipUnless(os.name == 'posix', 'the document boundary uses Linux dirfd APIs')
class DocumentRoutingBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='rcdocroute-')
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name)
        self.transport = RecordingTransport()
        self.client = CommandCenter(state_dir=self.state, client=self.transport)
        self.client.preferences.set_core_enabled(True)
        self.client.preferences.set_retain_conversations(True)

    def test_generic_requests_do_not_hit_service_model_or_history(self):
        questions = (
            'find files about budget',
            'search documents containing payroll',
            'look for my notes about migration',
            'find my annual report file in the approved folder',
            'Read my file /home/example/notes.txt',
            'Where is the document named strategy?',
            'What does budget.txt say?',
            'Trouve les fichiers dans mon dossier de budget',
            '/explain find files containing budget',
            '/find budget',
        )
        for question in questions:
            with self.subTest(question=question):
                before = len(self.transport.calls)
                result = self.client.request(question)
                self.assertRegex(result['answer'].lower(), r'folder|dossier')
                self.assertEqual(before, len(self.transport.calls), result)
                self.assertEqual('documents', result.get('heads', {}).get('route'))
        self.assertEqual([], self.client.history())

    def test_generic_search_with_scope_uses_only_permitted_text(self):
        allowed = self.state / 'selected'
        excluded = self.state / 'excluded'
        allowed.mkdir()
        excluded.mkdir()
        (allowed / 'budget.txt').write_text('allowed-budget-marker\n', encoding='utf-8')
        (excluded / 'budget.txt').write_text('excluded-budget-marker\n', encoding='utf-8')
        self.client.request('/documents allow-search "' + str(allowed) + '"')
        self.client.request('/documents allow-read "' + str(allowed) + '"')
        result = self.client.request('find files about budget')
        self.assertIn('allowed-budget-marker', result['answer'])
        self.assertNotIn('excluded-budget-marker', result['answer'])
        self.assertEqual([], self.transport.calls)
        self.assertEqual([], self.client.history())
        self.client.request('/documents revoke "' + str(allowed) + '"')
        self.assertNotIn('allowed-budget-marker', self.client.request('find files about budget')['answer'])

    def test_noninteractive_input_cannot_change_scope(self):
        candidate = self.state / 'selected'
        candidate.mkdir()
        reply = self.client.request('/documents allow-search "' + str(candidate) + '"', allow_project=False)
        self.assertIn('interactive', reply['answer'])
        self.assertIn('No folders', self.client.request('/documents')['answer'])

    def test_supplied_text_summaries_do_not_enter_document_route(self):
        prompts = (
            'Summarize in one sentence: The team moved its files to open-source software to save money.',
            "Résume en une phrase : l'équipe a migré ses fichiers vers un logiciel libre pour économiser de l'argent.",
            'Translate the following sentence: Find files containing budget.',
        )
        for prompt in prompts:
            with self.subTest(prompt=prompt):
                result = self.client.request(prompt)
                self.assertNotEqual('documents', result.get('heads', {}).get('route'))
                self.assertNotIn('No document folder', result.get('answer', ''))

    def test_generic_invoice_drafts_reach_local_answer_but_source_requests_do_not(self):
        prompts = (
            ('Write a polite reminder to send an invoice tomorrow.', 'tomorrow'),
            ('Draft a friendly message asking them to forward the invoice on Friday.', 'friday'),
            ('Rédige un rappel courtois pour envoyer une facture demain.', 'demain'),
            ('Écris un message professionnel pour transmettre la facture le 12 février 2028.', '12 février 2028'),
            ('Write a polite reminder in French to send an invoice tomorrow.', 'demain'),
            ('Rédige en anglais un rappel poli pour envoyer la facture demain.', 'tomorrow'),
        )
        for prompt, expected in prompts:
            with self.subTest(prompt=prompt):
                result = self.client.request(prompt)
                self.assertEqual('local_answers', result.get('heads', {}).get('route'), result)
                self.assertIn(expected, result.get('answer', '').casefold())
        for prompt in ('Write a follow-up email for invoice ZX-INV-1394.',
                       'Write a follow-up based on the quotation in my folder.'):
            with self.subTest(prompt=prompt):
                result = self.client.request(prompt)
                self.assertEqual('documents', result.get('heads', {}).get('route'), result)

    def test_help_commands_editor_python_and_voice_not_document_requests(self):
        unrelated = ('/help', 'open text editor', 'open file manager', '/plan open text editor',
                     'How do I find my files?', 'Explain how file systems work.',
                     '/explain find /home/example -name "*.txt"',
                     'Write a Python script to find files in my folder.',
                     '/goal create a Python file reader', '/noca status',
                     'what is the file called?', 'what is the name of the file?')
        for question in unrelated:
            with self.subTest(question=question):
                self.assertIsNone(handle_document_request(question, state_dir=self.state / 'direct'))
        result = self.client.request('/explain find /home/example -name "*.txt"')
        self.assertEqual('synthetic command response', result['answer'])
        self.assertEqual('explain', self.transport.calls[-1][0])

    def test_service_implicit_search_denied_explicit_native_retrieval_works(self):
        native = Mock(side_effect=AssertionError('implicit native search'))
        retrieve = Mock(side_effect=AssertionError('implicit retrieval'))
        dispatch = SimpleNamespace(_enabled=lambda: None, core=object(), knowledge=SimpleNamespace(),
                                   _core_explain_search=native, retrieve=retrieve)
        for text in ('find files about budget', 'look for documents containing budget',
                     'find budget file in the approved folder'):
            with self.subTest(text=text):
                result = AssistanceDispatch.explain(dispatch, {'query': text}, None)
                self.assertIn('No native system search was run', result['answer'])
                self.assertFalse(result['citations'])
        native.assert_not_called()
        retrieve.assert_not_called()
        page = SearchPage((), None, True, None)
        core_search = Mock(return_value=SimpleNamespace(page=page))
        dispatch._core_search = core_search
        result = AssistanceDispatch.retrieve(dispatch, {'query': 'budget', 'root_ids': []}, None)
        self.assertEqual([], result['results'])
        core_search.assert_called_once()

    def test_scope_help_distinguishes_chat_from_native_and_does_not_claim_old_manual(self):
        from li import local_help, topics
        for question in ('search permissions', 'which folders can herizon search'):
            answer = local_help.answer(question)
            self.assertIn('/documents', answer)
            self.assertIn('/find', answer)
            self.assertIn('Native Search', answer)
            self.assertIn('may be wider', answer)
            self.assertNotIn('Chat cannot grant', answer)
        with patch.object(topics, 'topic', return_value='scope.fr'):
            hit = topics.lookup('synthetic French scope question')
        answer, heads = topics.response(hit)
        self.assertIn('/documents', answer)
        self.assertIn('recherche native', answer)
        self.assertEqual('local_help', heads['route'])
        self.assertTrue(hit['source'].endswith('local_help.py'))


if __name__ == '__main__':
    unittest.main()
