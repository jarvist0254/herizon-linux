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
    topics=['Please explain how a zipper works in two sentences.',
            'How does a sundial tell time?', 'How does a bicycle chain move the wheel?',
            'Explain why the sky looks blue in two sentences.',
            'How do bees tell one another where food is?', 'Why does salt melt ice on a sidewalk?',
            'Explain why bread dough rises in two short sentences.',
            'Describe how a rain gauge works.', 'How does a bicycle pump work?',
            'Describe how a prism separates light in two sentences.',
            'How do magnets work?', 'What makes soap clean oily hands?']
    for i,prompt in enumerate(topics):
        for label,prefix in [
            ('control',qwen_runtime.CHAT),('precise','Explain the correct mechanism in plain English. Focus on what causes what. Be concise. /no_think'),
            ('simple','You are a science teacher. Give a short, factually accurate explanation with a concrete detail. /no_think')]:
            system=prompt_for(prompt,prefix)
            if label!='control' and system!=prefix:
                system=prefix.replace('/no_think','')+system
            ask(label+'-'+str(i),system,prompt)
finally:m.close()
