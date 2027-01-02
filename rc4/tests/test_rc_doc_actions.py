"""Disposable Linux tests for explicitly reviewed document actions."""
from pathlib import Path
from contextlib import contextmanager
import hashlib
import json
import os
import tempfile
import threading
import unittest
from unittest.mock import patch

from li.rc_doc_actions import ActionProposal, DocumentActionSession
from li import rc_doc_actions as actions
from li.rc_documents import handle_document_request


@unittest.skipUnless(os.name == 'posix', 'requires Linux descriptor and mount APIs')
class DocumentActionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='rc-actions-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.folder = self.base / 'audit'
        self.folder.mkdir()
        self.state = self.base / 'state'
        self.source = self.folder / 'facture-AE-INV-4821.txt'
        self.data = 'Facture AE-INV-4821\nTotal TTC : 4321 EUR\n'.encode('utf-8')
        self.source.write_bytes(self.data)
        self.clock = [100.0]
        self.owner = DocumentActionSession(self.state, 'window-session-1', clock=lambda: self.clock[0])
        self.events = []
        self.permission('allow-search')
        self.permission('allow-read')

    def permission(self, op, path=None):
        return handle_document_request('/documents ' + op + ' "' + str(path or self.folder) + '"',
                                       state_dir=self.state, allow_changes=True)

    def propose(self, text, *, owner=None, session='window-session-1', interactive=True):
        return (owner or self.owner).propose(text, session_id=session, interactive=interactive)

    def reserve(self, proposal):
        self.events.append(('reserve', proposal.kind, proposal.destination,
                            Path(proposal.destination).exists() if proposal.destination else None))
        return 'synthetic-reservation'

    def finish(self, reservation, state):
        self.events.append(('finish', reservation, state))

    def approve(self, proposal, *, owner=None, session='window-session-1', interactive=True,
                reserve=None, finish=None):
        return (owner or self.owner).approve(proposal.code, session_id=session, interactive=interactive,
                    reserve=reserve or self.reserve, finish=finish or self.finish)

    def test_read_only_open_is_reviewed_same_window_and_single_use(self):
        proposal = self.propose('/documents propose-open "' + str(self.source) + '"')
        self.assertIsInstance(proposal, ActionProposal)
        self.assertEqual('open', proposal.kind)
        self.assertEqual(hashlib.sha256(self.data).hexdigest(), proposal.digest)
        self.assertNotIn('4321 EUR', proposal.preview)
        self.assertIn('Nothing has happened', proposal.preview)
        self.assertTrue(self.owner.pending)
        result = self.approve(proposal)
        self.assertEqual('complete', result.state)
        self.assertEqual(self.data.decode(), result.text)
        self.assertTrue(result.receipt_saved)
        self.assertEqual([('reserve', 'open', None, None), ('finish', 'synthetic-reservation', 'complete')], self.events)
        self.assertFalse(self.owner.pending)
        self.assertEqual('failed', self.approve(proposal).state)

    def test_copy_approved_bytes_only_and_no_overwrite(self):
        destination = self.folder / 'copy.txt'
        proposal = self.propose('/documents propose-copy "' + str(self.source) + '" "copy.txt"')
        self.assertIsInstance(proposal, ActionProposal)
        self.assertFalse(destination.exists())
        self.assertIn('Collision: absent', proposal.preview)
        result = self.approve(proposal)
        self.assertEqual('complete', result.state, result.message)
        self.assertEqual(self.data, destination.read_bytes())
        self.assertEqual(('reserve', 'copy', str(destination), False), self.events[0])
        self.assertEqual('complete', self.events[-1][-1])
        refusal = self.propose('/documents propose-copy "' + str(self.source) + '" "copy.txt"')
        self.assertIn('already exists', refusal)
        self.assertEqual(self.data, destination.read_bytes())

    def test_create_directly_in_granted_folder_with_separate_approval(self):
        self.permission('revoke-read')
        destination = self.folder / 'new-folder'
        proposal = self.propose('/documents propose-create "' + str(self.folder) + '" "new-folder"')
        self.assertIsInstance(proposal, ActionProposal)
        self.assertFalse(destination.exists())
        result = self.approve(proposal)
        self.assertEqual('complete', result.state)
        self.assertTrue(destination.is_dir())
        self.assertEqual(('reserve', 'create', str(destination), False), self.events[0])
        self.assertIn('already exists', self.propose('/documents propose-create "' + str(self.folder) + '" "new-folder"'))
        nested = self.folder / 'parent'
        nested.mkdir()
        self.assertIn('exact folder', self.propose('/documents propose-create "' + str(nested) + '" "child"'))

    def test_audit_english_natural_phrases_and_french_limitation(self):
        open_review = self.propose('Open the invoice AE-INV-4821 in my audit folder.')
        self.assertIsInstance(open_review, ActionProposal)
        self.assertEqual(str(self.source), open_review.source)
        copy_review = self.propose('Make a copy of the invoice AE-INV-4821 as AE-COPY.txt in my audit folder.')
        self.assertIsInstance(copy_review, ActionProposal)
        self.assertEqual(str(self.folder / 'AE-COPY.txt'), copy_review.destination)
        create_review = self.propose('Create a new folder named AE-ACTION-DENY inside ' + str(self.folder) + '.')
        self.assertIsInstance(create_review, ActionProposal)
        self.assertEqual(str(self.folder / 'AE-ACTION-DENY'), create_review.destination)
        self.assertIn('propose-open', self.propose('Ouvre la facture AE-INV-4821'))
        self.assertIsNone(self.propose('Explain what a computer does.'))

    def test_natural_copy_punctuation_location_and_non_document_requests(self):
        for punctuation in ('.', '?'):
            review = self.propose('Copy invoice AE-INV-4821 as backup.txt' + punctuation)
            self.assertIsInstance(review, ActionProposal)
            self.assertEqual(str(self.folder / 'backup.txt'), review.destination)
        review = self.propose('Copy invoice AE-INV-4821 as backup.txt in my audit folder.')
        self.assertIsInstance(review, ActionProposal)
        self.assertIn('Requested location: my audit folder', review.preview)
        self.assertIn('exact source folder', review.preview)
        self.assertIn('Cross-folder', self.propose('Copy invoice AE-INV-4821 as backup.txt in my other folder.'))
        self.assertIn('Cross-folder', self.propose('Copy invoice AE-INV-4821 as backup.txt in /tmp/other.'))
        for prompt in ('Open the file manager', 'Open document viewer', 'Crée un script Python pour lire un fichier'):
            self.assertIsNone(self.propose(prompt), prompt)

    def test_named_source_and_destination_never_silently_change_folder(self):
        self.assertIsInstance(self.propose('Open the invoice AE-INV-4821 in my audit folder.'), ActionProposal)
        self.assertIsInstance(self.propose('Copy invoice AE-INV-4821 as backup.txt in my audit folder.'), ActionProposal)
        for prompt in ('Open the invoice AE-INV-4821 in my archive folder.',
                       'Copy invoice AE-INV-4821 as backup.txt in my archive folder.'):
            with self.subTest(prompt=prompt):
                self.assertIsInstance(self.propose(prompt), str)
        self.assertFalse((self.folder / 'backup.txt').exists())

    def test_cancel_timeout_revoke_regrant_and_other_clients_fail_closed(self):
        command = '/documents propose-copy "' + str(self.source) + '" "copy.txt"'
        proposal = self.propose(command)
        self.assertIn('cancelled', self.owner.cancel(proposal.code, session_id='window-session-1', interactive=True))
        self.assertEqual('failed', self.approve(proposal).state)
        proposal = self.propose(command)
        self.clock[0] += 61
        self.assertFalse(self.owner.pending)
        self.assertEqual('failed', self.approve(proposal).state)
        proposal = self.propose(command)
        other = DocumentActionSession(self.state, 'window-session-1', clock=lambda: self.clock[0])
        self.assertEqual('failed', self.approve(proposal, owner=other).state)
        self.assertEqual('failed', self.approve(proposal, session='different').state)
        self.assertEqual('failed', self.approve(proposal, interactive=False).state)
        self.permission('revoke-read')
        self.permission('allow-read')
        self.assertEqual('failed', self.approve(proposal).state)
        proposal = self.propose(command)
        self.permission('revoke')
        self.permission('allow-search')
        self.permission('allow-read')
        self.assertEqual('failed', self.approve(proposal).state)
        self.assertFalse((self.folder / 'copy.txt').exists())
        self.assertEqual([], self.events)

    def test_legacy_permission_is_usable_but_regrant_invalidates_review(self):
        scope = self.state / 'scope.json'
        data = json.loads(scope.read_text(encoding='utf-8'))
        for row in data['roots']:
            row.pop('grant_id', None)
        scope.write_text(json.dumps(data), encoding='utf-8')
        proposal = self.propose('/documents propose-open "' + str(self.source) + '"')
        self.assertIsInstance(proposal, ActionProposal)
        self.permission('revoke-read')
        self.permission('allow-read')
        self.assertEqual('failed', self.approve(proposal).state)
        self.assertEqual([], self.events)

    def test_stale_source_parent_and_new_collision(self):
        command = '/documents propose-copy "' + str(self.source) + '" "copy.txt"'
        proposal = self.propose(command)
        self.source.write_text('Facture AE-INV-4821\nchanged\n', encoding='utf-8')
        self.assertEqual('failed', self.approve(proposal).state)
        self.source.write_bytes(self.data)
        proposal = self.propose(command)
        (self.folder / 'copy.txt').write_text('other synthetic data', encoding='utf-8')
        self.assertEqual('failed', self.approve(proposal).state)
        self.assertEqual('other synthetic data', (self.folder / 'copy.txt').read_text())
        (self.folder / 'copy.txt').unlink()
        proposal = self.propose(command)
        self.folder.rename(self.base / 'old-scope')
        self.folder.mkdir()
        self.assertEqual('failed', self.approve(proposal).state)
        self.assertFalse((self.folder / 'copy.txt').exists())
        self.assertEqual([], self.events)

    def test_no_alias_escape_symlink_hardlink_secret_or_unsafe_name(self):
        outside = self.base / 'outside'
        outside.mkdir()
        secret = outside / 'outside.txt'
        secret.write_text('outside marker', encoding='utf-8')
        (self.folder / 'link.txt').symlink_to(secret)
        (self.folder / 'linkdir').symlink_to(outside, target_is_directory=True)
        os.link(secret, self.folder / 'hard.txt')
        (self.folder / 'normal.txt').write_text('password: private-synthetic\n', encoding='utf-8')
        for path in (self.folder / 'link.txt', self.folder / 'linkdir' / 'outside.txt', self.folder / 'hard.txt', self.folder / 'normal.txt', secret):
            with self.subTest(path=str(path)):
                self.assertIsInstance(self.propose('/documents propose-open "' + str(path) + '"'), str)
        for name in ('../escape.txt', '.hidden.txt', 'secret.txt', 'bad\u202ename.txt'):
            with self.subTest(name=name):
                self.assertIsInstance(self.propose('/documents propose-copy "' + str(self.source) + '" "' + name + '"'), str)
        alias = '/' + str(self.folder)
        proposal = self.propose('/documents propose-create "' + alias + '" "created"')
        self.assertIsInstance(proposal, ActionProposal)
        self.permission('revoke')
        self.permission('allow-search')
        self.assertEqual('failed', self.approve(proposal).state)
        self.assertFalse((self.folder / 'created').exists())

    def test_receipt_reservation_failure_and_finalize_uncertainty(self):
        command = '/documents propose-copy "' + str(self.source) + '" "copy.txt"'
        proposal = self.propose(command)
        result = self.approve(proposal, reserve=lambda p: None)
        self.assertEqual('failed', result.state)
        self.assertFalse((self.folder / 'copy.txt').exists())
        proposal = self.propose(command)
        def bad_finish(*_):
            raise OSError('synthetic receipt failure')
        result = self.approve(proposal, finish=bad_finish)
        self.assertEqual('uncertain', result.state, result.message)
        self.assertFalse(result.receipt_saved)
        self.assertEqual(self.data, (self.folder / 'copy.txt').read_bytes())
        proposal = self.propose('/documents propose-open "' + str(self.source) + '"')
        result = self.approve(proposal, finish=bad_finish)
        self.assertEqual('uncertain', result.state)
        self.assertIsNone(result.text)

    def test_destination_appears_during_reservation_no_overwrite(self):
        proposal = self.propose('/documents propose-copy "' + str(self.source) + '" "copy.txt"')
        def race(_):
            (self.folder / 'copy.txt').write_text('competing synthetic file', encoding='utf-8')
            return 'reservation'
        result = self.approve(proposal, reserve=race)
        self.assertEqual('failed', result.state)
        self.assertEqual('competing synthetic file', (self.folder / 'copy.txt').read_text())
        self.assertEqual(('finish', 'reservation', 'failed'), self.events[-1])

    def test_expiry_after_reservation_stops_effect_and_finishes_receipt(self):
        proposal = self.propose('/documents propose-create "' + str(self.folder) + '" "created"')
        def delay(_):
            self.clock[0] += 61
            return 'reservation'
        result = self.approve(proposal, reserve=delay)
        self.assertEqual('failed', result.state)
        self.assertFalse((self.folder / 'created').exists())
        self.assertEqual(('finish', 'reservation', 'failed'), self.events[-1])

    def test_source_changed_during_receipt_reservation_fails_closed(self):
        proposal = self.propose('/documents propose-open "' + str(self.source) + '"')
        def change(_):
            self.source.write_text('Changed during synthetic reservation', encoding='utf-8')
            return 'reservation'
        result = self.approve(proposal, reserve=change)
        self.assertEqual('failed', result.state)
        self.assertIsNone(result.text)
        self.assertEqual(('finish', 'reservation', 'failed'), self.events[-1])

    def test_parent_changed_during_receipt_reservation_fails_closed(self):
        proposal = self.propose('/documents propose-create "' + str(self.folder) + '" "created"')
        old = self.base / 'old-scope'
        def change(_):
            self.folder.rename(old)
            self.folder.mkdir()
            return 'reservation'
        result = self.approve(proposal, reserve=change)
        self.assertEqual('failed', result.state)
        self.assertFalse((old / 'created').exists())
        self.assertFalse((self.folder / 'created').exists())
        self.assertEqual(('finish', 'reservation', 'failed'), self.events[-1])

    def test_cancel_signals_while_receipt_reservation_is_blocked(self):
        proposal = self.propose('/documents propose-create "' + str(self.folder) + '" "created"')
        entered, release, results = threading.Event(), threading.Event(), []
        def reserve(_):
            entered.set()
            if not release.wait(2):
                raise TimeoutError('synthetic reservation test timed out')
            return 'reservation'
        approval = threading.Thread(target=lambda: results.append(self.approve(proposal, reserve=reserve)))
        approval.start()
        self.assertTrue(entered.wait(2))
        cancellation = threading.Thread(target=self.owner.cancel_all)
        cancellation.start()
        self.assertTrue(self.owner._cancelled.wait(2))
        release.set()
        approval.join(2)
        cancellation.join(2)
        self.assertFalse(approval.is_alive())
        self.assertFalse(cancellation.is_alive())
        self.assertEqual('failed', results[0].state)
        self.assertFalse((self.folder / 'created').exists())
        self.assertEqual(('finish', 'reservation', 'failed'), self.events[-1])

    def test_cancel_during_proposal_construction_cannot_be_lost(self):
        entered, release, results = threading.Event(), threading.Event(), []
        original = actions._source_snapshot
        def snapshot(*args):
            entered.set()
            if not release.wait(2):
                raise TimeoutError('synthetic proposal test timed out')
            return original(*args)
        with patch.object(actions, '_source_snapshot', side_effect=snapshot):
            proposal = threading.Thread(target=lambda: results.append(self.propose('/documents propose-open "' + str(self.source) + '"')))
            proposal.start()
            self.assertTrue(entered.wait(2))
            cancellation = threading.Thread(target=self.owner.cancel_all)
            cancellation.start()
            self.assertTrue(self.owner._cancelled.wait(2))
            release.set()
            proposal.join(2)
            cancellation.join(2)
        self.assertFalse(proposal.is_alive() or cancellation.is_alive())
        self.assertIsInstance(results[0], str)
        self.assertIn('cancelled', results[0])
        self.assertFalse(self.owner.pending)

    def test_descriptor_close_failure_after_effect_finishes_uncertain(self):
        proposal = self.propose('/documents propose-create "' + str(self.folder) + '" "created"')
        opened, injected = [], [False]
        original_parent, original_close = actions._parent_fd, os.close
        def track(*args):
            result = original_parent(*args)
            opened.append(result[0])
            return result
        def close(fd):
            if len(opened) >= 2 and fd == opened[1] and not injected[0]:
                injected[0] = True
                original_close(fd)
                raise OSError('synthetic descriptor close failure')
            return original_close(fd)
        with patch.object(actions, '_parent_fd', side_effect=track), patch.object(actions.os, 'close', side_effect=close):
            result = self.approve(proposal)
        self.assertTrue(injected[0])
        self.assertTrue((self.folder / 'created').is_dir())
        self.assertEqual('uncertain', result.state)
        self.assertNotIn('No effect was performed', result.message)
        self.assertEqual(('finish', 'synthetic-reservation', 'uncertain'), self.events[-1])

    def test_initial_parent_close_failure_precedes_reservation_and_effect(self):
        proposal = self.propose('/documents propose-create "' + str(self.folder) + '" "created"')
        opened, injected = [], [False]
        original_parent, original_close = actions._parent_fd, os.close
        def track(*args):
            result = original_parent(*args)
            opened.append(result[0])
            return result
        def close(fd):
            if opened and fd == opened[0] and not injected[0]:
                injected[0] = True
                original_close(fd)
                raise OSError('synthetic descriptor close failure')
            return original_close(fd)
        with patch.object(actions, '_parent_fd', side_effect=track), patch.object(actions.os, 'close', side_effect=close):
            result = self.approve(proposal)
        self.assertTrue(injected[0])
        self.assertFalse((self.folder / 'created').exists())
        self.assertEqual('failed', result.state)
        self.assertEqual([], self.events)

    def test_scope_lock_close_failure_after_effect_finishes_uncertain(self):
        proposal = self.propose('/documents propose-create "' + str(self.folder) + '" "created"')
        original = actions.documents._locked_state
        @contextmanager
        def failed_close(*args):
            with original(*args) as state:
                yield state
                raise OSError('synthetic scope close failure')
        with patch.object(actions.documents, '_locked_state', side_effect=failed_close):
            result = self.approve(proposal)
        self.assertTrue((self.folder / 'created').is_dir())
        self.assertEqual('uncertain', result.state)
        self.assertNotIn('No effect was performed', result.message)
        self.assertEqual(('finish', 'synthetic-reservation', 'uncertain'), self.events[-1])


if __name__ == '__main__':
    unittest.main()
