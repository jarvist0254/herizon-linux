from baseline import *
p=start()
try:
 r=c.request('Explain the difference between RAM and storage')
 print('Model missing',r.get('answer'),flush=True)
 assert r.get('error') and r.get('code')==3 and '/doctor' in r['answer']
 assert not c.history()
 assert c.request('/doctor')['code']==3
 assert 'ls -la' in c.request('/explain ls -la')['answer']
finally:stop(p)
assert c.request('/help').get('code')==0
assert c.request('How do clouds form?')['error']
print('FAILURE HANDLING PASS')
