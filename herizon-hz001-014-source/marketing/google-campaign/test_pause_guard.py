import copy
import json
import unittest
from unittest.mock import patch
from google.ads.googleads.client import GoogleAdsClient
from google.auth.credentials import AnonymousCredentials
import google_sdk


class PauseGuard(unittest.TestCase):
    def setUp(self):
        self.data = google_sdk.plan()
        self.client = GoogleAdsClient(credentials=AnonymousCredentials(), developer_token='offline', use_proto_plus=True)

    def substitute_plan(self, altered):
        read = google_sdk.Path.read_text
        return patch('google_sdk.Path.read_text', new=lambda path, *a, **kw: json.dumps(altered) if path.name == 'campaign.json' else read(path, *a, **kw))

    def test_request_contains_no_enabled_delivery_or_updates(self):
        operations = google_sdk.build(self.client, self.data)
        for op in operations:
            kind = op._pb.WhichOneof('operation')
            mutation = getattr(op, kind)
            self.assertEqual(mutation._pb.WhichOneof('operation'), 'create')
            resource = mutation.create
            if kind in ('campaign_operation', 'ad_group_operation', 'ad_group_ad_operation'):
                self.assertEqual(resource.status.name, 'PAUSED')
            if kind == 'ad_group_criterion_operation' and not resource.negative:
                self.assertEqual(resource.status.name, 'PAUSED')
        self.assertEqual(sum(o._pb.WhichOneof('operation') == 'campaign_budget_operation' for o in operations), 1)
        self.assertEqual(sum(o._pb.WhichOneof('operation') == 'campaign_operation' for o in operations), 1)

    def test_modified_plan_cannot_enable_or_raise_budget_or_change_account(self):
        for key, value in [('status', 'ENABLED'), ('daily_budget_micros', 20_000_000), ('customer_id', '1234567890')]:
            altered = copy.deepcopy(self.data)
            altered[key] = value
            with self.substitute_plan(altered):
                with self.assertRaises(ValueError):
                    google_sdk.plan()

    def test_unapproved_destination_and_enabled_group_rejected(self):
        for key, value in [('url', 'https://example.com/'), ('status', 'ENABLED')]:
            altered = copy.deepcopy(self.data)
            altered['ad_groups'][0][key] = value
            with self.substitute_plan(altered):
                with self.assertRaises(ValueError):
                    google_sdk.plan()

    def test_search_only_presence_targeting_and_shared_group_budget(self):
        operations = google_sdk.build(self.client, self.data)
        campaign = operations[1].campaign_operation.create
        self.assertEqual(campaign.geo_target_type_setting.positive_geo_target_type.name, 'PRESENCE')
        self.assertTrue(campaign.network_settings.target_google_search)
        self.assertFalse(campaign.network_settings.target_content_network)
        self.assertFalse(campaign.network_settings.target_search_network)
        for op in operations:
            if op._pb.WhichOneof('operation') == 'ad_group_operation':
                self.assertEqual(op.ad_group_operation.create.campaign, campaign.resource_name)


if __name__ == '__main__':
    unittest.main()
