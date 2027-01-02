"""Receipt retention behavior using a bounded in-memory store."""
from contextlib import contextmanager
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from li import assistance_receipts as receipts
from li.os_assistance_service import AssistanceService


class MemoryReceipts(receipts.ReceiptStore):
    def __init__(self, state_dir):
        super().__init__(state_dir)
        self.rows = {}
    @contextmanager
    def _locked(self):
        yield None
    def _scan(self, _directory):
        return [(name, value, len(json.dumps(value).encode())) for name, value in self.rows.items()]
    def _replace(self, _directory, name, raw):
        self.rows[name] = json.loads(raw)
    def _unlink(self, _directory, name):
        del self.rows[name]


class ReceiptSafety(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.store = MemoryReceipts(self.home / 'state')

    def account(self, name, result, retain=False):
        self.store.reserve(name, name+'-proposal')
        self.store.account(name, name+'-proposal', result, retain=retain)

    def test_uncertain_and_mismatched_survive_opt_out_and_idempotent_account(self):
        uncertain = {'state':'uncertain', 'receipt':{'state':'uncertain'}}
        mismatch = {'state':'observed', 'receipt':{'state':'uncertain'}}
        self.account('uncertain', uncertain)
        self.account('mismatch', mismatch)
        self.store.account('uncertain', 'uncertain-proposal', uncertain, retain=False)
        self.store.account('mismatch', 'mismatch-proposal', mismatch, retain=False)
        self.assertEqual({'uncertain.json', 'mismatch.json'}, set(self.store.rows))
        with self.assertRaises(ValueError):
            self.store.account('uncertain', 'uncertain-proposal', mismatch, retain=False)
        self.assertEqual(uncertain, self.store.rows['uncertain.json']['result'])

    def test_only_known_completed_records_are_removed_and_pruned(self):
        self.account('observed', {'state':'observed', 'receipt':{'state':'observed'}})
        self.account('failed', {'state':'failed', 'receipt':{'state':'failed'}})
        completed = {'state':'observed', 'receipt':{'state':'observed'}}
        self.account('previously-retained', completed, retain=True)
        self.store.account('previously-retained', 'previously-retained-proposal', completed, retain=False)
        self.store.reserve('cancelled', 'cancelled-proposal')
        self.store.cancel_before_dispatch('cancelled', 'cancelled-proposal', retain=False)
        self.assertEqual({}, self.store.rows)
        with patch.object(receipts, '_MAX_RECORDS', 3):
            self.account('uncertain', {'state':'uncertain', 'receipt':{'state':'uncertain'}})
            self.account('mismatch', {'state':'observed', 'receipt':{'state':'failed'}})
            self.account('complete', {'state':'observed', 'receipt':{'state':'observed'}}, retain=True)
            self.store.reserve('pending', 'pending-proposal')
            self.assertEqual({'uncertain.json', 'mismatch.json', 'pending.json'}, set(self.store.rows))
            with self.assertRaises(ValueError):
                self.store.reserve('overflow', 'overflow-proposal')
            self.assertEqual({'uncertain.json', 'mismatch.json', 'pending.json'}, set(self.store.rows))

    def test_service_reports_retained_uncertain_outcome(self):
        service = AssistanceService(self.home / 'runtime', self.home / 'preferences', model_factory=lambda: None)
        job = SimpleNamespace(envelope=SimpleNamespace(request_id='one', payload={'proposal_id':'proposal'}),
                              effect_proposal_id=None, effect_dispatched=True)
        with patch.object(receipts, 'ReceiptStore', return_value=self.store):
            service._write_effect_receipt(job)
            service._write_effect_receipt(job, {'state':'uncertain', 'receipt':{'state':'uncertain'}})
        self.assertTrue(job.effect_accounted)
        self.assertTrue(job.effect_uncertain)
        self.assertTrue(job.receipt_retained)
        self.assertIn('uncertain', service._effect_status(job)['effect_state'])
        self.assertIn('one.json', self.store.rows)


if __name__ == '__main__':
    unittest.main()
