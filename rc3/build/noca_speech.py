"""Offline Linux voice lab. No microphone access except explicitly selected virtual test devices."""
import argparse
import array
import contextlib
import io
import json
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import time
import wave

RATE=16000
SAMPLES={
    'identity': ('what is your name','who are you','what should I call you'),
    'remember': ('remember my favorite color is blue','remember that my favorite color is red',
                 'remember my favorite color is green'),
    'recall': ('what is my favorite color','tell me my favorite color','which color is my favorite'),
    'desktop': ('what window is active','which app is in focus','what is my current window'),
    'status': ('check availability','show status','check status'),
    'capabilities': ('list supported operations','list capabilities','show capabilities'),
    'name': ('check NOCA status','NOCA capabilities','what is NOCA'),
    'negative': ('do not check availability','never show status','do not list capabilities',
                 'never list supported operations','Nokia status','do not open the text editor',
                 'stop or test','do not run a test','never cancel the operation'),
}


def speech(text, voice, speed):
    data=subprocess.check_output(['/usr/bin/espeak-ng','--stdout','-v',voice,'-s',str(speed),
                                  '--stdin'],input=text.encode(),timeout=5)
    with wave.open(io.BytesIO(data)) as wav:
        assert wav.getnchannels()==1 and wav.getsampwidth()==2
        f=wav.getframerate()
        raw=array.array('h',wav.readframes(wav.getnframes()))
    out=array.array('h')
    for i in range((len(raw)-1)*RATE//f):
        j,r=divmod(i*f,RATE)
        out.append((raw[j]*(RATE-r)+raw[j+1]*r)//RATE)
    return b'\0'*(2*(RATE//6))+out.tobytes()+b'\0'*(2*(RATE//6))


def evaluate(args):
    from li import rc_voice,rc_voice_picker
    from li.rc_desktop import route
    for key in args.groups.split(','):
        for text in SAMPLES[key]:
            t=time.monotonic()
            raw=speech(text,args.voice,args.speed)
            result=rc_voice.transcribe_pcm(raw)
            row=dict(voice=args.voice,speed=args.speed,label=key,prompt=text,transcript=result.text,
                     confidence=result.confidence,alternatives=result.alternatives,
                     exact=result.text.casefold()==text.casefold(),seconds=round(time.monotonic()-t,3),
                     route=route(result.text),matches=[a for a in rc_voice_picker.CHOICES
                                                       if rc_voice_picker.permitted(result.text,a)])
            print(json.dumps(row),flush=True)


def pactl(*args):
    return subprocess.check_output(['/usr/bin/pactl',*args],text=True,timeout=4).strip()


def replay_input(text,voice,speed,pcm):
    """Save only the synthetic phrase. Never record any input device."""
    import hashlib,re
    tag=os.getenv('P0_PLAYBACK_TRIAL')
    if not tag:return pcm
    assert Path.cwd()==Path('/tmp/terra') and re.fullmatch(r'[a-z0-9-]+',tag)
    root=Path('test-wav')
    root.mkdir(mode=0o700,exist_ok=True)
    assert not root.is_symlink() and root.stat().st_uid==os.getuid()
    buf=io.BytesIO()
    with wave.open(buf,'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm)
    data=buf.getvalue()
    sha=hashlib.sha256(data).hexdigest()
    path=root/(sha+'.wav')
    previous=path.exists()
    if not previous:
        with path.open('xb') as f:f.write(data)
    assert not path.is_symlink() and path.is_file() and path.stat().st_size==len(data)
    saved=path.read_bytes()
    assert saved==data
    with wave.open(io.BytesIO(saved),'rb') as w:
        audio=w.readframes(w.getnframes())
    assert audio==pcm
    index=root/(tag+'.jsonl')
    assert not index.is_symlink()
    with index.open('a') as f:
        print(json.dumps(dict(trial=tag,text=text,voice=voice,speed=speed,wav=path.name,
                              pcm_sha256=hashlib.sha256(pcm).hexdigest(),reused=previous)),file=f)
    return audio


@contextlib.contextmanager
def virtual_microphone():
    """Only in the authorized lab. Never use a physical source, set defaults or touch a real sink."""
    if (os.getuid()==0 or Path.cwd()!=Path('/tmp/terra') or
            not Path('/p0/terra/noca_speech.py').is_file()):
        raise RuntimeError("Requires the disposable lab guest and its /tmp/terra scratch directory.")
    uid='terra_'+secrets.token_hex(5)
    sink, source=uid+'_sink',uid+'_source'
    modules=[]
    try:
        modules.append(pactl('load-module','module-null-sink','sink_name='+sink,
                             'rate=48000','channels=1','channel_map=mono'))
        modules.append(pactl('load-module','module-remap-source','master='+sink+'.monitor',
                             'source_name='+source,'channels=1','channel_map=mono','master_channel_map=mono'))
        for _ in range(30):
            if source in [x.split('\t')[1] for x in pactl('list','short','sources').splitlines()]:
                break
            time.sleep(.1)
        else:
            raise RuntimeError('Virtual source did not appear')
        def play(text,voice='en-us+m1',speed=155):
            raw=speech(text,voice,speed)
            if len(raw)>16000*2*5.5:
                raise ValueError('Phrase too long for the bounded capture')
            raw=replay_input(text,voice,speed,raw)
            subprocess.run(['/usr/bin/paplay','--raw','--rate=16000','--channels=1',
                            '--format=s16le','--latency-msec=60','--device='+sink],
                           input=raw,check=True,timeout=8)
        yield source,play
    finally:
        failures=[]
        for mod in reversed(modules):
            try:
                if not mod.isdigit():raise ValueError('Unexpected module id')
                pactl('unload-module',mod)
            except (OSError,ValueError,subprocess.SubprocessError):
                failures.append(mod)
        if failures:
            raise RuntimeError('Could not unload virtual audio modules: '+repr(failures))


def exercise(args):
    from li.rc_voice import VoiceSession
    from li.rc_voice_picker import suggestion
    with virtual_microphone() as (source,play):
        print(json.dumps(dict(source=source)),flush=True)
        mic=VoiceSession()
        try:
            for prompt in args.capture:
                mic.start_capture(source)
                time.sleep(.6)
                play(prompt,args.voice,args.speed)
                time.sleep(.35)
                result=mic.finish_capture()
                print(json.dumps(dict(prompt=prompt,transcript=result.text,confidence=result.confidence,
                                      review=suggestion(result),picker=suggestion(result,noca=True))),flush=True)
        finally:
            mic.close()


def bridge(args):
    """Drive from a parent PTY harness. Each line is one spoken phrase, never a shell command."""
    with virtual_microphone() as (source,play):
        print(json.dumps(dict(source=source)),flush=True)
        for line in sys.stdin:
            text=line.strip()
            if not text:
                break
            play(text,args.voice,args.speed)
            print(json.dumps(dict(played=True)),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--voice', default='en-us+m1')
    parser.add_argument('--speed',type=int,default=155)
    parser.add_argument('--groups',default=','.join(SAMPLES))
    mode=parser.add_mutually_exclusive_group()
    mode.add_argument('--capture',nargs='+')
    mode.add_argument('--bridge',action='store_true')
    args=parser.parse_args()
    signal.signal(signal.SIGTERM,lambda *_:sys.exit(143))
    if args.capture:exercise(args)
    elif args.bridge:bridge(args)
    else:evaluate(args)
