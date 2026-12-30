"""Offline QA evidence controls. No microphone, appliance or model."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
import noca_speech as lab
from voice_report import extract,verify

class Evidence(unittest.TestCase):
    def test_audio_passthrough(self):
        pcm=b'\x04\x00'*1000
        with patch.dict(lab.os.environ,{'P0_PLAYBACK_TRIAL':''}):
            self.assertEqual(lab.replay_input('test','voice',155,pcm),pcm)

    def test_wav_and_pcm_checked(self):
        pcm=b'\x04\x00'*1000
        with tempfile.TemporaryDirectory() as d:
            uid=Path(d).stat().st_uid
            lookup=lambda p:Path(d)/'test-wav' if p=='test-wav' else Path(p)
            with (patch.dict(lab.os.environ,{'P0_PLAYBACK_TRIAL':'check'}),
                  patch.object(lab.os,'getuid',create=True,return_value=uid),
                  patch.object(lab,'Path',side_effect=lookup) as fake_paths):
                fake_paths.cwd.return_value=Path('/tmp/terra')
                for _ in range(2):
                    self.assertEqual(lab.replay_input('test','voice',155,pcm),pcm)
            root=Path(d)/'test-wav'
            first,second=[json.loads(l) for l in (root/'check.jsonl').read_bytes().splitlines()]
            self.assertFalse(first['reused'])
            self.assertTrue(second['reused'])
            data=(root/first['wav']).read_bytes()
            verify(first,data)
            with self.assertRaises(ValueError):verify(first,data+b'z')
            with self.assertRaises(ValueError):verify(dict(first,pcm_sha256='0'*64),data)

    def test_failed_voice_correction_stays_visible(self):
        rows=[dict(case='turn',event='prompt',speech='a'),
              dict(case='turn',event='alternative',raw='b',suggestion='c',choice='Cancel'),
              dict(case='turn',event='result',ok=False)]
        c=extract(rows)['turn']
        self.assertEqual(c['prompt']['speech'],'a')
        self.assertEqual(c['alternative']['raw'],'b')
        self.assertFalse(c['result']['ok'])
