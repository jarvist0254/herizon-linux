"""Interactive Herizon client. No shell or independent model runtime."""
import argparse
import json
import queue
import re
import sys
import threading
import time
import unicodedata
from dataclasses import asdict, is_dataclass

from li.rc_commands import COMMANDS, help_text


def clean(value):
    # Suppress terminal control sequences in untrusted text, including OSC and bidi.
    return ''.join(c for c in str(value) if c in '\t\n' or unicodedata.category(c) not in ('Cc', 'Cf','Cs'))


def err(value):
    print(clean(value), file=sys.stderr, flush=True)


def configure_readline():
    import readline
    readline.set_auto_history(False)
    readline.set_history_length(80)
    readline.set_completer_delims(' \t\n')
    def choices(word, n):
        if readline.get_begidx() and not readline.get_line_buffer().startswith('/help '):
            return None
        needle = word if word.startswith('/') else '/'+word
        match = [c.name for c in COMMANDS if c.name.startswith(needle.casefold())]
        return match[n] if n < len(match) else None
    readline.set_completer(choices)
    readline.parse_and_bind('tab: complete')
    readline.parse_and_bind('set enable-bracketed-paste on')
    return readline


def rc(result):
    bad = result.get('error') or result.get('state') in {'unavailable','busy','error','refused','failed','uncertain','cancelled'}
    code = result.get('code')
    if code in (2, 3, 4, 130):
        return code
    return 3 if bad else 0


def emit(result, machine, streamed=False):
    code = rc(result)
    text = result.get('answer') or result.get('message') or result.get('state') or ''
    if machine:
        # Do not serialize internal controller state or exception objects.
        data = {k:result[k] for k in ('answer','message','state','session_id','history','receipt','citations','error') if k in result}
        data.update(ok=not code,code=code)
        print(json.dumps(data,ensure_ascii=True,default=lambda x:asdict(x) if is_dataclass(x) else None),flush=True)
    elif code:
        err(text or 'Request failed.')
    else:
        if not streamed and text:
            print(clean(text),flush=True)
        for row in result.get('history') or []:
            print(clean(str(row.get('speaker',''))+': '+str(row.get('text',''))))
        if result.get('citations'):
            from li.desktop_bubble import _format_citations
            for line in _format_citations(result['citations'],include_excerpt=False):
                print(clean(line))
    return code


def refuse(message, code=4):
    return dict(error=True,code=code,message=message)


def review(controller, result, interactive):
    from li.desktop_bubble import _proposal_from_value
    delete = result.get('confirm_forget')
    actions = result.get('actions') or []
    project=result.get('confirm_project')
    if not actions and not delete and not project:
        return result
    if not interactive:
        return refuse('Approval required. Open an interactive Herizon session to review.')
    import secrets, termios
    pending=[]
    try:
        if project:
            if delete or actions:return refuse('Mixed requests cannot be approved.')
            print(clean(result['answer']))
        elif delete:
            if actions or not isinstance(delete,str) or clean(delete)!=delete:
                return refuse('Invalid deletion request.')
            print('Delete the saved conversation '+json.dumps(delete)+'? This cannot be undone.')
        else:
            for row in actions:
                p=_proposal_from_value(row.get('proposal',row))
                pending.append(p)
                print(f'[{len(pending)}] Review only. Controller operation, no shell or working directory.')
                print(json.dumps(asdict(p),indent=2,ensure_ascii=True))
            if len(pending)>1:
                number=input('Review which number? Enter cancels: ').strip()
                if not number.isdecimal() or not 1<=int(number)<=len(pending):
                    return refuse('Cancelled.')
                chosen=pending[int(number)-1]
            else:
                chosen=pending[0]
            print('Selected '+json.dumps(chosen.proposal_id)+'. Check target, effects and privileges above.')
        # Do not satisfy a confirmation with text buffered before the review.
        termios.tcflush(sys.stdin.fileno(),termios.TCIFLUSH)
        word=('delete ' if delete else 'approve ')+secrets.token_hex(3)
        if input('Type "'+word+'" to confirm, or Enter to cancel: ')!=word:
            if project:return controller.finish_project(project,False)
            return refuse('Cancelled.')
        if project:return controller.finish_project(project,True)
        if delete:
            return controller.forget(delete)
        pending.remove(chosen)
        return controller.execute(chosen.proposal_id)
    except (ValueError,TypeError,KeyError,AttributeError):
        return refuse('Could not verify this action. No approval granted.')
    finally:
        for p in pending:
            controller.cancel_proposal(p.proposal_id)


class Session:
    def __init__(self, client, options, tty):
        self.client,self.options,self.tty=client,options,tty
        self.voice=None
        self.previous=''
        self.blocked=False
        if options.voice and tty:
            try:
                from li.rc_voice import VoiceSession
                self.voice=VoiceSession(on_status=lambda state:err('[voice] '+state))
            except Exception:
                err('Voice unavailable. Typed chat remains available.')

    def voice_input(self,line):
        if not self.voice or not line.startswith(':'):
            return line
        v=self.voice
        try:
            if line in (':record',':noca'):
                v.stop_speaking()
                v.start_capture(self.options.source)
                input('Listening, up to seven seconds. Enter to finish, Ctrl+C to cancel: ')
                result=v.finish_capture()
                print('Transcript for review: '+json.dumps(clean(result.text),ensure_ascii=False))
                if line==':noca':
                    from li.rc_voice_picker import CHOICES,CAUTION,draft
                    print(CAUTION)
                    for name,meaning in CHOICES.items():
                        print('  '+name+' - '+meaning)
                    # Only a fresh, deliberate keyboard selection creates a draft.
                    import termios
                    termios.tcflush(sys.stdin.fileno(),termios.TCIFLUSH)
                    selection=input('Type an operation, or Enter to discard: ')
                    command=draft(selection)
                    if not command:
                        err('Discarded. No NOCA command sent.')
                        return ''
                    print('Review '+command+'. Type send to submit, or Enter to discard.',flush=True)
                    termios.tcflush(sys.stdin.fileno(),termios.TCIFLUSH)
                    if input('Confirm> ')!='send':
                        err('Discarded. No NOCA command sent.')
                        return ''
                    return command
                if not result.text.strip():
                    err('Uncertain transcript. Type the message manually.')
                    return ''
                if result.text.lstrip().startswith(('/',':')) or '\n' in result.text:
                    err('Type commands manually after review.')
                    return ''
                # Never turn spoken output into a confirmation or execute on receipt.
                import readline
                readline.set_startup_hook(lambda:readline.insert_text(clean(result.text)))
                try:
                    # Readline may scroll a long prompt off a narrow terminal.
                    print('Edit then Enter to send, Ctrl+C to discard:',flush=True)
                    return input('Edit> ')
                finally:
                    readline.set_startup_hook()
            if line==':devices':
                from li.rc_voice import audio_devices
                for kind in ('sources','sinks'):
                    print(kind,clean(', '.join(audio_devices(kind))))
            elif line==':play' and self.previous:
                v.speak(self.previous,self.options.sink)
            elif line==':stop':
                v.cancel()
            elif line in (':mute',':unmute'):
                v.mute(line==':mute')
            else:
                err('Use :record, :noca, :devices, :play, :mute, :unmute or :stop.')
        except (KeyboardInterrupt, EOFError):
            v.cancel()
            raise
        except Exception as exc:
            v.cancel()
            err('Voice unavailable: '+str(exc)+'. You can type instead.')
        return ''

    def turn(self,text,interactive):
        if self.blocked:
            return refuse('Cancellation pending. Exit and retry.',3),False
        if len(text)>4000 or not text.strip():
            return refuse('Enter a message of 1 to 4000 characters.',2),False
        from li.haven_goals import is_goal
        from li.haven_memory import is_memory
        normalized=' '.join(text.casefold().split())
        command=normalized.split(' ',1)[0]
        restricted=is_goal(text) or is_memory(text) or command in ('/run','/forget','/goal','/memory')
        if (not interactive or self.options.approval=='never') and restricted and normalized not in ('/goal list','/memory'):
            return refuse('Approval requires an interactive terminal.'),False
        events=queue.Queue()
        def produce():
            try:
                kwargs={} if interactive and self.options.approval=='ask' else {'allow_project':False}
                out=self.client.request(text,on_delta=lambda d:events.put(('delta',d)),**kwargs)
                events.put(('done',out))
            except Exception:
                events.put(('done',refuse('Local request failed. Check --status or --doctor.',3)))
        t=threading.Thread(target=produce,daemon=True,name='Herizon-client')
        streamed=False
        rendered=[]
        try:
            t.start()
            deadline=time.monotonic()+180
            while True:
                if time.monotonic()>deadline:
                    raise TimeoutError
                try:
                    kind,content=events.get(timeout=.1)
                except queue.Empty:
                    continue
                if kind=='done':
                    result=content
                    break
                if interactive and content:
                    rendered.append(content)
                    print(clean(content),end='',flush=True)
                    streamed=True
            if streamed:
                answer=result.get('answer') or ''
                partial=''.join(rendered)
                if answer.startswith(partial):
                    print(clean(answer[len(partial):]))
                elif answer:
                    print('\nFinal answer: '+clean(answer))
                else:
                    print()
            can_review = interactive and self.options.approval == 'ask'
            if rc(result) == 0 and result.get('actions'):
                search_result = isinstance(result.get('search_page'), dict)
                if command == '/plan' or (search_result and not can_review):
                    result = dict(result, actions=[])
                elif search_result and not streamed and result.get('answer'):
                    print(clean(result['answer']), flush=True)
            if rc(result)==0 and (result.get('actions') or result.get('confirm_forget') or result.get('confirm_project')):
                result=review(self.client,result,can_review)
                streamed=False
            if result.get('clear_view') and interactive:
                print('\x1b[2J\x1b[H',end='',flush=True)
            result.setdefault('session_id',self.client.session_id)
            self.previous=result.get('answer') or ''
            return result,streamed
        except (KeyboardInterrupt,TimeoutError) as exc:
            if streamed:
                print()
            self.client.cancel_pending()
            t.join(4)
            self.blocked=t.is_alive()
            return (refuse('Cancelled.',130) if isinstance(exc,KeyboardInterrupt) else refuse('Timed out. Try --doctor.',3)), False

    def loop(self):
        read=configure_readline()
        print('Herizon • local chat • /help commands • Ctrl+C cancel • Ctrl+D exit')
        if self.voice:
            print('Voice: :record, :noca (choose a command), :devices, :play, :mute, :unmute, :stop')
        while True:
            try:
                line=input('herizon> ')
                while line.endswith('\\'):
                    line=line[:-1]+'\n'+input('... ')
                text=self.voice_input(line)
                if not text.strip():
                    continue
                if len(text)>4000:
                    err('Message exceeds 4,000 characters.')
                    continue
                from li.haven_guard import private_outbound
                if not private_outbound(text) and not text.lstrip().startswith('/forget'):
                    if read.get_current_history_length()>=80:
                        read.remove_history_item(0)
                    read.add_history(text)
                if self.voice:
                    self.voice.stop_speaking()
                    err('[voice] thinking')
                result,streamed=self.turn(text,True)
                emit(result,False,streamed)
                if result.get('exit') or self.blocked:
                    return rc(result)
            except EOFError:
                print()
                return 0
            except KeyboardInterrupt:
                if self.voice:
                    self.voice.cancel()
                err('Cancelled. /exit leaves chat.')


def main(argv=None):
    args=list(sys.argv[1:] if argv is None else argv)
    legacy={'work','status','intent','rag','ask','error','heads','autofill','analyze','diagnose','compatibility','test','shell','assist','search','scope'}
    legacy_args=[x for x in args if x!='--json']
    if legacy_args and (legacy_args[0] in legacy or legacy_args[0].split('=')[0] in ('--root','--state','--model-registry')):
        from li.herizon_cli import main as old
        return old(args)
    p=argparse.ArgumentParser(prog='herizon',allow_abbrev=False,description='Local Herizon chat. Enter /help in chat. Legacy subcommands: '+', '.join(sorted(legacy)))
    p.add_argument('--version',action='version',version='Herizon Linux 1.2.4.1-rc.2')
    operation=p.add_mutually_exclusive_group()
    operation.add_argument('--status',action='store_true')
    operation.add_argument('--doctor',action='store_true')
    operation.add_argument('--prompt',metavar='TEXT')
    context=p.add_mutually_exclusive_group()
    context.add_argument('--new',action='store_true')
    context.add_argument('--resume',metavar='ID')
    p.add_argument('--json',action='store_true',help='One noninteractive JSON response')
    p.add_argument('--no-color',action='store_true',help='Plain text (default)')
    p.add_argument('--approval',choices=('never','ask'),default='ask',help='Only interactive chat can ask for confirmation')
    p.add_argument('--voice',action='store_true',help='Enable :record, :play and :noca for explicit command review')
    p.add_argument('--source',metavar='MIC',help='Microphone name for --voice')
    p.add_argument('--sink',metavar='OUTPUT',help='Playback device for --voice')
    opt=p.parse_args(args)
    prompt='/status' if opt.status else '/doctor' if opt.doctor else opt.prompt
    tty=prompt is None and not opt.json and sys.stdin.isatty() and sys.stdout.isatty()
    if opt.voice and not tty:
        return emit(refuse('Voice requires an interactive terminal.',2),opt.json)
    if opt.resume is not None and not re.fullmatch('[A-Za-z0-9_-]{1,128}',opt.resume):
        return emit(refuse('Invalid session ID.',2),opt.json)
    setup='/new' if opt.new else '/resume '+opt.resume if opt.resume else None
    if prompt is None and not tty:
        if not sys.stdin.isatty():
            prompt=sys.stdin.read(4002).rstrip('\n')
        if not prompt and not setup:
            return emit(refuse('Pass --prompt TEXT or pipe a message.',2),opt.json)
    client=None
    session=None
    try:
        from li.os_controller import CommandCenter
        client=CommandCenter()
        session=Session(client,opt,tty)
        if setup:
            result,_=session.turn(setup,False)
            if rc(result) or not tty and not prompt:
                return emit(result,opt.json)
            if tty:
                emit(result,False)
        if tty:
            return session.loop()
        result,_=session.turn(prompt,False)
        return emit(result,opt.json)
    except (EOFError,KeyboardInterrupt):
        return 130
    except Exception:
        return emit(refuse('Local assistant unavailable. Check the desktop service and --doctor.',3),opt.json)
    finally:
        if session and session.voice:
            session.voice.close()
        if client:
            client.close()


if __name__=='__main__':
    raise SystemExit(main())

