"""Read existing GA4 property settings only; never send visitor events."""
import json
from pathlib import Path
from google.analytics.admin_v1beta import AnalyticsAdminServiceClient
from google.oauth2 import service_account
from google.api_core.exceptions import GoogleAPICallError
from google.auth.exceptions import RefreshError

ARCHIVE = Path('D:/project_cold/auton dropshipper/.secrets/secrets_with_ga4.json')


def existing_service_credentials(scopes):
    saved = json.loads(ARCHIVE.read_text(encoding='utf-8-sig'))
    info = json.loads(saved['GA4_SERVICE_ACCOUNT_JSON'])
    return service_account.Credentials.from_service_account_info(info, scopes=scopes)


def main():
    client = AnalyticsAdminServiceClient(credentials=existing_service_credentials(['https://www.googleapis.com/auth/analytics.readonly']))
    prop = client.get_property(name='properties/525908317')
    streams = list(client.list_data_streams(parent=prop.name))
    links = list(client.list_google_ads_links(parent=prop.name))
    events = list(client.list_key_events(parent=prop.name))
    result = {'property': prop.name, 'display_name': prop.display_name,
              'streams': [{'name': s.name, 'display_name': s.display_name,
                           'url': s.web_stream_data.default_uri,
                           'measurement_id': s.web_stream_data.measurement_id} for s in streams],
              'google_ads_links': [{'customer_id': x.customer_id, 'ads_personalization_enabled': x.ads_personalization_enabled} for x in links],
              'key_events': [x.event_name for x in events]}
    (Path(__file__).parent / 'analytics-readback.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps(result))


if __name__ == '__main__':
    try:
        main()
    except (GoogleAPICallError, RefreshError) as exc:
        print(json.dumps({'result': 'ANALYTICS_AUTH_OR_ACCESS_FAILED', 'type': type(exc).__name__}))
        raise SystemExit(2)
