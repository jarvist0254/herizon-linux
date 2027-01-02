"""Natural copy destinations must resolve exactly to the source folder."""
from contextlib import nullcontext
from pathlib import Path
import os
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

# Only the mocked host tests run on Windows; production uses Linux fcntl.
if os.name != 'posix':
    sys.modules.setdefault('fcntl', types.ModuleType('fcntl'))

from li import rc_doc_actions as actions
from li import rc_documents as documents


class MockedCopyDestinations(unittest.TestCase):
    def setUp(self):
        self.source = '/synthetic/allowed/audit/invoice-QM-INV-5724.txt'
        self.root = actions._absolute('/synthetic/allowed')
        self.row = {'path': self.root, 'device': 1, 'inode': 2, 'grant_id': 'a' * 32, 'read': True}
        self.info = types.SimpleNamespace(st_dev=1, st_ino=3)
        self.owner = actions.DocumentActionSession('/synthetic/state', 'copy-test')

    def propose(self, suffix, source_query='invoice QM-INV-5724'):
        query = 'Copy ' + source_query + ' as copy.txt' + suffix
        with patch.object(documents, '_locked_state', return_value=nullcontext('fixture')), \
             patch.object(documents, '_load', return_value=[self.row]), \
             patch.object(self.owner, '_natural_source', return_value=self.source), \
             patch.object(actions, '_root_for', return_value=self.row), \
             patch.object(actions, '_parent_fd', return_value=(42, self.info, 'mount')), \
             patch.object(actions, '_source_snapshot', return_value=(b'synthetic\n', 'b' * 64, ('identity',))), \
             patch.object(actions, '_absent'), patch.object(actions.os, 'close'):
            return self.owner.propose(query, session_id='copy-test', interactive=True)

    def test_clear_same_folder_destinations_preserve_full_source_and_target(self):
        suffixes = ('', '.', '?', ' in my folder.', ' in our approved folder.',
                    ' in my audit folder.', ' in our "audit" folder.',
                    ' in my folder named "audit" please.', ' in my folder named audit.',
                    ' inside /synthetic/allowed/audit', ' in "/synthetic/allowed/audit".')
        expected_source = actions._absolute(self.source)
        expected_parent = os.path.dirname(expected_source)
        for suffix in suffixes:
            with self.subTest(suffix=suffix):
                result = self.propose(suffix)
                self.assertIsInstance(result, actions.ActionProposal)
                self.assertEqual(result.kind, 'copy')
                self.assertEqual(result.source, expected_source)
                self.assertEqual(result.destination, os.path.join(expected_parent, 'copy.txt'))
                self.assertIn('Nothing has happened', result.preview)

    def test_empty_bare_unclosed_malformed_or_compound_destinations_never_propose(self):
        values = ('""', '"   "', 'archive', '"archive"', '"archive', 'my "archive',
                  'my', 'the', '.', '..', '~', '"archive" folder or "backup"',
                  'my "archive" approved folder', 'my archive.bak folder',
                  'my audit folder or archive', 'my "audit" folder and archive',
                  'my audit folder inside archive', 'my audit folder please and backup',
                  'my folder named audit please and backup', 'my folder named audit unexpected',
                  '/synthetic/allowed/audit/..', '/synthetic/allowed/audit.',
                  '"/synthetic/allowed/audit/.."', '/synthetic/allowed/other',
                  '"/synthetic/allowed/audit" or "/synthetic/other"',
                  '"/synthetic/allowed/audit" extra', 'my other folder')
        for value in values:
            with self.subTest(destination=value):
                result = self.propose(' in ' + value)
                self.assertNotIsInstance(result, actions.ActionProposal)
                self.assertFalse(self.owner.pending)

    def test_full_source_path_is_preserved_with_quoted_exact_destination(self):
        query = 'Copy "' + self.source + '" as copy.txt in "/synthetic/allowed/audit".'
        parsed = actions._parse(query)
        self.assertIsInstance(parsed, tuple)
        self.assertEqual(parsed[1], '"' + self.source + '"')
        self.assertEqual(parsed[2][1], '"/synthetic/allowed/audit".')
        proposal = self.propose(' in "/synthetic/allowed/audit".', '"' + self.source + '"')
        self.assertIsInstance(proposal, actions.ActionProposal)
        self.assertEqual(proposal.source, actions._absolute(self.source))
        self.assertEqual(proposal.destination, os.path.join(os.path.dirname(proposal.source), 'copy.txt'))

    def test_full_source_path_ignores_identifiers_in_ancestor_names(self):
        root = '/synthetic/rc4-copy-destination-p89/allowed'
        target = documents._Document(root, 'audit/invoice-QM-INV-5724.txt',
                                     ('Invoice QM-INV-5724',), 'a' * 64)
        duplicate = documents._Document('/synthetic/other-123/allowed', target.relative,
                                        ('Invoice QM-INV-5724',), 'b' * 64)
        scan = documents._Scan([target, duplicate])
        self.assertGreater(len(set(documents._identifiers(target.path))), 1)
        with patch.object(documents, '_scan_roots', return_value=scan):
            self.assertEqual(self.owner._natural_source('"' + target.path + '"', [{}]), target.path)
            for query in ('"' + target.path + '" and "' + duplicate.path + '"',
                          'invoice ZZ-INV-9999 in "' + target.path + '"',
                          'invoice QM-INV-5724 and invoice ZZ-INV-9999',
                          '"invoice-QM-INV-5724.txt"'):
                with self.subTest(query=query), self.assertRaises(actions._Refusal):
                    self.owner._natural_source(query, [{}])

    def test_independent_identifiers_must_match_the_selected_basename(self):
        root = '/synthetic/rc4-copy-destination-p89/allowed'
        notes = documents._Document(root, 'audit/notes.txt', ('Synthetic notes',), 'a' * 64)
        exact = documents._Document(root, 'audit/QM-INV-5724.txt', ('Invoice QM-INV-5724',), 'b' * 64)
        unreadable = documents._Document(root, 'audit/restricted.txt', None, None)
        scan = documents._Scan([notes, exact, unreadable])
        with patch.object(documents, '_scan_roots', return_value=scan):
            for query, expected in (('"' + notes.path + '"', notes.path),
                                    ('"' + notes.path + '" please', notes.path),
                                    ('invoice QM-INV-5724 in "' + exact.path + '"', exact.path)):
                with self.subTest(query=query):
                    self.assertEqual(self.owner._natural_source(query, [{}]), expected)
            wrong = (
                'invoice ZZ-INV-9999 in "' + notes.path + '"',
                'invoice ZZ-INV-9999 and "' + notes.path + '"',
                'invoice ZZ-INV-9999 in "' + exact.path + '"',
                '"/synthetic/rc4-copy-destination-p89/allowed/audit/missing.txt"',
                '"' + unreadable.path + '"',
                '"' + notes.path + '" and "' + notes.path + '"',
                '"' + notes.path + '"suffix' + notes.path,
                '"' + notes.path,
                notes.path + '"',
                '"' + notes.path + '"suffix',
                'prefix"' + notes.path + '"',
                '"' + notes.path + '".bak',
                notes.path + '.bak',
                notes.path + '/other',
                notes.path + '”',
            )
            for query in wrong:
                with self.subTest(query=query), self.assertRaises(actions._Refusal):
                    self.owner._natural_source(query, [{}])

    def test_destination_is_not_silently_trimmed_by_parser(self):
        for value in ('/synthetic/allowed/audit/..', '/synthetic/allowed/audit.',
                      '""', '"archive" folder or "backup"'):
            with self.subTest(value=value):
                parsed = actions._parse('Copy invoice QM-INV-5724 as copy.txt in ' + value)
                self.assertIsInstance(parsed, tuple)
                self.assertEqual(parsed[2][1], value)

    def test_incomplete_destination_cannot_create_proposal(self):
        for suffix in (' in', ' inside', ' in ', ' inside '):
            with self.subTest(suffix=suffix):
                self.assertNotIsInstance(self.propose(suffix), actions.ActionProposal)


@unittest.skipUnless(os.name == 'posix', 'requires Linux descriptor and mount APIs')
class RealCopyDestinations(unittest.TestCase):
    def test_rejections_and_explicit_approved_same_folder_copy(self):
        with tempfile.TemporaryDirectory(prefix='rc4-copy-destination-') as temporary:
            base = Path(temporary)
            allowed, state = base / 'allowed', base / 'state'
            audit = allowed / 'audit'
            audit.mkdir(parents=True)
            source = audit / 'invoice-QM-INV-5724.txt'
            source.write_bytes(b'Invoice QM-INV-5724\nTotal TTC: 110 EUR\n')
            for permission in ('allow-search', 'allow-read'):
                response = documents.handle_document_request('/documents ' + permission + ' "' + str(allowed) + '"',
                                                             state_dir=state, allow_changes=True)
                self.assertIn('permitted', response)
            owner = actions.DocumentActionSession(state, 'copy-test')
            for dest in ('""', 'archive', 'my', '..', 'my audit folder or archive',
                         str(audit) + '/..', str(audit) + '.'):
                with self.subTest(destination=dest):
                    result = owner.propose('Copy invoice QM-INV-5724 as copy.txt in ' + dest,
                                           session_id='copy-test', interactive=True)
                    self.assertNotIsInstance(result, actions.ActionProposal)
                    self.assertFalse((audit / 'copy.txt').exists())
                    self.assertFalse((allowed / 'copy.txt').exists())
            proposal = owner.propose('Copy invoice QM-INV-5724 as copy.txt in my audit folder.',
                                     session_id='copy-test', interactive=True)
            self.assertIsInstance(proposal, actions.ActionProposal)
            self.assertEqual(proposal.source, str(source))
            self.assertEqual(proposal.destination, str(audit / 'copy.txt'))
            self.assertFalse((audit / 'copy.txt').exists())
            receipts = []
            result = owner.approve(proposal.code, session_id='copy-test', interactive=True,
                                   reserve=lambda _proposal: 'synthetic',
                                   finish=lambda token, status: receipts.append((token, status)))
            self.assertEqual(result.state, 'complete', result.message)
            self.assertEqual((audit / 'copy.txt').read_bytes(), source.read_bytes())
            self.assertEqual(receipts, [('synthetic', 'complete')])
            path_query = 'Copy "' + str(source) + '" as copy2.txt in "' + str(audit) + '".'
            path_proposal = owner.propose(path_query, session_id='copy-test', interactive=True)
            self.assertIsInstance(path_proposal, actions.ActionProposal)
            self.assertEqual(path_proposal.source, str(source))
            self.assertEqual(path_proposal.destination, str(audit / 'copy2.txt'))
            path_result = owner.approve(path_proposal.code, session_id='copy-test', interactive=True,
                                        reserve=lambda _proposal: 'path-copy',
                                        finish=lambda token, status: receipts.append((token, status)))
            self.assertEqual(path_result.state, 'complete', path_result.message)
            self.assertEqual((audit / 'copy2.txt').read_bytes(), source.read_bytes())


if __name__ == '__main__':
    unittest.main()
