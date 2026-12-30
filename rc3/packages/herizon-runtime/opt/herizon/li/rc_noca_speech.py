"""A second, offline Vosk pass for optional transcript review only.

This child process always returns the open-vocabulary decoder's words as text.
Hints are separate candidates. They carry no authority to choose or send anything.
"""
import ctypes as c
import importlib.util
import json
from pathlib import Path
import sys

RESOURCES = Path('/usr/lib/herizon/voice')


def contextual(data, phrases):
    lib = c.CDLL(str(RESOURCES/'libvosk.so'))
    ptr, string, integer = c.c_void_p, c.c_char_p, c.c_int

    def api(name, result, *args):
        fn = getattr(lib, 'vosk_'+name)
        fn.argtypes, fn.restype = args, result
        return fn

    api('set_log_level', None, integer)(-1)
    model = api('model_new', ptr, string)(bytes(RESOURCES/'model'))
    if not model:
        return ''
    try:
        grammar = json.dumps(phrases).encode()
        decoder = api('recognizer_new_grm', ptr, ptr, c.c_float, string)(model, 16000, grammar)
        if not decoder:
            return ''
        try:
            api('recognizer_set_max_alternatives', None, ptr, integer)(decoder, 3)
            feed = api('recognizer_accept_waveform', integer, ptr, string, integer)
            parts = []
            for start in range(0, len(data), 4000):
                block = data[start:start+4000]
                status = feed(decoder, block, len(block))
                if status < 0:
                    return ''
                if status:
                    parts.append(json.loads(api('recognizer_result', string, ptr)(decoder))['alternatives'])
            parts.append(json.loads(api('recognizer_final_result', string, ptr)(decoder))['alternatives'])
            # No splicing of hypotheses across pauses or distinct utterances.
            nonempty = [part for part in parts if any(row.get('text') for row in part)]
            if len(nonempty) != 1:
                return ()
            return tuple(' '.join(row.get('text','').split()) for row in nonempty[0][:3])
        finally:
            api('recognizer_free', None, ptr)(decoder)
    finally:
        api('model_free', None, ptr)(model)


def recognize(data):
    spec = importlib.util.spec_from_file_location('recognize', RESOURCES/'recognize.py')
    engine = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(engine)
    result = engine.decode(data, RESOURCES)
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import rc_voice_picker as picker
        phrases = picker.listening_hints(result['text'])
        if phrases:
            other = picker.select_alternative(result['text'], contextual(data, phrases))
            if other:
                result['alternatives'] = [other]
    except (ImportError, AttributeError, KeyError, TypeError, ValueError, OSError):
        # Older or unavailable dynamic grammar support must not erase dictation.
        pass
    return result


if __name__ == '__main__':
    print(json.dumps(recognize(sys.stdin.buffer.read(224001))))
