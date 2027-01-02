"""Checks for the release builder. Requires no Herizon installation."""
from pathlib import Path
import importlib.util
import os
import stat
import tempfile
import unittest

path=Path(__file__).resolve().parents[1]/'tools/rc4/offline.py'
spec=importlib.util.spec_from_file_location('rc4_offline_builder',path)
o=importlib.util.module_from_spec(spec)
spec.loader.exec_module(o)

class OfflineRepositoryTests(unittest.TestCase):
    def test_post_install_audio_dependency_in_both_offline_packs(self):
        import json
        lock=json.loads((path.parent/'packs-lock.json').read_bytes())
        name='libflite1_2.2-7_amd64.deb'
        self.assertNotIn(name,lock['additional'])
        self.assertEqual(len(lock['additional']),117)
        self.assertEqual(len(lock['records']),1529)
        self.assertEqual(lock['records'][name]['size'],12811404)
        for pack in ('creative','media'):
            self.assertEqual(lock['packs'][pack].count(name),1)
        self.assertEqual(lock['records'][name]['sha256'],
                         '5945190970be7d4a1f71fb6f7e3e340ba2675e770605df0754051d617a6c5ee6')

    def test_verified_table_is_not_a_digest_substring(self):
        digest='a'*64
        row=f' {digest}  600 a.b/Packages\n'
        def verify(text):
            o.signed_index(text.encode(),'a.b/Packages',600,digest)
        verify('Suite: trixie\nSHA256:\n'+row+'SHA512:\n')
        for bad in ('SHA512:\n'+row,'SHA256:\nSHA512:\n'+row,
                    'SHA256:\n'+row.replace('a.b','aXb'),
                    'SHA256:\n'+row.replace(' 600 ',' 601 '),
                    'SHA256:\n'+row+row,'SHA256:\n'+row+'SHA256:\n'+row,
                    'SHA256:\n'+row.replace(digest,'c'*64)):
            with self.subTest(bad=bad),self.assertRaises(ValueError):verify(bad)

    def test_development_release_covers_only_both_published_indices(self):
        lines=[' '+('d'*64)+' 24 '+n+'\n' for n in (o.DIDX,o.DIDX+'.gz','extra')]
        def verify(rows):
            o.check_extension_coverage(('SHA256:\n'+''.join(rows)+'SHA512:\n').encode())
        verify(lines[:2])
        for bad in (lines[:1],lines,lines[:2]+lines[:1],lines[:2]+['\nSHA256:\n']):
            with self.subTest(bad=bad),self.assertRaises(ValueError):verify(bad)

    def test_guard_rejects_an_unreachable_or_absent_preinst(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d).resolve()/'preinst'
            with self.assertRaises(ValueError):o.check_preinst(p)
            p.write_bytes(b'#!/bin/sh\nset -eu\nexit 0\n')
            p.chmod(0o755)
            with self.assertRaises(ValueError):o.check_preinst(p)

    @unittest.skipIf(os.name=='nt','native POSIX modes')
    def test_explicit_modes_even_when_group_writable_by_default(self):
        with tempfile.TemporaryDirectory() as d:
            system=Path(d).resolve()
            p=system/o.OFFLINE
            previous=os.umask(0o002)
            try:
                (p/'lists').mkdir(parents=True)
                for name in ('lists/Packages','inventory.json','offline.sources'):
                    (p/name).write_bytes(b'data')
            finally:os.umask(previous)
            o.fix_permissions(p,stop=system)
            self.assertEqual(stat.S_IMODE(system.stat().st_mode),0o700)
            for f in system.rglob('*'):
                self.assertEqual(stat.S_IMODE(f.stat().st_mode),0o755 if f.is_dir() else 0o644)
            with self.assertRaises(ValueError):o.fix_permissions(p,stop=system/'elsewhere')
            (system/'link').symlink_to(system/'usr')
            with self.assertRaises(ValueError):o.fix_permissions(system/'link/share',stop=system)
            (p/'alias').symlink_to(p/'lists/Packages')
            with self.assertRaises(ValueError):o.fix_permissions(p)

if __name__=='__main__':unittest.main()
