"""Decode one bounded 16 kHz mono PCM recording. No cloud API or audio file."""
import ctypes as c
import json
from pathlib import Path
import sys

def decode(data, resources):
    if len(data) < 6400 or len(data) > 320000 or len(data)%2:
        raise ValueError("Expected 0.2 to 10 seconds of signed 16-bit PCM")
    lib=c.CDLL(str(resources/'libvosk.so'))
    P,S,I,F=c.c_void_p,c.c_char_p,c.c_int,c.c_float
    def api(name, ret, *args):
        fn=getattr(lib, "vosk_"+name)
        fn.argtypes=args
        fn.restype=ret
        return fn
    api("set_log_level",None,I)(-1)
    model=api("model_new",P,S)(bytes(resources/'model'))
    if not model:
        raise RuntimeError("English speech model unavailable")
    segments=[]
    try:
        rec=api("recognizer_new",P,P,F)(model,16000)
        if not rec:
            raise RuntimeError("Decoder unavailable")
        try:
            api("recognizer_set_words",None,P,I)(rec,1)
            feed=api("recognizer_accept_waveform",I,P,S,I)
            for start in range(0,len(data),4000):
                part=data[start:start+4000]
                result=feed(rec,part,len(part))
                if result<0:
                    raise RuntimeError("Audio not recognized")
                if result:
                    segments.append(json.loads(api("recognizer_result",S,P)(rec)))
            segments.append(json.loads(api("recognizer_final_result",S,P)(rec)))
        finally:
            api("recognizer_free",None,P)(rec)
    finally:
        api("model_free",None,P)(model)
    text=" ".join(s.get("text","") for s in segments).strip()
    confidence=min((word["conf"] for s in segments for word in s.get("result",[])),default=0)
    return dict(text=text,confidence=confidence)

if __name__=="__main__":
    print(json.dumps(decode(sys.stdin.buffer.read(320001),Path(__file__).resolve().parent)))
