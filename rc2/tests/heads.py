import subprocess,sys,json
p=subprocess.Popen([sys.executable,'-u','-m','li.os_head_worker','--state','/tmp/lab','--registry','/opt/herizon/models/registry.json','--route-head','/opt/herizon/controller/route-head/manifest.json'],stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True)
try:
 for i,t in enumerate(['What is my CPU usage?','Explain permission denied','How do I install Firefox?','List the files in the Downloads folder','Write a note to a friend']):
  p.stdin.write(json.dumps(dict(request_id=str(i),operation='analyze',query=t))+'\n');p.stdin.flush()
  d=json.loads(p.stdout.readline())['result'];labels={k:v.get('label') for k,v in d.get('predictions',{}).items()};print(t,d.get('state'),labels,flush=True)
  assert len(labels)==13 and not d.get('authority_granted')
finally:p.stdin.close();p.wait(timeout=15)
