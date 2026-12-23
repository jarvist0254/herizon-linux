"""Session coordination around the existing private, bounded HistoryStore."""
from contextlib import contextmanager
import fcntl
import os
import re
import secrets
import time
import threading
import json
import logging
from li.assistance_history import HistoryStore
from li.os_assistance_preferences import private_directory
from li.rc_commands import reply,invoke,INDEX,help_text
from li.haven_context import private

VALID=re.compile(r'(?:main|[0-9a-f]{16})\Z')

class Conversations:
    def init_sessions(self):
        self.session_id='main'
        self._plans={}
        self._project=None
        self._project_review=None
        self._snapshot=None
        self._turn=threading.Lock()
        self._stream=threading.local()
        self._forget_pending=None
        self._revision=0
        self._noca_busy=False

    def _folder(self,key):
        if not VALID.fullmatch(key):
            raise ValueError('Invalid conversation ID')
        return self._memory_state if key=='main' else self._memory_state/'sessions'/key

    @contextmanager
    def _lease(self,key,create=False):
        folder=self._folder(key)
        with private_directory(self._memory_state/'session-locks') as base:
            fd=os.open(key,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600,dir_fd=base)
            try:
                fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
                if key!='main' and not create and not folder.is_dir():
                    raise FileNotFoundError()
                with private_directory(folder) as directory:
                    yield directory
            finally:
                os.close(fd)

    def _select(self,key):
        self.cancel_pending()
        self._working.reset()
        self._snapshot=None
        self._plans.clear()
        self._forget_pending=None
        self._history=HistoryStore(self._folder(key))
        self.session_id=key
        self._revision+=1

    def _sync(self,retain):
        if not retain:
            if self._snapshot is not None:
                self._working.reset()
                self._snapshot=None
            return
        rows=self._history.load()
        if self._snapshot!=rows:
            self._working.reset()
            for q,a in zip(rows[::2],rows[1::2]):
                if not private(q['text']) and not private(a['text']):
                    self._working.remember(q['text'],a['text'])
            self._snapshot=rows

    def _session_command(self,name,args):
        if name=='/clear':return reply('View cleared. Saved history is unchanged.',clear_view=True)
        if name=='/history':
            with private_directory(self._memory_state/'sessions') as base:
                ids=sorted(i for i in os.listdir(base) if VALID.fullmatch(i) and os.stat(i,dir_fd=base,follow_symlinks=False).st_uid==os.getuid())
            rows=self.history()
            if rows is None:return reply('History unavailable. Check private storage.',3)
            return reply('Sessions: main '+' '.join(ids)+'\nCurrent: '+self.session_id+'\n'+'\n'.join(i['speaker']+': '+i['text'] for i in rows))
        create=name=='/new'
        key=secrets.token_hex(8) if create else args
        if not VALID.fullmatch(key):return reply(help_text(name),2)
        with self._lease(key,create):
            if name=='/forget':
                self._forget_pending=(key,time.monotonic()+60,HistoryStore(self._folder(key)).load())
                return reply('Confirm deletion of saved conversation '+key+' on this device.',confirm_forget=key)
            self._select(key)
            rows=self.history()
            if rows is None:return reply('History unavailable.',3)
            notice=('New conversation ' if create else 'Resumed ')+key
            return {**reply(notice,history=rows,clear_view=True),'message':notice}

    def forget(self,key):
        pending=self._forget_pending
        self._forget_pending=None
        if not pending or key!=pending[0] or time.monotonic()>pending[1]:
            return reply('Confirmation expired. Request deletion again.',4)
        try:
            with self._lease(key) as directory:
                if HistoryStore(self._folder(key)).load()!=pending[2]:
                    return reply('Conversation changed. Review it again.',4)
                try:os.unlink('assistance-history.json',dir_fd=directory)
                except FileNotFoundError:pass
                if key!='main':
                    # Only remove the empty session directory, never any unexpected files.
                    if os.listdir(directory):
                        with private_directory(self._memory_state/'sessions') as base:
                            os.rename(key,'.deleted-'+key,src_dir_fd=base,dst_dir_fd=base)
                    else:self._folder(key).rmdir()
                current=self.session_id==key
                if current:self._select('main')
                extra={'clear_view':True,'history':self.history()} if current else {}
                return {**reply('Deleted '+key,**extra),'message':'Deleted '+key}
        except (OSError,ValueError):
            return reply('Deletion unavailable. Check the session and try again.',3)

    def request(self,text,on_delta=None,*,allow_project=True):
        if not isinstance(text,str) or not text.strip() or len(text.encode())>4096:
            return reply('Enter a message of up to 4,096 UTF-8 bytes.',2)
        text=text.strip()
        if text.casefold() in ('/cancel','/noca cancel'):return invoke(self,text.casefold())
        if re.search(r'[\x00-\x08\x0b-\x1f\x7f]',text):
            return reply('Unsupported control character.',2)
        normalized=' '.join(text.lower().rstrip('.?!').split())
        if normalized in ('new chat','reset context','clear context','forget this conversation'):
            # Switch away from the old transcript, even if another client still has it open.
            text='/new'
        speech={'tell me noca status':'status','show noca diagnostics':'diagnostics',
                'what noca capabilities are available':'capabilities','run the supported noca test workload':'test',
                'stop the current noca operation':'cancel','noca status':'status','noca capabilities':'capabilities',
                'noca diagnostics':'diagnostics','noca test':'test','noca cancel':'cancel'}
        # Process stop before taking the turn lock, including while the worker is busy.
        # Never let the model claim that a controller operation succeeded or stopped.
        spoken=normalized.replace('’',"'")
        if spoken in ('stop','cancel','please stop','stop now','cancel now','stop please'):
            if self._noca_busy:
                return invoke(self,'/noca cancel')
            if self._turn.locked() or self._project or self._previews:
                return invoke(self,'/cancel')
            return reply('No pending operation in this client. Nothing to stop.')
        if spoken in ('stop noca','cancel noca','stop the noca test','cancel the noca test',
                      'stop noca test','noca stop','stop the current noca operation','/noca stop'):
            return invoke(self,'/noca cancel')
        if normalized in speech:text='/noca '+speech[normalized]
        elif not text.startswith('/') and re.search(r'\bnoca\b',spoken):
            if re.search(r"\b(?:no|not|never|don't|dont|wait|stop|cancel|without|avoid)\b",spoken):
                return reply('No NOCA command sent. To stop a running test, use /noca cancel.')
            return reply('NOCA can observe an isolated three-field test window. Use /noca status, /noca diagnostics, /noca capabilities, /noca test or /noca cancel. No command sent.')
        if normalized=='what capabilities are available':text='/capabilities'
        if text=='/noca cancel':return invoke(self,text)
        if self._closed or not self._turn.acquire(False):
            return reply('Window closed or busy. Wait for the current turn.',3)
        turn=secrets.token_hex(8)
        started=time.monotonic()
        self._stream.callback=on_delta
        revision=self._revision
        try:
            self._forget_pending=None
            self._project_review=None
            parts=text.split(None,1)
            name=parts[0].casefold()
            slash=text.startswith('/')
            if slash and name not in ('/goal','/memory'):
                if name in INDEX and len(parts)>1 and ' ' not in INDEX[name].syntax:
                    return reply(help_text(name),2)
                self._noca_busy=name=='/noca' and parts[1:]==['test']
                try:r=invoke(self,' '.join(parts))
                finally:self._noca_busy=False
            else:
                with self._lease(self.session_id):
                    retain=self.preferences.load().retain_conversations
                    self._sync(retain)
                    if name=='/memory' and len(parts)>1:
                        return reply(help_text(name),2)
                    if '<|' in text or '|>' in text:
                        return reply('Model control tokens cannot be submitted as messages.',2)
                    generation=self._working.generation
                    from li.rc_intent import classify
                    from li.haven_guard import guard
                    route=classify(text,self._working.export())
                    kind=route['kind']
                    if kind=='artifact':
                        if not allow_project:return reply('Drafting requires an interactive session with approvals enabled.',4)
                        if private(text) or guard(text):return reply('Remove sensitive or unsafe details before drafting.',4)
                        from li.rc_project import stage
                        r=stage(self,route['request'])
                    elif kind=='social' and route.get('response') and not guard(text):
                        r=reply(route['response'],request_state='complete')
                        r['heads']={'route':'conversation'}
                    elif kind=='explain' and not slash:
                        r=invoke(self,'/explain '+route['command'])
                    else:
                        r=self._chat(text)
                    answer=r.get('answer')
                    if (answer and not slash and not self._closed and revision==self._revision
                            and generation==self._working.generation
                            and r.get('request_state')=='complete' and not r.get('error') and r.get('state') not in ('unavailable','error','failed','refused','busy','cancelled')
                            and not r.get('actions') and not r.get('search_page')
                            and not private(text) and not private(answer)
                            and not any(i.get('source_kind') in ('text','file') for i in r.get('citations',[]) if isinstance(i,dict))):
                        self._working.remember(text,answer)
                        if retain and self.preferences.load().retain_conversations:
                            try:
                                self._history.append_exchange(text,answer)
                                self._snapshot=self._history.load()
                            except (OSError,ValueError):
                                r['history_state']='unavailable'
            for a in r.get('actions',[]):
                if isinstance(a,dict) and a.get('id') in self._previews:
                    self._plans[a['id']]=a
            self._plans={k:v for k,v in self._plans.items() if k in self._previews}
            if r.get('actions'):
                r['answer']=(r.get('answer') or 'Review required.')+'\n'+'\n'.join('/run '+a['id'] for a in r['actions'] if a.get('id') in self._plans)
            if r.get('state') in ('error','failed','unavailable','refused','busy','cancelled'):
                r['error']=True
                r.setdefault('code',130 if r['state']=='cancelled' else 3)
                if not r.get('answer'):r['answer']=r.get('message','Unavailable')+' Check /doctor or retry.'
            if r.get('error'):
                logging.getLogger('herizon.chat').warning('session=%s turn=%s state=%s cause=%s',
                    self.session_id,turn,r.get('state'),r.get('availability_cause') or r.get('code'))
            r['turn_id']=turn
            r['session_id']=self.session_id
            route=(r.get('heads') or {}).get('route','command' if slash else 'local')
            logging.getLogger('herizon.chat').info('session=%s turn=%s route=%s state=%s tokens=%s elapsed_ms=%d',
                self.session_id,turn,route,r.get('state'),r.get('usage',{}).get('completion_tokens'),(time.monotonic()-started)*1000)
            return r
        except BlockingIOError:
            return reply('This session is busy. Retry or start /new.',3)
        except FileNotFoundError:
            return reply('Session or runtime file not found. Check /history or /doctor.',3)
        except (OSError,ValueError,KeyError):
            return reply('Local request failed. Check privacy settings and /doctor, then retry.',3)
        finally:
            self._stream.callback=None
            self._turn.release()

