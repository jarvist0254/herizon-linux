"""Controlled QA prompts only, no real history or user input. Model-layer A/B, separate from end-to-end."""
import json,os,time
from pathlib import Path
from li import qwen_runtime as qr
from li.os_local_models import LocalControllerModel
m=LocalControllerModel()
m.activate()
q='your name?'
hello='Hello! What would you like to work on?'
old=[['hi',hello]]
short='You are Herizon, the offline assistant on Herizon Linux. Give a short direct answer to the last user message. You cannot take actions in this chat response. /no_think'
def details(obj):
    return {k:v for k,v in obj.items() if k in ('bos_token','eos_token','chat_template_caps','model_path','modalities','model_alias','total_slots','is_sleeping','build_info')}
def ask(label,system,prompt,rows=()):
    args=qr.assemble(m,system,prompt,list(rows))
    start=time.monotonic()
    raw=m._http('/v1/chat/completions',dict(messages=args,temperature=0,seed=7,max_tokens=128,
                    chat_template_kwargs={'enable_thinking':False},cache_prompt=True),timeout=90)
    x=raw['choices'][0]
    print(json.dumps(dict(label=label,messages=args,id=raw.get('id'),model=raw.get('model'),usage=raw.get('usage'),
         finish=x['finish_reason'],content=x['message'].get('content'),elapsed=round(time.monotonic()-start,2))),flush=True)
try:
    m._start()
    config=m._http('/props',timeout=6)
    print(json.dumps(dict(props=details(config),template_length=len(config.get('chat_template','')),
           template=config.get('chat_template','')[-430:])),flush=True)
    from li.rc_dialogue import prompt_for
    from li import qwen_runtime
    cases=[
        ('Why does a metal utensil feel colder than wood at the same temperature?',[]),
        ('How does an elevator counterweight help?',[]),
        ('How do noise cancelling headphones reduce steady sounds?',[]),
        ('Explain why a spinning ice skater speeds up when pulling their arms in, in two sentences.',[]),
        ('How does a thermometer with liquid inside measure temperature?',[]),
        ('Why do water droplets collect on a cold glass?',[]),
        ('What is the difference between a stack and a queue?',[]),
        ('How does a computer cache make repeated reads faster?',[]),
        ('Describe the purpose of a fuse in two short sentences.',[]),
        ('Why is there a delay between lightning and thunder?',[]),
        ('How does a simple compass point north?',[]),
        ('Explain how an ordinary paper clip floats on water in two sentences.',[]),
        ('Where does the liquid come from?',[['Why do droplets form on a cold glass?', 'Air near the cold glass cools and water vapor condenses.']]),
        ('Which one returns the oldest item first?', [['Compare a stack and a queue.', 'Stacks are last in, first out. Queues are first in, first out.']]),
    ]
    for i,(query,rows) in enumerate(cases):
        system=prompt_for(query,qwen_runtime.CHAT)
        for label,variant in [('control',system),('causal',system.replace('/no_think','Explain what causes what in plain English. Be concise. /no_think'))]:
            ask(label+'-'+str(i),variant,query,rows)
finally:m.close()
