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
from li.rc_desktop import Desktop,route as desktop_route
from li.rc_dialogue import capabilities
from li import rc_goal,rc_draft_store

VALID=re.compile(r'(?:main|[0-9a-f]{16})\Z')

class Conversations:
    def init_sessions(self):
        self.session_id='main'
        self._document_review=None
        self._plans={}
        self.desktop=Desktop(self)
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
        self._document_review=None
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
                    self._working.restore(q['text'],a['text'])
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
        with self._lease(key,create) as directory:
            if name=='/forget':
                project_links=rc_draft_store._read_index(self,directory,key=key)
                nonce=secrets.token_hex(16)
                with self._lock:
                    if not self._current_turn():return reply('Cancelled.',130)
                    self._forget_pending=(key,time.monotonic()+60,HistoryStore(self._folder(key)).load(),
                                          project_links,nonce,self._revision)
                return reply('Delete saved conversation '+key+' and its draft links? Existing files will remain.',
                             confirm_forget=key,forget_token=nonce)
            self._select(key)
            rows=self.history()
            if rows is None:return reply('History unavailable.',3)
            notice=('New conversation ' if create else 'Resumed ')+key
            return {**reply(notice,history=rows,clear_view=True),'message':notice}

    def discard_forget(self,token):
        with self._lock:
            if self._forget_pending and self._forget_pending[4]==token:
                self._forget_pending=None

    def forget(self,key,token=None):
        with self._lock:
            pending=self._forget_pending
            if not pending or key!=pending[0] or token!=pending[4]:
                return reply('Confirmation expired. Request deletion again.',4)
            self._forget_pending=None
        try:
            with self._lease(key) as directory,self._lock:
                if self._closed or self._revision!=pending[5] or time.monotonic()>pending[1]:
                    return reply('Confirmation expired. Request deletion again.',4)
                if (HistoryStore(self._folder(key)).load()!=pending[2] or
                        rc_draft_store._read_index(self,directory,key=key)!=pending[3]):
                    return reply('Conversation changed. Review it again.',4)
                for leaf in ('assistance-history.json',rc_draft_store.INDEX):
                    try:os.unlink(leaf,dir_fd=directory)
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

    def privacy_sessions(self):
        from li.rc_privacy import sessions
        return sessions(self)

    def privacy_inspect_chat(self, key):
        from li.rc_privacy import inspect_chat
        return inspect_chat(self, key)

    def privacy_delete_chat(self, key, expected):
        from li.rc_privacy import delete_chat
        return delete_chat(self, key, expected)

    def privacy_inspect_receipts(self):
        from li.rc_privacy import inspect_receipts
        return inspect_receipts(self._memory_state)

    def privacy_delete_receipts(self, expected):
        from li.rc_privacy import delete_receipts
        return delete_receipts(self._memory_state, expected)

    def _current_turn(self):
        return not self._closed and getattr(self._stream,'revision',self._revision)==self._revision

    def request(self,text,on_delta=None,*,allow_project=True,expected_revision=None):
        revision=self._revision if expected_revision is None else expected_revision
        if revision!=self._revision:
            return reply('Cancelled before dispatch.',130)
        if not isinstance(text,str) or not text.strip() or len(text.encode())>4096:
            return reply('Enter a message of up to 4,096 UTF-8 bytes.',2)
        text=text.strip()
        if (allow_project is not True and self._document_review is not None
                and self._document_review.pending):
            return reply('A document review is active in the interactive window. Nothing changed.',4)
        if text.casefold() in ('/cancel','/noca cancel'):return invoke(self,text.casefold())
        if re.search(r'[\x00-\x08\x0b-\x1f\x7f]',text):
            return reply('Unsupported control character.',2)
        normalized=' '.join(text.lower().rstrip('.?!').split())
        if normalized=='forget this conversation':
            text='/forget '+self.session_id
        elif normalized in ('new chat','reset context','clear context'):
            # Switch away from the old transcript, even if another client still has it open.
            text='/new'
        # Stop can interrupt this client's pending work, including a busy turn.
        natural_capabilities=text if capabilities(text) else None
        spoken=normalized.replace('’',"'")
        if (allow_project is True and rc_goal.cancel_request(spoken)
                and (self._noca_busy or self._turn.locked() or self._previews)):
            return invoke(self,'/noca cancel' if self._noca_busy else '/cancel')
        if allow_project is True and self._document_review and self._document_review.pending:
            decision=spoken.replace(',','')
            if rc_goal.cancel_request(spoken) or decision in (
                    'no','deny','reject','no thanks','no thank you','cancel it','non','annule'):
                return invoke(self,'/cancel')
            if decision in ('yes','yes please','confirm','approve','approved','okay','ok','run it',
                            'go ahead','do it','oui','confirme','approuve'):
                return reply('Use the exact /documents approve code from the review, or /cancel. Nothing approved.',4)
        if rc_goal.cancel_request(spoken):
            if self._noca_busy:return invoke(self,'/noca cancel')
            if self._turn.locked() or self._previews:return invoke(self,'/cancel')
            if self.desktop.pending:text='/desktop cancel'
            elif rc_goal.pending(self):text='cancel'
            else:return reply('No pending operation in this client. Nothing to stop.')
        elif self.desktop.pending and spoken in ('no','no thanks','no, thanks','no thank you','no, thank you','deny','reject'):
            text='/desktop cancel'
        elif self.desktop.pending and spoken in ('yes','confirm','approve','okay','ok','run it'):
            return reply('Use the exact /desktop approve code from your review, or /desktop cancel. Nothing approved.',4)
        elif natural_capabilities:text='/capabilities'
        else:text=desktop_route(text) or text
        if text.casefold()=='/noca cancel':return invoke(self,'/noca cancel')
        if self._closed or not self._turn.acquire(False):
            return reply('Window closed or busy. Wait for the current turn.',3)
        turn=secrets.token_hex(8)
        started=time.monotonic()
        self._stream.callback=on_delta
        self._stream.revision=revision
        try:
            with self._lock:
                if not self._current_turn():return reply('Cancelled before dispatch.',130)
                self._forget_pending=None
                if allow_project is True and self._document_review is not None:
                    self._document_review.before_turn(text)
            parts=text.split(None,1)
            name=parts[0].casefold()
            slash=text.startswith('/')
            if name!='/desktop':self.desktop.cancel()
            if '<|' in text or '|>' in text:
                return reply('Model control tokens cannot be submitted as messages.',2)
            if name in INDEX and len(parts)>1 and ' ' not in INDEX[name].syntax:
                return reply(help_text(name),2)
            if not allow_project and (name in ('/plan','/run','/save','/confirm','/refine')
                    or name=='/desktop' and parts[1:] not in ([],['active'],['status'],['cancel'],['unsupported'],['screen'],['files'])
                    or name=='/noca' and len(parts)>1 and parts[1].casefold() in ('test','editor')):
                return reply('Use an interactive session for actions and approvals.',4)
            preferences=self.preferences.load()
            if ((not preferences.core_enabled or preferences.privacy_paused) and
                    name not in ('/help','/status','/doctor','/diagnostics','/model','/settings','/exit',
                                 '/capabilities','/new','/reset','/clear','/history','/forget','/resume','/cancel')):
                self.cancel_pending()
                self._working.reset()
                self._snapshot=None
                return reply('Assistance is paused or disabled. Resume assistance in Settings and check /doctor.',3)
            # One authority for all project turns in both clients. No action or
            # approval text is added to ordinary model dialogue.
            if not self._current_turn():return reply('Cancelled before dispatch.',130)
            # A document result never enters a language model or the session history.
            # Folder grants apply only to this signed-in account and explicit commands.
            r=None
            if not preferences.privacy_paused and preferences.core_enabled:
                from li.rc_documents import handle_document_request
                from li.haven_guard import guard
                with private_directory(self._memory_state):
                    from li.rc_doc_review import ForegroundReview
                    with self._lock:
                        if self._document_review is None:
                            self._document_review=ForegroundReview(self)
                        review=self._document_review
                    r=review.handle(text,allow_project)
                    document=(handle_document_request(text, state_dir=self._memory_state/'rc-documents',
                                                      allow_changes=allow_project) if r is None else None)
                if document is not None:
                    r=reply(document)
                    r['heads']={'route':'documents'}
                elif r is None and name in ('/find','/documents'):
                    r=reply('Document lookup unavailable. No broader search was attempted.',3)
                elif r is None and not slash and not guard(text):
                    from li.rc_local_answers import answer as local_answer
                    local=local_answer(text)
                    if local is not None:
                        r=reply(local)
                        r['heads']={'route':'local_answers'}
            if r is None:
                r=rc_draft_store.handle(self,text,allow_project=allow_project)
            if preferences.privacy_paused or not preferences.core_enabled:
                natural_capabilities=None
            if r is None and slash and not natural_capabilities and name not in ('/goal','/memory'):
                self._noca_busy=name=='/noca' and len(parts)>1 and parts[1].casefold() in ('test','editor')
                try:r=invoke(self,' '.join(parts))
                finally:self._noca_busy=False
            elif r is None:
                with self._lease(self.session_id):
                    retain=preferences.retain_conversations
                    self._sync(retain)
                    generation=self._working.generation
                    if natural_capabilities:
                        # Only the ordinary question belongs in this session.
                        # The explicit slash command and paused mode remain unrecorded.
                        text=natural_capabilities
                        slash=False
                        r=invoke(self,'/capabilities')
                    else:
                        from li.rc_intent import classify
                        route=classify(text,[])
                        if route['kind']=='explain' and not slash:
                            r=invoke(self,'/explain '+route['command'])
                        else:
                            r=self._chat(text)
                    answer=r.get('answer')
                    if (answer and not slash and not self._closed and revision==self._revision
                            and generation==self._working.generation
                            and (natural_capabilities or r.get('request_state')=='complete')
                            and not r.get('error') and r.get('state') not in ('unavailable','error','failed','refused','busy','cancelled')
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
            if r.get('error') and logging.getLogger('herizon.chat').hasHandlers():
                logging.getLogger('herizon.chat').warning('session=%s turn=%s state=%s cause=%s',
                    self.session_id,turn,r.get('state'),r.get('availability_cause') or r.get('code'))
            r['turn_id']=turn
            r['session_id']=self.session_id
            if name!='/trace':
                from li.rc_trace import describe
                self._last_trace=describe(r, slash, int((time.monotonic()-started)*1000))
            route=(r.get('heads') or {}).get('route','command' if slash else 'local')
            logging.getLogger('herizon.chat').info('session=%s turn=%s requests=%s route=%s state=%s tokens=%s elapsed_ms=%d',
                self.session_id,turn,r.get('request_id') or (r.get('diagnostics') or {}).get('request_ids'),route,r.get('state'),r.get('usage',{}).get('completion_tokens'),(time.monotonic()-started)*1000)
            return r
        except BlockingIOError:
            return reply('This session is busy. Retry or start /new.',3)
        except FileNotFoundError:
            return reply('Session or runtime file not found. Check /history or /doctor.',3)
        except (OSError,ValueError,KeyError):
            return reply('Local request failed. Check privacy settings and /doctor, then retry.',3)
        finally:
            self._stream.callback=None
            del self._stream.revision
            self._turn.release()

