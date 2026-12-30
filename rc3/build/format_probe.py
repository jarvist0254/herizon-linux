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
    s2=short.replace('a short direct answer','exactly two sentences separated by a newline in answer')
    sky='Explain why the sky looks blue in two sentences'
    ask('format',s2,sky)
    ask('format2',short,sky+'. Write exactly two short sentences on separate lines.')
    ask('format3','Give a two-sentence scientific explanation. Separate the two sentences with a newline. /no_think',sky)
    ask('name',short,'What should I call you?')
    ask('hi',short,'hi')
    ask('hi2',short,'hello there')
    ask('general',short,'Why do leaves change color in autumn?')
    ask('detail',short,'Why does bread dough rise?',[['What is my dog\'s name?','Your dog is called Atlas.']])
    ask('cause',short,'What moves it?',[['How does a bicycle derailleur work?','A spring-loaded arm guides the chain between different sprockets.']])
    ask('history',short,'Explain why some trees lose their leaves in autumn.',[['What color are leaves?','Most leaves appear green.'],['What is a wheel?','A round object on an axle.']])
finally:m.close()
