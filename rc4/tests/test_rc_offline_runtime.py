"""Synthetic App Pack verification; no apt, elevation, network, or real cache."""
from contextlib import ExitStack, nullcontext
from copy import deepcopy
import hashlib
import json
import os
import stat
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from li import app_packs, rc_offline


class OfflineRuntime(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base=Path(temporary.name)
        self.cache=self.base/'cache'
        self.pack=self.cache/'development'
        self.pack.mkdir(parents=True)

    def test_exact_package_version_and_architecture_do_not_pick_siblings(self):
        target=self.pack/'git_1%3a2.0_amd64.deb'
        target.write_bytes(b'pinned synthetic package')
        (self.pack/'git-man_1%3a2.0_all.deb').write_bytes(b'sibling')
        (self.pack/'git_1%3a1.9_amd64.deb').write_bytes(b'old version')
        self.assertEqual(target,app_packs._find_deb(self.pack,'git',version='1:2.0',host_architecture='amd64'))
        manifest={'git':{'sha256':hashlib.sha256(target.read_bytes()).hexdigest(),'architecture':'amd64'}}
        (self.cache/'artifact-manifest.json').write_text(json.dumps(manifest))
        result=app_packs._verify_composed_closure(composed={'git':('development','1:2.0')},
            catalog={'entries':[{'name':'git','pack':'development'}]},cache_root=self.cache,
            host_architecture='amd64',manifest_present=True)
        self.assertEqual(['git'],result['verified_packages'])
        self.assertEqual([],result['corrupt'])
        (self.cache/'artifact-manifest.json').write_text('{}')
        result=app_packs._verify_composed_closure(composed={'git':('development','1:2.0')},
            catalog={'entries':[{'name':'git','pack':'development'}]},cache_root=self.cache,
            host_architecture='amd64',manifest_present=True)
        self.assertEqual(['git'],result['corrupt'])

    def test_cache_aliases_use_installed_offline_boundary(self):
        alias=self.cache/'unused'/'..'
        with patch.object(app_packs,'DEFAULT_CACHE',self.cache), patch.object(rc_offline,'CACHE',self.cache):
            self.assertTrue(app_packs._is_default_cache(alias))
            command=app_packs.managed_apt_command(cache_root=alias,tokens=['git=1:2.0'])
            self.assertIn('--no-remove',command)
            self.assertIn('Dir::Cache::archives='+str(self.pack)+'/',command)
            self.assertIn('Dir::State::lists='+str(rc_offline.SNAPSHOT)+'/lists/',command)
            try:
                linked=self.base/'alias'
                linked.symlink_to(self.cache,target_is_directory=True)
            except OSError:
                linked=None
            if linked is not None:
                self.assertTrue(app_packs._is_default_cache(linked))
                self.assertIn('Dir::Cache::archives='+str(self.pack)+'/',
                              app_packs.managed_apt_command(cache_root=linked,tokens=['git=1:2.0']))

    def test_custom_cache_commands_remain_offline_no_remove_and_versioned(self):
        command=app_packs.managed_apt_command(cache_root=self.cache,tokens=['git=1:2.0'])
        self.assertIn('--no-download',command)
        self.assertIn('--no-remove',command)
        self.assertIn('Dir::Cache::archives='+str(self.pack)+'/',command)
        with self.assertRaises(ValueError):
            app_packs.managed_apt_command(cache_root=self.cache,tokens=['git'])

    def test_install_paths_honor_alias_and_composition_consent(self):
        (self.pack/'git_2.0_amd64.deb').write_bytes(b'synthetic')
        alias=self.cache/'unused'/'..'
        catalog={'packs':{'core':{},'development':{}},
                 'entries':[{'name':'git','pack':'development','core':False}]}
        (self.cache/'app-pack-versions.tsv').write_bytes(b'pack\tpackage\tversion\ndevelopment\tgit\t2.0\n')
        plan={'install_allowed':True,'partial':False,'refusals':[],
              'contributing_packs':['development'],
              'debian':{'tokens_by_pack':{'development':['git=2.0']}},
              'managed':{'tokens_by_pack':{},'packages':[]},
              'installable_offline':['git'],'applications':[],
              'dependencies':[],'unresolved_selection':[],'delivery':{}}
        runner=MagicMock(return_value=SimpleNamespace(returncode=0))
        with patch.object(app_packs,'DEFAULT_CACHE',self.cache), \
             patch.object(rc_offline,'CACHE',self.cache), \
             patch.object(rc_offline,'check') as check, \
             patch.object(app_packs,'_service_policy_guard',return_value=nullcontext(None)), \
             patch.object(app_packs,'_service_policy_transaction_in_force',return_value=True), \
             patch.object(app_packs.desktop_service_policy,'apply_post_apt_desktop_default',return_value={}), \
             patch.object(app_packs,'plan_composition',return_value=plan):
            app_packs.install_pack('development',catalog=catalog,cache_root=alias,
                                   runner=runner)
            for consent in (False,None,0,1,'no'):
                with self.subTest(consent=consent), self.assertRaises(ValueError):
                    app_packs.install_composition('capability','sample',cache_root=alias,
                                                  runner=runner,user_confirmed=consent)
            self.assertEqual(1,runner.call_count)
            app_packs.install_composition('capability','sample',cache_root=alias,
                                          runner=runner,user_confirmed=True)
            self.assertEqual(2,runner.call_count)
            self.assertEqual(2,check.call_count)
            for call in runner.call_args_list:
                command=call.args[0]
                self.assertIn('--no-remove',command)
                self.assertIn('Dir::Cache::archives='+str(self.pack)+'/',command)
                self.assertIn('Dir::State::lists='+str(rc_offline.SNAPSHOT)+'/lists/',command)

    def test_default_plan_refuses_damaged_snapshot_before_confirmation(self):
        (self.pack/'git_2.0_amd64.deb').write_bytes(b'synthetic')
        resolution={'debian':{'offline_packages':['git'],'build_prerequisite':[]},
                    'managed':{'records':[],'tokens_by_pack':{}},
                    'sources':{'verification_required':[],'reference_only':[],
                               'download_only':[],'optional_online_signed':[]},
                    'refusals':[]}
        resolver=SimpleNamespace(resolve=lambda *_args,**_kwargs:resolution)
        sources=SimpleNamespace(Resolver=lambda *_args,**_kwargs:resolver)
        catalog={'packs':{'core':{},'development':{}},
                 'entries':[{'name':'git','pack':'development','core':False}]}
        alias=self.cache/'unused'/'..'
        (self.cache/'app-pack-versions.tsv').write_bytes(b'pack\tpackage\tversion\ndevelopment\tgit\t2.0\n')
        with patch.object(app_packs,'DEFAULT_CACHE',self.cache), \
             patch.object(app_packs,'_import_app_pack_sources',return_value=sources), \
             patch.object(app_packs,'_validated_extensions',return_value=None), \
             patch.object(rc_offline,'check',side_effect=ValueError('synthetic corruption')) as check:
            plan=app_packs.plan_composition('capability','synthetic',catalog=catalog,lock={},
                 cache_root=alias,host_architecture='amd64')
        self.assertFalse(plan['install_allowed'])
        self.assertIn('offline snapshot failed verification',' '.join(plan['refusals']))
        check.assert_called_once_with({'development'},managed=False)
        self.assertTrue(plan['consent_required'])

    def test_required_and_missing_packages_refuse_before_install(self):
        catalog={'packs':{'core':{},'development':{}},
                 'entries':[{'name':'git','pack':'development','core':False}]}
        versions={('development','git'):'2.0'}
        for missing,unresolved in ((False,True),(True,False)):
            with self.subTest(missing=missing,unresolved=unresolved):
                deb=self.pack/'git_2.0_amd64.deb'
                if missing:
                    deb.unlink(missing_ok=True)
                else:
                    deb.write_bytes(b'synthetic')
                resolution={'debian':{'offline_packages':['git'],
                                      'build_prerequisite':[{'id':'needs-build'}] if unresolved else []},
                            'managed':{'records':[],'tokens_by_pack':{}},
                            'sources':{'verification_required':[{'id':'needs-review'}] if unresolved else [],
                                       'reference_only':[],'download_only':[],
                                       'optional_online_signed':[]},'refusals':[]}
                resolver=SimpleNamespace(resolve=lambda *_args,**_kwargs:deepcopy(resolution))
                sources=SimpleNamespace(Resolver=lambda *_args,**_kwargs:resolver)
                runner=MagicMock()
                with patch.object(app_packs,'_import_app_pack_sources',return_value=sources), \
                     patch.object(app_packs,'_validated_extensions',return_value=None):
                    options=dict(catalog=catalog,lock={},cache_root=self.cache,versions=versions,
                                 host_architecture='amd64')
                    plan=app_packs.plan_composition('capability','sample',**options)
                    self.assertFalse(plan['install_allowed'])
                    self.assertIn('no verified install closure' if unresolved else 'offline cache is incomplete',
                                  ' '.join(plan['refusals']))
                    with self.assertRaises(ValueError):
                        app_packs.install_composition('capability','sample',runner=runner,**options)
                    with self.assertRaises(FileNotFoundError):
                        app_packs.install_composition('capability','sample',runner=runner,
                                                      user_confirmed=True,**options)
                runner.assert_not_called()

    def test_managed_only_install_checks_development_and_fixed_command(self):
        plan={'install_allowed':True,'partial':False,'refusals':[],'contributing_packs':[],
              'debian':{'tokens_by_pack':{}},
              'managed':{'tokens_by_pack':{'development':['editor=1.0']},'packages':['editor']},
              'installable_offline':[],'applications':[],'dependencies':[],
              'unresolved_selection':[],'delivery':{}}
        runner=MagicMock(return_value=SimpleNamespace(returncode=0))
        with patch.object(app_packs,'DEFAULT_CACHE',self.cache), \
             patch.object(rc_offline,'CACHE',self.cache), \
             patch.object(rc_offline,'check') as check, \
             patch.object(rc_offline,'command',wraps=rc_offline.command) as command, \
             patch.object(app_packs,'plan_composition',return_value=plan), \
             patch.object(app_packs,'_service_policy_guard',return_value=nullcontext(None)), \
             patch.object(app_packs,'_service_policy_transaction_in_force',return_value=True), \
             patch.object(app_packs.desktop_service_policy,'apply_post_apt_desktop_default',return_value={}):
            app_packs.install_composition('capability','sample',cache_root=self.cache,
                                          runner=runner,user_confirmed=True)
            check.assert_called_once_with(set(),managed=True)
            command.assert_called_once_with(self.pack,['editor=1.0'])
            argv=runner.call_args.args[0]
            self.assertIn('--no-remove',argv)
            self.assertIn('--no-download',argv)
            self.assertIn('Dir::Cache::archives='+str(self.pack)+'/',argv)

    def test_managed_only_plan_refuses_missing_snapshot_before_consent(self):
        resolution={'debian':{'offline_packages':[],'build_prerequisite':[]},
                    'managed':{'records':[{'package':'editor','pack':'development','version':'1.0'}],
                               'tokens_by_pack':{'development':['editor=1.0']}},
                    'sources':{'verification_required':[],'reference_only':[],
                               'download_only':[],'optional_online_signed':[]},'refusals':[]}
        resolver=SimpleNamespace(resolve=lambda *_args,**_kwargs:deepcopy(resolution))
        sources=SimpleNamespace(Resolver=lambda *_args,**_kwargs:resolver)
        with patch.object(app_packs,'DEFAULT_CACHE',self.cache), \
             patch.object(app_packs,'_import_app_pack_sources',return_value=sources), \
             patch.object(app_packs,'_validated_extensions',return_value={'by_app':{},'by_package':{}}), \
             patch.object(rc_offline,'check',side_effect=ValueError('synthetic missing dependency')) as check:
            plan=app_packs.plan_composition('capability','sample',catalog={'entries':[]},lock={},
                                            cache_root=self.cache,versions={})
            check.assert_called_once_with(set(),managed=True)
            self.assertFalse(plan['install_allowed'])
            self.assertTrue(plan['consent_required'])
            self.assertIn('offline snapshot failed verification',' '.join(plan['refusals']))

    def test_managed_check_requires_development_dependency_archives(self):
        snapshot=self.base/'snapshot'
        snapshot.mkdir()
        source=snapshot/'offline.sources'; source.write_bytes(b'source')
        table=self.cache/'app-pack-versions.tsv'; table.write_bytes(b'table')
        dependency=self.pack/'libc6_1.0_amd64.deb'; dependency.write_bytes(b'dependency')
        extension=self.pack/'editor_1.0_amd64.deb'; extension.write_bytes(b'extension')
        sha=lambda value:hashlib.sha256(value).hexdigest()
        data={'schema':1,'sources':sha(b'source'),'table':sha(b'table'),'lists':{},
              'packs':{'development':{dependency.name:sha(b'dependency')}},
              'extensions':{extension.name:sha(b'extension')}}
        (snapshot/'inventory.json').write_bytes(json.dumps(data).encode())
        def synthetic_file(directory,name,digest):
            content=(directory/name).read_bytes()
            if digest is not None and sha(content)!=digest:raise ValueError('synthetic checksum mismatch')
            return content
        with patch.object(rc_offline,'SNAPSHOT',snapshot), patch.object(rc_offline,'CACHE',self.cache), \
             patch.object(rc_offline,'_file',side_effect=synthetic_file):
            rc_offline.check(set(),managed=True)
            dependency.write_bytes(b'corrupt')
            with self.assertRaises(ValueError):rc_offline.check(set(),managed=True)
            dependency.unlink()
            with self.assertRaises(FileNotFoundError):rc_offline.check(set(),managed=True)
            data['packs'].clear()
            (snapshot/'inventory.json').write_bytes(json.dumps(data).encode())
            with self.assertRaises(ValueError):rc_offline.check(set(),managed=True)

    def test_pinned_signature_verification_and_gnu_separator(self):
        dist=self.cache/'dists/trixie-herizon'
        dist.mkdir(parents=True)
        index=b'Package: synthetic\n'
        digest=hashlib.sha256(index).hexdigest()
        release=('Origin: Herizon\nSHA256:\n '+digest+' '+str(len(index))+
                 ' development/binary-amd64/Packages\n').encode()
        (dist/'Release').write_bytes(release)
        (dist/'InRelease').write_bytes(b'synthetic signed envelope')
        ring=self.base/'keyring.gpg'
        ring.write_bytes(b'synthetic trusted keyring')
        ring_sha=hashlib.sha256(ring.read_bytes()).hexdigest()
        repository={'release_unsigned':False,'keyring_sha256':ring_sha,
                    'release':{'path':'dists/trixie-herizon/Release','bytes':len(release),
                               'sha256':hashlib.sha256(release).hexdigest()},
                    'indices':[{'path':'dists/trixie-herizon/development/binary-amd64/Packages',
                                'bytes':len(index),'sha256':digest}]}
        signer=app_packs.MANAGED_SIGNER.encode()
        success=SimpleNamespace(returncode=0,stdout=release+b'\n',stderr=b'[GNUPG:] VALIDSIG '+signer+b' 2027\n')
        with patch.object(app_packs,'MANAGED_KEYRING_PATH',str(ring)), \
             patch.object(app_packs,'MANAGED_KEYRING_SHA256',ring_sha), \
             patch.object(app_packs,'_stat_mode',return_value=0o644), \
             patch.object(app_packs,'_stat_uid',return_value=0) as uid, \
             patch.object(app_packs.subprocess,'run',return_value=success) as verify:
            self.assertEqual([],app_packs._managed_signature_findings(root=self.cache,
                                               suite='trixie-herizon',repository=repository))
            verify.assert_called_once()
            uid.return_value=1000
            self.assertTrue(app_packs._managed_signature_findings(root=self.cache,
                                              suite='trixie-herizon',repository=repository))
            verify.assert_called_once()
            uid.return_value=0
            self.assertEqual('/usr/bin/gpgv',verify.call_args.args[0][0])
            self.assertEqual(['--',str(dist/'InRelease')],verify.call_args.args[0][-2:])
            verify.return_value=SimpleNamespace(returncode=1,stdout=release,stderr=b'')
            self.assertTrue(app_packs._managed_signature_findings(root=self.cache,
                                              suite='trixie-herizon',repository=repository))
            verify.return_value=SimpleNamespace(returncode=0,stdout=release,stderr=b'[GNUPG:] VALIDSIG OTHER 2027\n')
            self.assertTrue(app_packs._managed_signature_findings(root=self.cache,
                                              suite='trixie-herizon',repository=repository))
            verify.return_value=SimpleNamespace(returncode=0,stdout=release+b'wrong',stderr=success.stderr)
            self.assertTrue(app_packs._managed_signature_findings(root=self.cache,
                                              suite='trixie-herizon',repository=repository))
            repository['release_unsigned']=None
            self.assertTrue(app_packs._managed_signature_findings(root=self.cache,
                                              suite='trixie-herizon',repository=repository))
            repository['release_unsigned']=False
            repository['indices'][0]['sha256']='0'*64
            verify.return_value=success
            self.assertTrue(app_packs._managed_signature_findings(root=self.cache,
                                              suite='trixie-herizon',repository=repository))

    def test_signed_sha256_table_has_one_exact_terminated_section(self):
        dist=self.cache/'dists/trixie-herizon'
        dist.mkdir(parents=True)
        (dist/'InRelease').write_bytes(b'synthetic envelope')
        ring=self.base/'keyring.gpg'; ring.write_bytes(b'synthetic key')
        ring_sha=hashlib.sha256(ring.read_bytes()).hexdigest()
        paths=('development/binary-amd64/Packages','development/binary-amd64/Packages.gz')
        digests=(hashlib.sha256(b'index').hexdigest(),hashlib.sha256(b'gz index').hexdigest())
        rows=[f' {digest} {length} {path}\n'.encode() for digest,length,path in
              zip(digests,(5,8),paths)]
        index_specs=[{'path':'dists/trixie-herizon/'+path,'bytes':length,'sha256':digest}
                     for digest,length,path in zip(digests,(5,8),paths)]
        header=b'Origin: Herizon\nSHA256:\n'
        other=b'SHA512:\n '+b'1'*128+b' 5 development/binary-amd64/Packages\n'
        cases=[(header+rows[0]+rows[1]+other,index_specs,True),
               (header+rows[0]+rows[1]+other+b'SHA256:\n'+rows[0],index_specs,False),
               (header+rows[0]+b'\n'+rows[1],index_specs,False),
               (header+rows[0]+b'  \t\n'+rows[1],index_specs,False),
               (header+rows[0]+rows[1],index_specs[:1],False),
               (header+rows[0],index_specs,False),
               (b'Origin: Herizon\n',index_specs,False)]
        with patch.object(app_packs,'MANAGED_KEYRING_PATH',str(ring)), \
             patch.object(app_packs,'MANAGED_KEYRING_SHA256',ring_sha), \
             patch.object(app_packs,'_stat_mode',return_value=0o644), \
             patch.object(app_packs,'_stat_uid',return_value=0), \
             patch.object(app_packs.subprocess,'run') as verify:
            for release,indices,expected in cases:
                with self.subTest(release=release,indices=len(indices)):
                    (dist/'Release').write_bytes(release)
                    repository={'release_unsigned':False,'keyring_sha256':ring_sha,
                                'release':{'path':'dists/trixie-herizon/Release','bytes':len(release),
                                           'sha256':hashlib.sha256(release).hexdigest()},'indices':indices}
                    verify.return_value=SimpleNamespace(returncode=0,stdout=release+b'\n',
                        stderr=b'[GNUPG:] VALIDSIG '+app_packs.MANAGED_SIGNER.encode()+b' 2027\n')
                    findings=app_packs._managed_signature_findings(root=self.cache,
                                            suite='trixie-herizon',repository=repository)
                    self.assertEqual(expected,not findings)
            self.assertEqual(len(cases),verify.call_count)
    def test_digest_cache_invalidates_on_file_change(self):
        path=self.pack/'git_2.0_amd64.deb'
        path.write_bytes(b'first')
        rc_offline._DIGESTS.clear()
        first=rc_offline.file_sha256(path)
        self.assertFalse(rc_offline._DIGESTS)  # An arbitrary user file cannot populate the cache.
        with path.open('rb') as stream:
            self.assertEqual(first,rc_offline._digest_stream(stream,os.fstat(stream.fileno()),remember=True))
        if path.stat().st_ino:
            with patch.object(rc_offline.hashlib,'sha256',side_effect=AssertionError('unexpected rehash')):
                self.assertEqual(first,rc_offline.file_sha256(path))
        path.write_bytes(b'second synthetic payload')
        self.assertNotEqual(first,rc_offline.file_sha256(path))

    def test_snapshot_file_rejects_bad_digest_links_and_writable_modes(self):
        artifact=self.pack/'dependency_1.0_amd64.deb'
        artifact.write_bytes(b'synthetic dependency')
        digest=hashlib.sha256(b'synthetic dependency').hexdigest()
        original_fstat=os.fstat
        mode=[stat.S_IFREG|0o644]
        class OwnedStat:
            def __init__(self,real):self.real=real
            def __getattr__(self,name):
                if name=='st_uid':return 0
                if name=='st_mode':return mode[0]
                return getattr(self.real,name)
        directory=SimpleNamespace(st_uid=0,st_mode=stat.S_IFDIR|0o755)
        with ExitStack() as stack:
            for flag in ('O_NOFOLLOW','O_NONBLOCK'):
                stack.enter_context(patch.object(os,flag,getattr(os,flag,0),create=True))
            stack.enter_context(patch.object(Path,'stat',return_value=directory))
            stack.enter_context(patch.object(os,'fstat',side_effect=lambda fd:OwnedStat(original_fstat(fd))))
            rc_offline._DIGESTS.clear()
            rc_offline._file(self.pack,artifact.name,digest)
            with self.assertRaises(ValueError):rc_offline._file(self.pack,artifact.name,'0'*64)
            mode[0]=stat.S_IFREG|0o664
            with self.assertRaises(PermissionError):rc_offline._file(self.pack,artifact.name,digest)
            mode[0]=stat.S_IFREG|0o644
            directory.st_mode=stat.S_IFDIR|0o775
            with self.assertRaises(PermissionError):rc_offline._file(self.pack,artifact.name,digest)
            directory.st_mode=stat.S_IFDIR|0o755
            with patch.object(Path,'resolve',return_value=self.base/'different'):
                with self.assertRaises(ValueError):rc_offline._file(self.pack,artifact.name,digest)


if __name__=='__main__':unittest.main()
