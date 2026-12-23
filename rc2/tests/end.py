from baseline import *
turns=['hi','gow are you?','what can you do?','make a short python script.. save to desktop.','suprise me 300 line script.','im not sure what to say','nice to meet you.','/goal suprise me with a 300 line python script saved on desktop.','explain nice','/explain nice']
if __name__=='__main__':
 (Path.home()/'Desktop').mkdir(exist_ok=True)
 p=start()
 try:
  for i,t in enumerate(turns):
   starttime=time.monotonic()
   chunks=[]
   result=c.request(t,on_delta=chunks.append)
   print(json.dumps(dict(turn=i,query=t,ms=int(1000*(time.monotonic()-starttime)),result=result,raw=''.join(chunks)),default=str),flush=True)
   if i==7 and result.get('project_id'):
    review=c.request('/run '+result['project_id'])
    saved=c.finish_project(review['confirm_project'],True)
    print('SAVE',saved,flush=True)
    if saved.get('saved_path'):print(Path(saved['saved_path']).read_text(),flush=True)
  for f in Path.home().rglob('draft.txt'):print(f, f.read_text()[:12000])
 finally: stop(p)
