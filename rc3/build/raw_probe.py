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
    ask('shipped',qr.BRIEF,q,old)
    ask('no_history',qr.BRIEF,q)
    ask('shorter',short,q,old)
    ask('reduced',short,q)
    ask('shipped_new_topic',qr.BRIEF,'Why does bread dough rise?',old)
    ask('minimal_new_topic',short,'Why does bread dough rise?')
    ask('recall',short,"What is my dog's name?",[["My dog's name is Atlas.","That's a great name!"]])
    ask('followup',short,'What moves it?',[['How does a bicycle derailleur work?','A spring-loaded arm guides the chain between different sprockets.']])
    ask('demo',short,'Explain why the sky looks blue in two sentences')
finally:m.close()
