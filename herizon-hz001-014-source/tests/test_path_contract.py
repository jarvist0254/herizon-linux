import unittest

from li.portable_bundle import _is_lexical_absolute_path, build_bundle, plan_import
from tests.test_portable_bundle import make_sample_records


class TestPathContract(unittest.TestCase):
    def test_absolute_helper_positive_controls(self):
        bs = chr(92)
        for path in ['/safe/project', 'C:/safe', 'C:' + bs + 'safe',
                     bs * 2 + 'server' + bs + 'share', '//server/share']:
            with self.subTest(path=path):
                self.assertTrue(_is_lexical_absolute_path(path))

    def test_absolute_helper_negative_controls(self):
        bs = chr(92)
        for path in ['', 'relative', 'C:relative', bs + 'root',
                     bs * 2 + 'server', bs * 2 + 'server' + bs,
                     '//server', '//server/', '///share', '//server//share']:
            with self.subTest(path=path):
                self.assertFalse(_is_lexical_absolute_path(path))

    def test_native_ids_preserved_and_plan_idempotent(self):
        raw = make_sample_records()
        raw['messages'][0]['id'] = 303
        raw['messages'][1]['id'] = 304
        raw['switches'][0]['id'] = 405
        raw['checkpoints'][0].update(id=506, start_message_id=303, end_message_id=304)
        raw['attachments'][0]['message_id'] = 303
        bundle = build_bundle(raw)
        self.assertEqual(bundle['data'], raw)
        plan = plan_import(bundle, target_state=raw,
                           destination_mappings={'proj-alpha': '/safe/projects/alpha'},
                           allowed_destination_roots=['/safe/projects'])
        self.assertEqual(plan.status, 'COMPLETE')
        self.assertEqual(plan.counts['idempotent'], 7)
        self.assertEqual(plan.counts['insert'], 0)
        self.assertEqual(plan.counts['conflict'], 0)
