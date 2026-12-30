"""Collect and show synthetic audio, recognized words, user selections and results."""
import hashlib,io,json,re,sys,wave
from collections import Counter
from chat_audit import E,head,txt,esc
from interact import read

def sha(data):
    return hashlib.sha256(data).hexdigest()

def verify(row,data):
    if row['wav']!=sha(data)+'.wav':
        raise ValueError('Unexpected WAV content')
    with wave.open(io.BytesIO(data),'rb') as wav:
        assert wav.getframerate()==16000 and wav.getnchannels()==1 and wav.getsampwidth()==2
        frames=wav.getnframes()
        assert 0<frames<=88000
        pcm=wav.readframes(frames)
    if len(pcm)!=frames*2 or not any(pcm) or sha(pcm)!=row['pcm_sha256']:
        raise ValueError('Unexpected PCM content')

def retained(vm,name):
    p=E/'playback'/name
    if vm=='offline':
        return p.read_bytes()
    data=read(vm,'terra/test-wav/'+name)
    if not p.exists():
        with p.open('xb') as f:f.write(data)
    if p.read_bytes()!=data:
        raise RuntimeError('Local audio evidence differs from test device data')
    return data

def extract(events):
    cases={}
    for e in events:
        if e['event'] in ('case','prompt'):
            assert e['case'] not in cases
            cases[e['case']]={}
        if e['case'] in cases and e['event'] not in ('pty','input','bridge'):
            cases[e['case']][e['event']]=e
    return cases

def trial(vm,tag):
    assert re.fullmatch('[a-z0-9-]+',tag)
    d=E/tag
    pictures=d/('voice-'+tag)
    gui=pictures.is_dir()
    path=pictures/'events.jsonl' if gui else d/'console.log'
    rows=[json.loads(line) for line in path.read_bytes().splitlines()]
    checks=rows[-1]['checks']
    assert rows[-1]['event']=='summary'
    assert any(e.get('remaining')==[] and e['event'] in ('summary','cleanup') for e in rows)
    cases=extract(rows)
    assert list(checks)==list(cases)
    played=[json.loads(line) for line in retained(vm,tag+'.jsonl').splitlines()]
    assert all(tag==e['trial'] for e in played)
    for audio in played:
        assert re.fullmatch('[a-f0-9]{64}[.]wav',audio['wav'])
        verify(audio,retained(vm,audio['wav']))
    parts=[f'<h2>{esc(tag)} · {"GUI" if gui else "Terminal"}</h2>',
           f'<a href="{path.relative_to(E).as_posix()}">Complete event log</a> · <a href="playback/{tag}.jsonl">Playback hashes</a>']
    verdicts=[]
    for name,events in cases.items():
        def field(key,item):
            return events.get(key,{}).get(item,'')
        speech=field('case','speech') or field('prompt','speech')
        outcome=events['result']
        assert bool(outcome['ok'])==checks[name]
        status='Passed' if checks[name] else 'Failed'
        parts+=[f'<section><strong>{esc(name)} · {status}</strong>']
        row=dict(tag=tag,case=name,ok=checks[name],speech=speech,gui=gui)
        if speech:
            file=played.pop(0)
            assert file['text']==speech
            raw=field('raw','transcript') or field('alternative','raw') or field('picker','transcript')
            capture='Recognizer transcript'
            if gui and not raw and not field('prompt','noca'):
                raw=field('draft','text')
                capture='Visible speech draft'
            selected=field('selection','text') or field('draft','text')
            note=field('alternative','choice') or ('Used suggestion' if field('alternative','chosen') else '')
            same=raw.casefold().strip()==speech.casefold().strip()
            row.update(wav=file['wav'],reused=file['reused'],heard=raw,match=same,selection=selected,choice=note)
            parts += [f'<p>Spoken phrase · {esc(speech)}</p>',
                      f'<audio controls preload="none" src="playback/{file["wav"]}"></audio>',
                      f'<p>{capture} · {esc(raw or "(unavailable)")} · {"matched" if same else "different or absent"}</p>']
            if selected or note:
                parts += [f'<p>Reviewed text · {esc(selected)} &nbsp; {esc(note)}</p>']
        final=outcome.get('response') or field('feedback','text') or outcome.get('status')
        if final:parts.append(f'<pre>{esc(txt(final) if isinstance(final,str) else str(final))}</pre>')
        for detail in ('reason','detail'):
            if outcome.get(detail):parts.append(f'<p>{esc(outcome[detail])}</p>')
        if gui:
            parts+=['<nav>'+''.join(f'<a href="{p.relative_to(E).as_posix()}">{esc(p.stem[len(name)+1:])}</a>' for p in sorted(pictures.glob(name+'-*.png')))+'</nav>']
        parts+=['</section>']
        verdicts.append(row)
    assert not played
    return verdicts,parts

def main(vm,tags):
    assert vm=='offline' or re.fullmatch('cleaninst[a-z0-9-]*',vm)
    (E/'playback').mkdir(exist_ok=True)
    result=[]
    parts=[head('Herizon · Virtual microphone trials'),
           '<p>Audio was synthesized with eSpeak NG, saved as mono 16 kHz WAV, then played through an isolated PipeWire virtual microphone into the shipping clients. The clips below are the source audio. No physical microphone was recorded.</p>',
           '<p>A test can pass after a reviewed correction or by correctly declining a request. Compare the words captured, the decision and the backend reply. The expected refusal controls are separate from positive commands.</p>']
    for tag in tags:
        verdicts,details=trial(vm,tag)
        parts.extend(details)
        result.extend(verdicts)
        print(tag,'checks',Counter(v['ok'] for v in verdicts),'spoken matches',Counter(v['match'] for v in verdicts if v['speech']))
    (E/'speech.html').write_text('\n'.join(parts),encoding='utf-8')
    (E/'speech.json').write_text(json.dumps(result,indent=2,ensure_ascii=False),encoding='utf-8')

if __name__=='__main__':
    main(sys.argv[1],sys.argv[2:])
