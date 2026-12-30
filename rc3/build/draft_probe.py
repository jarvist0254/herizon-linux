"""Inspect actual generated SFT text with only controlled synthetic local prompts.
Diagnostics only. The GUI and TTY trials are separate and independent.
"""
from pathlib import Path
from li.os_local_models import LocalControllerModel
from li import qwen_runtime as qr, rc_artifact as a
import json,time,sys
items=json.loads(Path(sys.argv[1]).read_text())
m=LocalControllerModel()
m.activate()
mode=items.get('mode','observed')
def ask(query,label):
    messages=[dict(role='system',content=qr.SOURCE_PROMPT),dict(role='user',content=query)]
    start=time.monotonic()
    raw=m._http('/v1/chat/completions',dict(messages=messages,temperature=0,seed=7,max_tokens=900,
                    chat_template_kwargs={'enable_thinking':False},cache_prompt=True),timeout=120)
    c=raw['choices'][0]
    answer=c['message'].get('content')
    print(json.dumps(dict(name=label,messages=messages,id=raw.get('id'),usage=raw.get('usage'),
        finish=c['finish_reason'],content=answer,elapsed=round(time.monotonic()-start,2))),flush=True)
    return answer
try:
    m._start()
    for item in items['tasks']:
        label=item['label']
        try:
            if 'prompt' in item:source=a._source(ask(item['prompt'],label))
            else:
                product=a.generate(item['task'],lambda p:ask(p,label),lambda:False,partial=item.get('partial',False),prior=item.get('prior'))
                source=product['code']
            a._purpose(source,item['task'])
            print(json.dumps(dict(label=label,status='passes static checks')),flush=True)
        except Exception as exc:
            print(json.dumps(dict(label=label,error=str(exc)[:200])),flush=True)
    print(json.dumps({'result':'FINISHED'}))
finally:m.close()
