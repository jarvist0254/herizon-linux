from li.os_local_models import LocalControllerModel,checked_model
from li.qwen_runtime import BRIEF, assemble,CONTEXT,REPLY
import time,json
model=LocalControllerModel()
model.activate()
model._start()
try:
 path,config=checked_model(model.config)
 print('WEIGHTS',path.name,config['sha256'])
 assert config['sha256']=='9465e63a22add5354d9bb4b99e90117043c7124007664907259bd16d043bb031'
 messages=assemble(model,BRIEF,'Which one loses its contents without power?',[['Compare RAM and storage','RAM is temporary. Storage persists.']])
 data=model._http('/apply-template',{'messages':messages,'chat_template_kwargs':{'enable_thinking':False}})
 prompt=data['prompt']
 print('TEMPLATE',repr(prompt[-370:]))
 assert '<|im_start|>system' in prompt and prompt.count('<|im_start|>user')==2 and prompt.count('<|im_end|>')>=4
 assert prompt.count('<|im_start|>assistant')==2
 print('CONTEXT',CONTEXT,REPLY)
 many=[['How about item '+str(i)+'? '+('x '*220),'answer '+str(i)+' '+('y '*220)] for i in range(10)]
 kept=assemble(model,BRIEF,'Which is the last item?',many)
 print('TRUNCATION rows',len(many),'kept messages',len(kept))
 assert kept[-1]['content'].startswith('Which') and len(kept)%2==0 and len(kept)<22
 args=dict(messages=messages,temperature=0,seed=7,max_tokens=384,chat_template_kwargs={'enable_thinking':False},cache_prompt=True)
 raw=model._http('/v1/chat/completions',args)
 item=raw['choices'][0]
 print('DIRECT',item['finish_reason'],item['message']['content'],raw['usage'])
 assert item['finish_reason']=='stop' and 'RAM' in item['message']['content']
 print('PASS')
finally:model.close()
