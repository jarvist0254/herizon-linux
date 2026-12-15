import hashlib, json, pathlib, re, sys
root=pathlib.Path('/tmp/herizon-verify/rootfs')
expected=pathlib.Path('/expected')
qual=json.loads(pathlib.Path('/qual-run-metadata.json').read_text())
checks={}; details={}
def check(name, ok, detail): checks[name]=bool(ok); details[name]=detail
manifest=json.loads((root/'opt/herizon/source-inputs.json').read_text())
files=manifest['files']; bad=[]
for x in files:
    p=root/'opt/herizon'/x['path']
    sp=pathlib.Path('/source')/x['path']
    if not p.is_file() or p.stat().st_size!=x['bytes'] or hashlib.sha256(p.read_bytes()).hexdigest()!=x['sha256'] or not sp.is_file() or hashlib.sha256(sp.read_bytes()).hexdigest()!=x['sha256']:
        bad.append(x['path'])
check('source_205_hashes',len(files)==205 and not bad,{'count':len(files),'bad':bad[:20]})
for name in ['model-registry.json','controller-registry.json','app-catalog.json']:
    a=(root/'opt/herizon'/{'model-registry.json':'models/registry.json','controller-registry.json':'controller/controller.json','app-catalog.json':'app-packs/catalog.json'}[name])
    b=expected/name
    check('embedded_'+name,a.is_file() and b.is_file() and hashlib.sha256(a.read_bytes()).digest()==hashlib.sha256(b.read_bytes()).digest(),{})
mr=json.loads((root/'opt/herizon/models/registry.json').read_text())
mbad=[]
for comp,data in mr['components'].items():
  for rel,h in data['files'].items():
    p=root/'opt/herizon/models'/data['path']/rel
    if not p.is_file() or hashlib.sha256(p.read_bytes()).hexdigest()!=h: mbad.append(str(p))
for rel,h in mr['notice_files'].items():
  p=root/'opt/herizon/models'/rel
  if not p.is_file() or hashlib.sha256(p.read_bytes()).hexdigest()!=h: mbad.append(str(p))
check('model_components_and_notices',not mbad,{'bad':mbad})
cr=json.loads((root/'opt/herizon/controller/controller.json').read_text())
model=root/'opt/herizon/controller'/cr['file']
route=root/'opt/herizon/controller/route-head'
check('controller_gguf',model.is_file() and hashlib.sha256(model.read_bytes()).hexdigest()==cr['sha256'],{'exists':model.is_file(),'bytes':model.stat().st_size if model.exists() else None})
rman=route/'manifest.json'; rdat=json.loads(rman.read_text()) if rman.exists() else {}; rweights=route/rdat.get('weight_file','')
check('route_head_manifest',rman.is_file() and hashlib.sha256(rman.read_bytes()).hexdigest()==cr['route_head_manifest_sha256'],{})
check('route_head_weights',rweights.is_file() and hashlib.sha256(rweights.read_bytes()).hexdigest()==rdat.get('weight_sha256'),{'bytes':rweights.stat().st_size if rweights.exists() else None})
check('encoder_binding',rdat.get('encoder_sha256')=='1c44a315c664af65bd6070a0413186f81b84f9fec01f85e04c375850541143eb',rdat.get('encoder_sha256'))
qhash=qual.get('source_sha256',{})
qbad=[]
for rel,h in qhash.items():
  p=root/'opt/herizon'/rel
  if not p.is_file() or hashlib.sha256(p.read_bytes()).hexdigest()!=h:qbad.append(rel)
check('qualification_7_source_hashes',len(qhash)==7 and not qbad,{'count':len(qhash),'bad':qbad})
cat=json.loads((root/'opt/herizon/app-packs/catalog.json').read_text())
packs=cat.get('packs',{})
cache=pathlib.Path('/tmp/herizon-verify/cache-list.txt').read_text(errors='replace')
opt=sorted(k for k in packs if k!='core')
cache_presence={k:bool(re.search(r'/var/cache/herizon/app-packs/'+re.escape(k)+r'/',cache)) for k in opt}
check('nine_optional_pack_cache_dirs',len(opt)==9 and all(cache_presence.values()),cache_presence)
status=(root/'var/lib/dpkg/status').read_text(errors='replace')
installed=set(re.findall(r'(?ms)^Package: (.+?)\n.*?^Status: install ok installed$',status))
need=['lightdm','lightdm-gtk-greeter','python3-pyside6.qtwidgets','qt6-qpa-plugins']
check('desktop_packages',all(x in installed for x in need),{'installed':{x:x in installed for x in need}})
core=[x['name'] for x in cat.get('entries',[]) if x.get('core')]
check('core_catalog_30_installed',len(core)==30 and all(x in installed for x in core),{'count':len(core),'missing':[x for x in core if x not in installed]})
ui={
'lightdm_config':root/'etc/lightdm/lightdm.conf.d/50-herizon.conf',
'autostart':root/'home/herizon/.config/autostart/herizon-chat.desktop',
'app_pack_launcher':root/'usr/share/applications/herizon-app-packs.desktop',
'acceptance_unit':root/'etc/systemd/system/multi-user.target.wants/herizon-acceptance.service',
'cpu_llama_lib':root/'opt/herizon/llama/libggml-cpu-x64.so'
}
check('ui_entrypoints_and_cpu_library',all(p.exists() for p in ui.values()),{k:p.exists() for k,p in ui.items()})
# Targeted archive listing confirms optional cache content without extracting packages.
debs=sum(1 for line in cache.splitlines() if line.endswith('.deb'))
check('optional_cache_deb_files',debs>0,{'deb_entries':debs})
check('build_roots_not_duplicate','/source/' not in cache and '/workspace/' not in cache and '/output/' not in cache,{'checked':'squashfs application-cache listing only'})
result={'checks':checks,'details':details,'passed':sum(checks.values()),'total':len(checks)}
pathlib.Path('/out/payload-verification.json').write_text(json.dumps(result,indent=2)+'\n')
print(json.dumps(result,indent=2))
sys.exit(0 if all(checks.values()) else 2)

