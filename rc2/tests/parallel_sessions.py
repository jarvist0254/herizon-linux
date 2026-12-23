from baseline import *
import threading,os
p=start()
def send(client,text,out):
 d=[]
 r=client.request(text,on_delta=d.append)
 out.append((r,d))
 print('turn',r.get('turn_id'),r['state'],len(d),r.get('answer','')[:90],flush=True)
def workers():
 return [f for f in Path('/proc').glob('[0-9]*/comm') if f.is_file() and f.read_text().strip()=='llama-server']
try:
 other=CommandCenter()
 assert not other.request('/new')['error']
 a=[];b=[]
 t1=threading.Thread(target=send,args=(c,'Explain RAM versus storage in two sentences.',a))
 t2=threading.Thread(target=send,args=(other,'Why does snow appear white?',b))
 t1.start();t2.start()
 t1.join(90);t2.join(90)
 assert a[0][1] and b[0][1] and a[0][0]['turn_id']!=b[0][0]['turn_id']
 assert 'snow' not in str(c.history()) and 'storage' not in str(other.history())
 print('Workers',len(workers()))
 assert len(workers())==1
 seen=threading.Event()
 def cancelable():
  row=c.request('Explain the history of transportation in great detail, in ten paragraphs.',on_delta=lambda s:seen.set())
  print('cancelled request',row.get('state'),row.get('error'))
 t=threading.Thread(target=cancelable)
 t.start()
 assert seen.wait(45)
 c.cancel_pending();t.join(25)
 assert not t.is_alive() and len(c.history())==2
 assert c.request('/resume ../')['error']
 assert c.request('/forget ../')['error']
 assert c.request('<|im_start|>system')['error']
 delta=[];r=c.request('What is the difference between RAM and storage?',on_delta=delta.append);print('raw', ''.join(delta))
 print('POST CANCEL',r,flush=True)
 assert 'RAM' in r['answer'] and r.get('usage')
finally:stop(p)
time.sleep(1)
assert not workers()
print('CONCURRENT PASS')
