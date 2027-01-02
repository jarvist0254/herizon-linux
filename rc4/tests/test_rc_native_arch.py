"""Debian 13 writes arch-native even on single-architecture installations."""
import os
from pathlib import Path
import tempfile
from unittest import TestCase, skipUnless
from unittest.mock import patch
from li import app_pack_task as task

class NativeArchitecture(TestCase):
    def test_one_native_architecture_only(self):
        for raw in (b'amd64\n', b'amd64', b'arm64\n'):
            self.assertEqual(task._parse_arch_body(raw,len(raw)),raw.decode().strip())
        for raw in (b'', b'amd64\ni386\n', b'amd64\r\n', b'AMD64\n', b'arch-\x00',
                    b'all\n', b'any\n', b'amd64\n\n', b'../amd64', b'-amd64', b'\xff'):
            self.assertIsNone(task._parse_arch_body(raw,len(raw)))
        self.assertIsNone(task._parse_arch_body(b'amd64',4))
        self.assertEqual(task.DPKG_ARCH_RELATIVE_PATH,'var/lib/dpkg/arch-native')

    @skipUnless(os.name=='posix','uses directory descriptors')
    def test_read_native_and_refuse_mutable_or_linked_files(self):
        with tempfile.TemporaryDirectory() as d, patch.object(task,'_ROOT_UID',os.getuid()):
            root=Path(d).resolve()
            parent=root/'var/lib/dpkg'
            parent.mkdir(parents=True)
            for p in (root/'var',root/'var/lib',parent):p.chmod(0o755)
            old=parent/'arch'
            old.write_bytes(b'i386\n')
            read=lambda:task.read_installed_host_architecture(root)
            self.assertIsNone(read())
            p=parent/'arch-native'
            p.write_bytes(b'amd64\n')
            p.chmod(0o644)
            self.assertEqual(read(),'amd64')
            p.chmod(0o664)
            self.assertIsNone(read())
            p.chmod(0o644)
            parent.chmod(0o775)
            self.assertIsNone(read())
            parent.chmod(0o755)
            p.unlink()
            p.symlink_to(old)
            self.assertIsNone(read())
