"""Release manual integrity, local retrieval, and readable HTML coverage."""
import hashlib
from html.parser import HTMLParser
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from li import guide_index, manual_qrag, topics

ROOT = Path(__file__).resolve().parents[1]
MANUAL = ROOT / 'tools/rc4/manual/USER_MANUAL.md'
HTML = ROOT / 'tools/rc4/manual/manual.html'


class PageParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = set()
        self.external_assets = []
        self.text = []
    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get('id'):
            self.ids.add(attrs['id'])
        if tag in {'script', 'img', 'link'} and any(attrs.get(k, '').startswith(('http:', 'https:')) for k in ('src', 'href')):
            self.external_assets.append(attrs)
    def handle_data(self, data):
        self.text.append(data)


class ManualPrivacy(unittest.TestCase):
    def test_bound_manual_hash_ranges_and_actual_retrieval(self):
        raw = MANUAL.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        self.assertEqual(manual_qrag.DIGEST, digest)
        expected = {'scope.en': 'native search', 'files.en': 'word document',
                    'updates.en': 'before upgrading'}
        with tempfile.TemporaryDirectory() as temp:
            fixture = Path(temp) / 'USER_MANUAL.md'
            fixture.write_bytes(raw)
            overrides = {}
            for key, phrase in expected.items():
                path, expected_hash, start, end = guide_index.INDEX[key]
                self.assertEqual('/usr/share/herizon/manual/USER_MANUAL.md', path)
                self.assertEqual(digest, expected_hash)
                self.assertIn(phrase, '\n'.join(raw.decode().splitlines()[start-1:end]).lower())
                overrides[key] = (str(fixture), expected_hash, start, end)
            with patch.dict(topics.INDEX, overrides), patch.object(manual_qrag, 'GUIDE', fixture):
                self.assertEqual(raw.decode(), manual_qrag.verified())
                for key, phrase in expected.items():
                    self.assertIn(phrase, topics.read(key).lower())
                hits = manual_qrag.retrieve('Manual: what is the idle limit?')
                self.assertTrue(hits)
                answer, citations = manual_qrag.select('Manual: what is the idle limit?', hits,
                                                       SimpleNamespace(guidance=lambda *_a, **_k: '1'))
                self.assertIn('60-second', answer)
                self.assertEqual(str(fixture), citations[0]['path'])
                fixture.write_text('changed', encoding='utf-8')
                self.assertEqual('', manual_qrag.verified())
                self.assertEqual('', topics.read('scope.en'))

    def test_html_covers_current_manual_and_uses_no_remote_assets(self):
        page = PageParser()
        page.feed(HTML.read_text(encoding='utf-8'))
        body = ' '.join(page.text)
        for required in ('1.2.4.1-rc.4', '1.2.4.1~rc.4-1', '/documents', '/find', '/trace',
                         '60-second', '30-second', 'SSH', 'uncertain'):
            self.assertIn(required, body)
        self.assertTrue({'manual-search', 'manual-clear', 'search-status', 'manual-doc'} <= page.ids)
        self.assertFalse(page.external_assets)


if __name__ == '__main__':
    unittest.main()
