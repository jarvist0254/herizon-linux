"""Separate model diagnostics. No access to client sessions or personal data."""
import hashlib,json,os,sys,time
from pathlib import Path
assert __debug__ and os.getuid()==1000 and Path.home()==Path('/home/review3')
assert Path('/sys/class/virtio-ports/vport0p1/name').read_text().strip()=='org.herizon.lab'
assert set(os.listdir('/sys/class/net'))=={'lo'}
from li import qwen_runtime as qr,rc_dialogue as dialogue,haven_context as context,rc_artifact as drafts
from li.os_local_models import LocalControllerModel
for item in (qr,dialogue,context,drafts):
    assert Path(item.__file__).resolve().parent==Path('/opt/herizon/li')
def emit(**row):
    print(json.dumps(row),flush=True)
m=LocalControllerModel()
def probe(label,query,rows=None,*,legacy=False,source=False,stream=False):
    pairs=rows or []
    if source:
        user=drafts._task_prompt(query)+drafts._input_instruction(drafts.input_layout(query))
        messages=[dict(role='system',content=qr.SOURCE_PROMPT),dict(role='user',content=user)]
    else:
        pairs=pairs if legacy else dialogue.dialogue(query,pairs)
        system=qr.BRIEF if legacy else dialogue.prompt_for(query,qr.CHAT)
        messages=context.assemble(m,system,query,pairs)
    args=dict(messages=messages,temperature=0,seed=7,cache_prompt=True,
              max_tokens=qr.SOURCE_BUDGET if source else qr.REPLY,chat_template_kwargs={'enable_thinking':False})
    start=time.monotonic()
    fragments=[]
    if stream:
        def collect(text,usage=None):
            if not usage:fragments.append([round(time.monotonic()-start,3),text])
        raw=qr._stream_reply(m,args,80,collect)
    else:
        raw=m._http('/v1/chat/completions',args,timeout=80)
    reply=raw['choices'][0]
    text=reply['message'].get('content')
    emit(label=label,query=query,settings=args,raw=text,stream=fragments,usage=raw.get('usage'),stop=reply.get('finish_reason'),
         request_id=raw.get('id'),model=raw.get('model'),seconds=round(time.monotonic()-start,3))
    assert text and reply.get('finish_reason')=='stop'
    if stream:assert fragments[-1][1]==text
    return text

try:
    m.activate()
    m._start()
    props=m._http('/props',timeout=10)
    template=props['chat_template']
    emit(properties={k:props.get(k) for k in ('bos_token','eos_token','total_slots','model_path','build_info')},
         template=template,sha256=hashlib.sha256(template.encode()).hexdigest(),context=qr.CONTEXT,reply=qr.REPLY)
    old=[['hi','Hello! What would you like to work on?']]
    probe('control_old_prompt','your name?',old,legacy=True)
    probe('candidate_name_with_legacy_history','your name?',old)
    probe('candidate_greeting','hi')
    probe('candidate_alternate_name','What should I call you?')
    why='Why does bread dough rise?'
    answer=probe('stream',why,old,stream=True)
    probe('chain','What gas makes the bubbles in it?',old+[[why,answer]])
    probe('source','Write a Python script to read three comma-separated integers and print the sum.',source=True)
    # Exercise the actual tokenizer near its context limit. Do not decode the padding.
    for glyph in ('\U0001fae0','\U0002a6de'):
        rows=[[f'Q{i} '+glyph*61,f'R{i} '+glyph*61] for i in range(12)]
        query='What is the latest item?'
        kept=context.assemble(m,qr.CHAT,query,rows)
        used=(len(kept)-2)//2
        emit(tokenizer_test=True,glyph=glyph,input_pairs=len(rows),pairs_kept=used,
             final_question=kept[-1]['content'],recent_preserved=rows[-1][1]==kept[-2]['content'])
        assert kept[-1]['content']==query and 0<used<=12
        assert [v for p in rows[-used:] for v in p]==[v['content'] for v in kept[1:-1]]
        if used<12:break
    emit(finished=True)
finally:
    m.close()
