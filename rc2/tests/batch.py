import json,os,time,resource,hashlib,tempfile
from pathlib import Path
from unittest.mock import patch
from baseline import c,start,stop
from li import rc_project,rc_artifact

home=Path.home();cfg=home/'.config';cfg.mkdir(exist_ok=True)
desktop=home/'Escritorio de prueba';desktop.mkdir(exist_ok=True)
config=cfg/'user-dirs.dirs'
def set_desktop(path):config.write_text('XDG_DESKTOP_DIR="'+str(path)+'"\n')
set_desktop(desktop)
def log(label, **kw): print(json.dumps(dict(label=label,**kw),default=str),flush=True)
def report(r): return {k:r.get(k) for k in ('answer','project_id','saved_path','sha256','diagnostics','request_state') if k in r}
def usage(pid):
 try:
  v=Path(f'/proc/{pid}/status').read_text().splitlines();return {x.split(':')[0]:x.split(':',1)[1].strip() for x in v if x.startswith(('VmHWM:','VmRSS:'))}
 except OSError:return {}
def fixture(*a,**kw):
 key='word_counter';code=rc_artifact._SOURCES[key]
 return {'filename':key+'.py','code':code,'description':'Test-only audited template fixture','diagnostics':{'fixture':True,'model_status':'fixture','provenance':'fixture'}}
def stage_fixture():
 if os.environ.get('REAL_FAILURES'): return rc_project.stage(c,'make a word counter python script')
 with patch.object(rc_artifact,'generate',fixture): return rc_project.stage(c,'fixture')
def clean():
 p=desktop/'word_counter.py'
 if p.exists():p.unlink()
def run_failure(label,fn):
 try:log(label.replace('fixture_', 'real_') if os.environ.get('REAL_FAILURES') and label in ('fixture_missing_desktop','fixture_existing','fixture_desktop_changed','fixture_permission_denied','fixture_cancelled_commit','fixture_commit_readback') else label,result=fn())
 except Exception as e:log(label,error=repr(e))

requests=['make a short python script and save to desktop','surprise me with a 300 line Python script','create a useful word counter for text','make a temperature converter in python','make a multiplication quiz','make a task list report for me','choose a fun script yourself','make a distance converter','build an offline text analysis utility','make a task planner with CSV export']
p=start()
c._stream.callback=None
try:
 for i,q in enumerate([] if os.environ.get('REAL_FAILURES') else requests):
  before=time.monotonic()
  try:
   r=c.request(q); data=report(r); saved=None
   if r.get('project_id'):
    pending=c.request('/run '+r['project_id']);key=pending.get('confirm_project')
    if key:
     sr=c.finish_project(key,True);saved=report(sr)
     if sr.get('saved_path'):
      f=Path(sr['saved_path']); saved['disk_sha256']=hashlib.sha256(f.read_bytes()).hexdigest();saved['size']=f.stat().st_size;f.unlink()
   log('real_request',number=i+1,request=q,elapsed_seconds=round(time.monotonic()-before,3),result=data,save=saved,service_memory=usage(p.pid),tester_peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
  except Exception as e:log('real_request',number=i+1,request=q,elapsed_seconds=round(time.monotonic()-before,3),error=repr(e))
 clean()
 def missing():
  set_desktop(home/'missing location');r=stage_fixture();set_desktop(desktop);return report(r)
 run_failure('fixture_missing_desktop',missing)
 def existing():
  target=desktop/'word_counter.py';target.write_text('ORIGINAL');r=stage_fixture();unchanged=target.read_text()=='ORIGINAL';target.unlink();return {'result':report(r),'unchanged':unchanged}
 run_failure('fixture_existing',existing)
 def changed():
  r=stage_fixture();key=r.get('project_id');other=home/'Autre bureau';other.mkdir(exist_ok=True);set_desktop(other);x=rc_project.commit(c,key);set_desktop(desktop);return report(x)
 run_failure('fixture_desktop_changed',changed)
 def permission():
  r=stage_fixture();key=r.get('project_id');os.chmod(desktop,0o500)
  try:return report(rc_project.commit(c,key))
  finally:os.chmod(desktop,0o700)
 run_failure('fixture_permission_denied',permission)
 def cancel():
  r=stage_fixture();key=r.get('project_id');c._stop_goal.set()
  try:return report(rc_project.commit(c,key))
  finally:c._stop_goal.clear()
 run_failure('fixture_cancelled_commit',cancel)
 def invalid_code():
  bad=lambda *args,**kwargs:{'filename':'safe.py','code':'import os\nos.system("id")','description':'unsafe','diagnostics':{}}
  with patch.object(rc_artifact,'generate',bad):return report(rc_project.stage(c,'fixture'))
 run_failure('fixture_untrusted_code',invalid_code)
 def invalid_filename():
  bad=lambda *args,**kwargs:dict(fixture(),filename='../escape.py')
  with patch.object(rc_artifact,'generate',bad):return report(rc_project.stage(c,'fixture'))
 run_failure('fixture_invalid_filename',invalid_filename)
 def malformed_model():
  with patch.object(rc_artifact,'_test',return_value='TEST STUB: no sandbox'):
   r=rc_artifact.generate('surprise me',lambda p:'```python\nprint(42)\n```',lambda:False)
  return {'filename':r['filename'],'model_status':r['diagnostics']['model_status'],'provenance':r['diagnostics']['provenance']}
 run_failure('fixture_malformed_model',malformed_model)
 def valid_fixture_commit():
  r=stage_fixture();saved=rc_project.commit(c,r.get('project_id'));f=Path(saved['saved_path']);b=f.read_bytes();out={'result':report(saved),'readback_sha256':hashlib.sha256(b).hexdigest(),'size':len(b),'localized_desktop':str(f.parent)};f.unlink();return out
 run_failure('fixture_commit_readback',valid_fixture_commit)
finally: stop(p)
