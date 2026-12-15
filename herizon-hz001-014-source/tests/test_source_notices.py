import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PRODUCT = ROOT
SUT = PRODUCT / 'os_image' / 'installed' / 'install_source_notices.py'
SPEC = importlib.util.spec_from_file_location('install_source_notices', SUT)
module = importlib.util.module_from_spec(SPEC) if SPEC and SUT.exists() else None
if SPEC and SUT.exists():
    SPEC.loader.exec_module(module)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def put(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


class SourceNoticeInstallTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.input = self.root / 'packet'
        self.input.mkdir()
        self.output = self.root / 'install' / 'source-supplement'
        self.notice = b'Copyright (c) Example. Licensed under MIT.\n'
        self.zip_notice = b'PK\x03\x04sample license archive bytes'
        put(self.input / 'iso-notices' / 'debian' / 'copyright.txt', self.notice)
        put(self.input / 'iso-notices' / 'tools' / 'licenses.zip', self.zip_notice)
        # Source-sidecar payload and metadata are present under input, but none
        # of those files may be copied into the ISO notice destination.
        self.sidecar = b'CORRESPONDING SOURCE BYTES'
        object_path = 'corresponding-source/debian/objects/sha256/' + sha(self.sidecar)
        put(self.input / object_path, self.sidecar)
        self.partial_bytes = b'{"attempt":"incomplete"}\n'
        self.complete_bytes = b'{"attempt":"complete"}\n'
        partial_sha = sha(self.partial_bytes)
        complete_sha = sha(self.complete_bytes)
        put(self.input / 'corresponding-source' / 'debian' / 'download-attempt-partial-receipt.json', self.partial_bytes)
        put(self.input / 'corresponding-source' / 'debian' / 'download-completion-receipt.json', self.complete_bytes)
        self.base_sidecar = b'INSTALLED BASE SOURCE BYTES'
        base_object_path = 'corresponding-source/debian/installed-base/objects/sha256/' + sha(self.base_sidecar)
        put(self.input / base_object_path, self.base_sidecar)
        base_offer_bytes = b'installed base source offer'
        base_initial_bytes = b'installed base initial receipt'
        base_completion_bytes = b'installed base completion receipt'
        base_inventory_bytes = b'{"schema":"herizon-installed-base-source-inventory-v1"}\n'
        base_meta = (
            ('source-offer-manifest.json', base_offer_bytes),
            ('initial-download-receipt.json', base_initial_bytes),
            ('download-completion-receipt.json', base_completion_bytes),
            ('installed-package-source-inventory.json', base_inventory_bytes),
        )
        for name, payload in base_meta:
            put(self.input / 'corresponding-source' / 'debian' / 'installed-base' / name, payload)
        self.compiled_sidecar = b'COMPILED BUILT-USING SOURCE BYTES'
        self.compiled_object_path = 'corresponding-source/debian/compiled-dependencies/objects/sha256/' + sha(self.compiled_sidecar)
        put(self.input / self.compiled_object_path, self.compiled_sidecar)
        compiled_offer_bytes = b'compiled dependency source offer'
        compiled_initial_bytes = b'compiled source initial receipt'
        compiled_completion_bytes = b'compiled source completion receipt'
        for name, payload in (
            ('source-offer-manifest.json', compiled_offer_bytes),
            ('initial-download-receipt.json', compiled_initial_bytes),
            ('download-completion-receipt.json', compiled_completion_bytes),
        ):
            put(self.input / 'corresponding-source' / 'debian' / 'compiled-dependencies' / name, payload)
        source_static = []
        for name, destination, payload in (
            ('source-offer.json', 'corresponding-source/debian/source-offer-manifest.json', b'current signed offer'),
            ('download-offer.json', 'corresponding-source/debian/source-download-offer-manifest.json', b'original downloader offer'),
            ('source-binding.json', 'corresponding-source/debian/source-index-binding.json', b'signed index binding'),
            ('equivalence.json', 'corresponding-source/debian/source-offer-payload-equivalence.json', b'payload equivalence'),
            ('tool-source.tar.gz', 'corresponding-source/tools/tool-source.tar.gz', b'publisher source archive'),
        ):
            put(self.input / destination, payload)
            source_static.append({'source_path': destination, 'destination': destination, 'bytes': len(payload), 'sha256': sha(payload), 'channel': 'SOURCE_SIDECAR', 'role': name})
        offer_sha = source_static[0]['sha256']
        binding_sha = source_static[2]['sha256']
        equivalence_sha = source_static[3]['sha256']
        entries = [
            {'source_path': 'iso-notices/debian/copyright.txt', 'destination': 'iso-notices/debian/copyright.txt', 'bytes': len(self.notice), 'sha256': sha(self.notice), 'channel': 'ISO_NOTICE', 'role': 'debian notice'},
            {'source_path': 'iso-notices/tools/licenses.zip', 'destination': 'iso-notices/tools/licenses.zip', 'bytes': len(self.zip_notice), 'sha256': sha(self.zip_notice), 'channel': 'ISO_NOTICE', 'role': 'tool notices'},
        ] + source_static
        self.manifest = {
            'schema': 'herizon-recipient-delivery-manifest-v1',
            'checked_date': '2026-10-07',
            'debian_source_offer': {
                'manifest_sha256': offer_sha,
                'binding_receipt_sha256': binding_sha,
                'payload_equivalence_receipt_sha256': equivalence_sha,
                'binding_status': 'VERIFIED_SIGNED_SOURCES_BINDING',
                'source_objects': 1,
                'planned_bytes': len(self.sidecar),
            },
            'installed_base_source_offer': {
                'manifest_sha256': sha(base_offer_bytes),
                'binding_receipt_sha256': 'a' * 64,
                'initial_download_receipt_sha256': sha(base_initial_bytes),
                'completion_receipt_sha256': sha(base_completion_bytes),
                'inventory_sha256': 'b' * 64,
                'source_objects': 1,
                'source_versions': 1,
                'planned_bytes': len(self.base_sidecar),
            },
            'compiled_dependencies_source_offer': {
                'manifest_sha256': sha(compiled_offer_bytes),
                'binding_receipt_sha256': 'c' * 64,
                'initial_download_receipt_sha256': sha(compiled_initial_bytes),
                'completion_receipt_sha256': sha(compiled_completion_bytes),
                'source_objects': 1,
                'source_versions': 1,
                'planned_bytes': len(self.compiled_sidecar),
                'status': 'VERIFIED_SIGNED_SOURCES_BINDING',
            },
            'files': entries,
        }
        self.manifest_bytes = (json.dumps(self.manifest, sort_keys=True, indent=2) + '\n').encode()
        put(self.input / 'recipient-delivery-manifest.json', self.manifest_bytes)
        self.manifest_sha = sha(self.manifest_bytes)
        self.delivery = {
            'schema': 'herizon-recipient-delivery-instructions-v1',
            'recipient_manifest_sha256': self.manifest_sha,
            'delivery_status': 'LOCAL_SOURCE_PAYLOAD_HASH_VERIFIED_PUBLIC_ACCESS_PENDING',
            'source_delivery_status': 'LOCAL_SIGNED_INDEX_BOUND_SOURCE_OBJECTS_HASH_VERIFIED_NOT_PUBLIC',
            'source_sets': [
                {
                    'id': 'app-packs', 'offer_sha256': offer_sha, 'binding_receipt_sha256': binding_sha,
                    'partial_download_receipt_sha256': partial_sha, 'completion_receipt_sha256': complete_sha,
                    'source_objects': 1, 'planned_bytes': len(self.sidecar),
                    'status': 'LOCAL_COMPLETE_HASH_VERIFIED_NOT_PUBLIC',
                },
                {
                    'id': 'installed-base', 'offer_sha256': sha(base_offer_bytes),
                    'offer_bytes': len(base_offer_bytes), 'binding_receipt_sha256': 'a' * 64,
                    'initial_download_receipt_sha256': sha(base_initial_bytes),
                    'initial_receipt_bytes': len(base_initial_bytes),
                    'completion_receipt_sha256': sha(base_completion_bytes),
                    'completion_receipt_bytes': len(base_completion_bytes),
                    'source_objects': 1, 'source_versions': 1, 'planned_bytes': len(self.base_sidecar),
                    'inventory_sha256': 'b' * 64, 'inventory_summary_sha256': sha(base_inventory_bytes),
                    'inventory_summary_bytes': len(base_inventory_bytes),
                    'status': 'LOCAL_COMPLETE_HASH_VERIFIED_NOT_PUBLIC',
                },
                {
                    'id': 'compiled-dependencies', 'offer_sha256': sha(compiled_offer_bytes),
                    'offer_bytes': len(compiled_offer_bytes), 'binding_receipt_sha256': 'c' * 64,
                    'initial_download_receipt_sha256': sha(compiled_initial_bytes),
                    'initial_receipt_bytes': len(compiled_initial_bytes),
                    'completion_receipt_sha256': sha(compiled_completion_bytes),
                    'completion_receipt_bytes': len(compiled_completion_bytes),
                    'source_objects': 1, 'source_versions': 1, 'planned_bytes': len(self.compiled_sidecar),
                    'status': 'LOCAL_COMPLETE_HASH_VERIFIED_NOT_PUBLIC',
                },
            ],
            'source_availability': {
                'local_status': 'COMPLETE_HASH_VERIFIED',
                'public_access_status': 'NOT_PUBLIC_PENDING_M20',
                'release_url': None,
                'release_url_status': 'PLANNED_PENDING_ACTIVATION',
                'offer_sha256': offer_sha,
                'binding_receipt_sha256': binding_sha,
                'offer_equivalence_receipt_sha256': equivalence_sha,
                'partial_download_receipt_sha256': partial_sha,
                'download_completion_receipt_sha256': complete_sha,
                'expected_object_count': 1,
                'expected_bytes': len(self.sidecar),
            },
            'files': [
                {'path': x['destination'], 'bytes': x['bytes'], 'sha256': x['sha256'], 'channel': x['channel'], 'role': x['role']}
                for x in entries
            ],
            'instructions': ['Local source bytes are not public recipient access.'],
        }
        self.delivery_bytes = (json.dumps(self.delivery, sort_keys=True, indent=2) + '\n').encode()
        put(self.input / 'iso-notices' / 'DELIVERY.json', self.delivery_bytes)
        receipt_entries = [dict(x, status='COPIED_AND_HASH_VERIFIED') for x in entries]
        receipt_entries.extend([
            {'destination': object_path, 'bytes': len(self.sidecar), 'sha256': sha(self.sidecar), 'status': 'COPIED_AND_HASH_VERIFIED'},
            {'destination': 'corresponding-source/debian/download-attempt-partial-receipt.json', 'bytes': len(self.partial_bytes), 'sha256': partial_sha, 'status': 'COPIED_AND_HASH_VERIFIED'},
            {'destination': 'corresponding-source/debian/download-completion-receipt.json', 'bytes': len(self.complete_bytes), 'sha256': complete_sha, 'status': 'COPIED_AND_HASH_VERIFIED'},
            {'destination': base_object_path, 'bytes': len(self.base_sidecar), 'sha256': sha(self.base_sidecar), 'status': 'COPIED_AND_HASH_VERIFIED'},
            {'destination': self.compiled_object_path, 'bytes': len(self.compiled_sidecar), 'sha256': sha(self.compiled_sidecar), 'status': 'COPIED_AND_HASH_VERIFIED'},
            {'destination': 'corresponding-source/debian/installed-base/source-offer-manifest.json', 'bytes': len(base_offer_bytes), 'sha256': sha(base_offer_bytes), 'status': 'COPIED_AND_HASH_VERIFIED'},
            {'destination': 'corresponding-source/debian/installed-base/initial-download-receipt.json', 'bytes': len(base_initial_bytes), 'sha256': sha(base_initial_bytes), 'status': 'COPIED_AND_HASH_VERIFIED'},
            {'destination': 'corresponding-source/debian/installed-base/download-completion-receipt.json', 'bytes': len(base_completion_bytes), 'sha256': sha(base_completion_bytes), 'status': 'COPIED_AND_HASH_VERIFIED'},
            {'destination': 'corresponding-source/debian/installed-base/installed-package-source-inventory.json', 'bytes': len(base_inventory_bytes), 'sha256': sha(base_inventory_bytes), 'status': 'GENERATED_FROM_PINNED_INVENTORY'},
            {'destination': 'corresponding-source/debian/compiled-dependencies/source-offer-manifest.json', 'bytes': len(compiled_offer_bytes), 'sha256': sha(compiled_offer_bytes), 'status': 'COPIED_AND_HASH_VERIFIED'},
            {'destination': 'corresponding-source/debian/compiled-dependencies/initial-download-receipt.json', 'bytes': len(compiled_initial_bytes), 'sha256': sha(compiled_initial_bytes), 'status': 'COPIED_AND_HASH_VERIFIED'},
            {'destination': 'corresponding-source/debian/compiled-dependencies/download-completion-receipt.json', 'bytes': len(compiled_completion_bytes), 'sha256': sha(compiled_completion_bytes), 'status': 'COPIED_AND_HASH_VERIFIED'},
        ])
        receipt_entries.append({'destination': 'iso-notices/DELIVERY.json', 'bytes': len(self.delivery_bytes), 'sha256': sha(self.delivery_bytes), 'status': 'GENERATED_HASH_BOUND_INSTRUCTIONS'})
        self.receipt = {
            'schema': 'herizon-recipient-delivery-receipt-v1',
            'recipient_manifest_sha256': self.manifest_sha,
            'file_count': len(receipt_entries),
            'verified_bytes': sum(x['bytes'] for x in receipt_entries),
            'source_payload_status': 'LOCAL_VERIFIED_COMPLETE',
            'source_public_access_status': 'NOT_PUBLIC_PENDING_M20',
            'source_release_url': None,
            'source_release_url_status': 'PLANNED_PENDING_ACTIVATION',
            'source_delivery_status': 'LOCAL_SIGNED_INDEX_BOUND_SOURCE_OBJECTS_HASH_VERIFIED_NOT_PUBLIC',
            'source_sets': self.delivery['source_sets'],
            'files': receipt_entries,
        }
        self.receipt_bytes = (json.dumps(self.receipt, sort_keys=True, indent=2) + '\n').encode()
        put(self.input / 'DELIVERY-RECEIPT.json', self.receipt_bytes)

    def tearDown(self):
        self.temp.cleanup()

    def require_sut(self):
        self.assertIsNotNone(module, 'install_source_notices.py is not implemented yet')
        return module

    def test_installer_module_exists(self):
        self.assertTrue(SUT.is_file(), 'install_source_notices.py is not implemented yet')

    def run_install(self):
        return self.require_sut().install_source_notices(self.input, self.output, self.manifest_sha, sha(self.receipt_bytes))

    @unittest.skipUnless(SUT.is_file(), 'implementation pending TDD RED')
    def test_copies_only_hash_verified_iso_notice_files_and_metadata(self):
        self.run_install()
        self.assertEqual((self.output / 'recipient-delivery-manifest.json').read_bytes(), self.manifest_bytes)
        self.assertEqual((self.output / 'DELIVERY-RECEIPT.json').read_bytes(), self.receipt_bytes)
        self.assertEqual((self.output / 'iso-notices' / 'debian' / 'copyright.txt').read_bytes(), self.notice)
        self.assertEqual((self.output / 'iso-notices' / 'tools' / 'licenses.zip').read_bytes(), self.zip_notice)
        self.assertEqual((self.output / 'iso-notices' / 'DELIVERY.json').read_bytes(), self.delivery_bytes)
        self.assertEqual([row['id'] for row in self.delivery['source_sets']], ['app-packs', 'installed-base', 'compiled-dependencies'])
        self.assertTrue((self.output / 'SOURCE-NOTICE-COPY-RECEIPT.json').is_file())
        self.assertFalse((self.output / 'corresponding-source').exists())
        self.assertFalse((self.output / 'iso-notices' / 'corresponding-source').exists())

    @unittest.skipUnless(SUT.is_file(), 'implementation pending TDD RED')
    def test_rejects_wrong_manifest_hash(self):
        with self.assertRaises(self.require_sut().NoticeInstallError):
            self.require_sut().install_source_notices(self.input, self.output, '0' * 64, sha(self.receipt_bytes))
        self.assertFalse(self.output.exists())

    @unittest.skipUnless(SUT.is_file(), 'implementation pending TDD RED')
    def test_rejects_wrong_receipt_hash(self):
        with self.assertRaises(self.require_sut().NoticeInstallError):
            self.require_sut().install_source_notices(self.input, self.output, self.manifest_sha, '0' * 64)
        self.assertFalse(self.output.exists())

    @unittest.skipUnless(SUT.is_file(), 'implementation pending TDD RED')
    def test_rejects_same_size_changed_notice_bytes(self):
        p = self.input / 'iso-notices' / 'debian' / 'copyright.txt'
        p.write_bytes(b'X' * len(self.notice))
        with self.assertRaises(self.require_sut().NoticeInstallError):
            self.run_install()
        self.assertFalse(self.output.exists())

    @unittest.skipUnless(SUT.is_file(), 'implementation pending TDD RED')
    def test_rejects_missing_iso_notice(self):
        (self.input / 'iso-notices' / 'debian' / 'copyright.txt').unlink()
        with self.assertRaises(self.require_sut().NoticeInstallError):
            self.run_install()
        self.assertFalse(self.output.exists())

    @unittest.skipUnless(SUT.is_file(), 'implementation pending TDD RED')
    def test_rejects_extra_iso_file(self):
        put(self.input / 'iso-notices' / 'unexpected.txt', b'unlisted')
        with self.assertRaises(self.require_sut().NoticeInstallError):
            self.run_install()
        self.assertFalse(self.output.exists())

    @unittest.skipUnless(SUT.is_file(), 'implementation pending TDD RED')
    def test_rejects_duplicate_manifest_destination(self):
        self.manifest['files'][1]['destination'] = self.manifest['files'][0]['destination']
        self.manifest_bytes = (json.dumps(self.manifest, sort_keys=True, indent=2) + '\n').encode()
        self.manifest_sha = sha(self.manifest_bytes)
        put(self.input / 'recipient-delivery-manifest.json', self.manifest_bytes)
        with self.assertRaises(self.require_sut().NoticeInstallError):
            self.run_install()
        self.assertFalse(self.output.exists())

    @unittest.skipUnless(SUT.is_file(), 'implementation pending TDD RED')
    def test_rejects_existing_output_without_touching_it(self):
        self.output.mkdir(parents=True)
        sentinel = put(self.output / 'keep.txt', b'keep')
        with self.assertRaises(self.require_sut().NoticeInstallError):
            self.run_install()
        self.assertEqual(sentinel.read_bytes(), b'keep')

    @unittest.skipUnless(SUT.is_file(), 'implementation pending TDD RED')
    def test_rejects_manifest_path_attacks(self):
        self.tearDown()
        for bad in ('../escape.txt', '/absolute.txt', 'C:/drive.txt', 'iso-notices/../escape.txt', 'iso-notices/a\\b.txt', 'iso-notices/./dot.txt'):
            with self.subTest(path=bad):
                self.setUp()
                self.manifest['files'][0]['destination'] = bad
                self.manifest_bytes = (json.dumps(self.manifest, sort_keys=True, indent=2) + '\n').encode()
                put(self.input / 'recipient-delivery-manifest.json', self.manifest_bytes)
                self.manifest_sha = sha(self.manifest_bytes)
                self.delivery['recipient_manifest_sha256'] = self.manifest_sha
                self.delivery_bytes = (json.dumps(self.delivery, sort_keys=True, indent=2) + '\n').encode()
                put(self.input / 'iso-notices' / 'DELIVERY.json', self.delivery_bytes)
                self.receipt['recipient_manifest_sha256'] = self.manifest_sha
                self.receipt_bytes = (json.dumps(self.receipt, sort_keys=True, indent=2) + '\n').encode()
                put(self.input / 'DELIVERY-RECEIPT.json', self.receipt_bytes)
                with self.assertRaises(self.require_sut().NoticeInstallError):
                    self.run_install()
                self.tearDown()

    @unittest.skipUnless(SUT.is_file(), 'implementation pending TDD RED')
    def test_rejects_public_access_claim_when_url_is_not_active(self):
        self.delivery['source_availability']['public_access_status'] = 'PUBLIC_AVAILABLE'
        self.delivery['source_availability']['release_url'] = 'https://example.invalid/source'
        self.delivery_bytes = (json.dumps(self.delivery, sort_keys=True, indent=2) + '\n').encode()
        put(self.input / 'iso-notices' / 'DELIVERY.json', self.delivery_bytes)
        entry = next(x for x in self.receipt['files'] if x['destination'] == 'iso-notices/DELIVERY.json')
        entry.update({'bytes': len(self.delivery_bytes), 'sha256': sha(self.delivery_bytes)})
        self.receipt['verified_bytes'] = sum(x['bytes'] for x in self.receipt['files'])
        self.receipt_bytes = (json.dumps(self.receipt, sort_keys=True, indent=2) + '\n').encode()
        put(self.input / 'DELIVERY-RECEIPT.json', self.receipt_bytes)
        with self.assertRaises(self.require_sut().NoticeInstallError):
            self.run_install()
        self.assertFalse(self.output.exists())

    @unittest.skipUnless(SUT.is_file(), 'implementation pending TDD RED')
    def test_rejects_conflicting_legacy_top_level_receipt_pin(self):
        self.delivery['partial_download_receipt_sha256'] = '0' * 64
        self.delivery_bytes = (json.dumps(self.delivery, sort_keys=True, indent=2) + '\n').encode()
        put(self.input / 'iso-notices' / 'DELIVERY.json', self.delivery_bytes)
        generated = next(x for x in self.receipt['files'] if x['destination'] == 'iso-notices/DELIVERY.json')
        generated.update({'bytes': len(self.delivery_bytes), 'sha256': sha(self.delivery_bytes)})
        self.receipt['verified_bytes'] = sum(x['bytes'] for x in self.receipt['files'])
        self.receipt_bytes = (json.dumps(self.receipt, sort_keys=True, indent=2) + '\n').encode()
        put(self.input / 'DELIVERY-RECEIPT.json', self.receipt_bytes)
        with self.assertRaises(self.require_sut().NoticeInstallError):
            self.run_install()
        self.assertFalse(self.output.exists())

    @unittest.skipUnless(SUT.is_file(), 'implementation pending TDD RED')
    def test_rejects_nested_app_receipt_pin_that_disagrees_with_source_set(self):
        self.delivery['source_availability']['partial_download_receipt_sha256'] = '1' * 64
        self.delivery_bytes = (json.dumps(self.delivery, sort_keys=True, indent=2) + '\n').encode()
        put(self.input / 'iso-notices' / 'DELIVERY.json', self.delivery_bytes)
        generated = next(x for x in self.receipt['files'] if x['destination'] == 'iso-notices/DELIVERY.json')
        generated.update({'bytes': len(self.delivery_bytes), 'sha256': sha(self.delivery_bytes)})
        self.receipt['verified_bytes'] = sum(x['bytes'] for x in self.receipt['files'])
        self.receipt_bytes = (json.dumps(self.receipt, sort_keys=True, indent=2) + '\n').encode()
        put(self.input / 'DELIVERY-RECEIPT.json', self.receipt_bytes)
        with self.assertRaises(self.require_sut().NoticeInstallError):
            self.run_install()
        self.assertFalse(self.output.exists())

    @unittest.skipUnless(SUT.is_file(), 'implementation pending TDD RED')
    def test_rejects_incomplete_installed_base_source_set_even_when_receipt_is_rehashed(self):
        self.delivery['source_sets'][1]['source_objects'] = 2
        self.delivery_bytes = (json.dumps(self.delivery, sort_keys=True, indent=2) + '\n').encode()
        put(self.input / 'iso-notices' / 'DELIVERY.json', self.delivery_bytes)
        generated = next(x for x in self.receipt['files'] if x['destination'] == 'iso-notices/DELIVERY.json')
        generated.update({'bytes': len(self.delivery_bytes), 'sha256': sha(self.delivery_bytes)})
        self.receipt['verified_bytes'] = sum(x['bytes'] for x in self.receipt['files'])
        self.receipt_bytes = (json.dumps(self.receipt, sort_keys=True, indent=2) + '\n').encode()
        put(self.input / 'DELIVERY-RECEIPT.json', self.receipt_bytes)
        with self.assertRaises(self.require_sut().NoticeInstallError):
            self.run_install()
        self.assertFalse(self.output.exists())

    @unittest.skipUnless(SUT.is_file(), 'implementation pending TDD RED')
    def test_rejects_incomplete_compiled_dependency_source_set_even_when_receipt_is_rehashed(self):
        self.delivery['source_sets'][2]['source_objects'] = 2
        self.delivery_bytes = (json.dumps(self.delivery, sort_keys=True, indent=2) + '\n').encode()
        put(self.input / 'iso-notices' / 'DELIVERY.json', self.delivery_bytes)
        generated = next(x for x in self.receipt['files'] if x['destination'] == 'iso-notices/DELIVERY.json')
        generated.update({'bytes': len(self.delivery_bytes), 'sha256': sha(self.delivery_bytes)})
        self.receipt['verified_bytes'] = sum(x['bytes'] for x in self.receipt['files'])
        self.receipt_bytes = (json.dumps(self.receipt, sort_keys=True, indent=2) + '\n').encode()
        put(self.input / 'DELIVERY-RECEIPT.json', self.receipt_bytes)
        with self.assertRaises(self.require_sut().NoticeInstallError):
            self.run_install()
        self.assertFalse(self.output.exists())

    @unittest.skipUnless(SUT.is_file(), 'implementation pending TDD RED')
    def test_cli_requires_image_build_guard(self):
        env = os.environ.copy()
        env.pop('HERIZON_IMAGE_BUILD', None)
        run = subprocess.run([sys.executable, str(SUT), '--input-root', str(self.input), '--output', str(self.output), '--manifest-sha256', self.manifest_sha, '--receipt-sha256', sha(self.receipt_bytes)], env=env, capture_output=True, text=True)
        self.assertNotEqual(run.returncode, 0)
        self.assertFalse(self.output.exists())

    @unittest.skipUnless(SUT.is_file(), 'implementation pending TDD RED')
    def test_symlinked_notice_is_rejected_when_platform_allows_symlinks(self):
        target = self.root / 'external.txt'
        target.write_bytes(self.notice)
        link = self.input / 'iso-notices' / 'debian' / 'copyright.txt'
        link.unlink()
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f'symlink creation unavailable on {sys.platform}: {exc}')
        with self.assertRaises(self.require_sut().NoticeInstallError):
            self.run_install()
        self.assertFalse(self.output.exists())

    @unittest.skipUnless(SUT.is_file(), 'implementation pending TDD RED')
    def test_rejects_private_key_marker_in_text_notice(self):
        p = self.input / 'iso-notices' / 'debian' / 'copyright.txt'
        p.write_bytes(b'-----BEGIN OPENSSH PRIVATE KEY-----\nredacted\n')
        entry = next(x for x in self.manifest['files'] if x['destination'] == 'iso-notices/debian/copyright.txt')
        entry.update({'bytes': p.stat().st_size, 'sha256': sha(p.read_bytes())})
        self.manifest_bytes = (json.dumps(self.manifest, sort_keys=True, indent=2) + '\n').encode()
        self.manifest_sha = sha(self.manifest_bytes)
        put(self.input / 'recipient-delivery-manifest.json', self.manifest_bytes)
        self.delivery['recipient_manifest_sha256'] = self.manifest_sha
        self.delivery['files'] = [
            {'path': x['destination'], 'bytes': x['bytes'], 'sha256': x['sha256'], 'channel': x['channel'], 'role': x['role']}
            for x in self.manifest['files']
        ]
        self.delivery_bytes = (json.dumps(self.delivery, sort_keys=True, indent=2) + '\n').encode()
        put(self.input / 'iso-notices' / 'DELIVERY.json', self.delivery_bytes)
        self.receipt['recipient_manifest_sha256'] = self.manifest_sha
        generated = next(x for x in self.receipt['files'] if x['destination'] == 'iso-notices/DELIVERY.json')
        generated.update({'bytes': len(self.delivery_bytes), 'sha256': sha(self.delivery_bytes)})
        self.receipt['files'][0].update({'bytes': p.stat().st_size, 'sha256': sha(p.read_bytes())})
        self.receipt['verified_bytes'] = sum(x['bytes'] for x in self.receipt['files'])
        self.receipt_bytes = (json.dumps(self.receipt, sort_keys=True, indent=2) + '\n').encode()
        put(self.input / 'DELIVERY-RECEIPT.json', self.receipt_bytes)
        with self.assertRaises(self.require_sut().NoticeInstallError):
            self.run_install()
        self.assertFalse(self.output.exists())

if __name__ == '__main__':
    unittest.main(verbosity=2)
