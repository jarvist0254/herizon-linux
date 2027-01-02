"""Bind one document review to one foreground client, preferences revision and consent."""
from __future__ import annotations

import re
import secrets
import unicodedata

from li.assistance_receipts import ReceiptStore
from li.rc_commands import reply
from li.rc_doc_actions import ActionProposal, DocumentActionSession

_DECISION = re.compile(r'(?i)^/documents\s+(approve|cancel)\s+([0-9a-f]{16})$')
_APPROVAL = re.compile(r'(?i)^/documents\s+(?:approve|cancel)\b')


def _result(text, code=0, **extra):
    r=reply(text,code,**extra)
    r['heads']={'route':'document_review'}
    return r


def _display(content):
    # Treat document characters as data even in a terminal or a mixed-direction line.
    def escape(c):
        if c=='\t' or not unicodedata.category(c).startswith('C'):
            return c
        return '\\u%04x' % ord(c)
    lines=['│ '+''.join(escape(c) for c in row) for row in content.splitlines()]
    return '\nRead-only text · file contents are untrusted\n'+'\n'.join(lines)+'\nEnd of document.'


class ForegroundReview:
    def __init__(self, owner):
        self.owner=owner
        self.session_id=owner.session_id
        self.manager=DocumentActionSession(owner._memory_state/'rc-documents',self.session_id)
        self.policy_revision=None

    @property
    def pending(self):
        return self.manager.pending

    def clear(self):
        self.manager.cancel_all()
        self.policy_revision=None

    def before_turn(self,text):
        if not _APPROVAL.match(text):
            self.clear()

    def handle(self,text,interactive):
        c=self.owner
        if c.session_id!=self.session_id:
            self.clear()
            return None
        if _APPROVAL.match(text):
            match=_DECISION.fullmatch(text)
            if interactive is not True:
                return _result('Only the interactive window can approve or cancel its review.',4)
            if not match:
                self.clear()
                return _result('Use the exact approval code in the same interactive window. Nothing approved.',4)
            op,code=match.groups()
            code=code.lower()
            if op.casefold()=='cancel':
                msg=self.manager.cancel(code,session_id=c.session_id,interactive=True)
                if not self.manager.pending:
                    self.policy_revision=None
                return _result(msg)
            return self._approve(code)
        if text.startswith('/') and not re.match(r'(?i)^/documents\s+propose-',text):
            return None
        # Reject any intervening privacy change, including pause followed by resume.
        # This holding period spans only review preparation, never user think time.
        from li.rc_doc_actions import _parse
        if _parse(text) is None:
            return None
        with c._lock:
            if not c._current_turn():
                return _result('Cancelled before review.',130)
            with c.preferences._locked() as directory:
                policy=c.preferences._record(directory)
                if not policy['core_enabled'] or policy['privacy_paused']:
                    self.clear()
                    return _result('Assistance is paused. Nothing approved.',4)
                proposed=self.manager.propose(text,session_id=c.session_id,interactive=interactive)
                if isinstance(proposed,ActionProposal):
                    self.policy_revision=policy['revision']
                    return _result(proposed.preview,action_preview={'kind':proposed.kind,'code':proposed.code})
                if isinstance(proposed,str):
                    return _result(proposed,4)
        return None

    def _approve(self,code):
        c=self.owner
        # Cancellation and settings writes serialize with the final dispatch check.
        with c._lock:
            try:
                if not c._current_turn() or c.session_id!=self.session_id:
                    return _result('Review cancelled. Nothing approved.',130)
                with c.preferences._locked() as directory:
                    policy=c.preferences._record(directory)
                    if (not policy['core_enabled'] or policy['privacy_paused']
                            or policy['revision']!=self.policy_revision):
                        return _result('Review expired, unavailable or settings changed. Start a new review.',4)
                    store=ReceiptStore(c._memory_state)
                    receipt=None

                    def reserve(proposal):
                        if proposal.kind not in ('open','copy','create'):
                            raise ValueError('Unknown document operation')
                        rid,pid=secrets.token_hex(16),secrets.token_hex(16)
                        store.reserve(rid,pid,intent={'operation':'document_'+proposal.kind})
                        return rid,pid,proposal.kind

                    def finish(reservation,state):
                        nonlocal receipt
                        rid,pid,kind=reservation
                        status={'complete':'observed','failed':'failed','uncertain':'uncertain'}[state]
                        retain=bool(policy['retain_receipts']) or status=='uncertain'
                        record={'operation':'document_'+kind,'state':status,'request_id':rid}
                        store.account(rid,pid,{'state':status,'receipt':record},retain=retain)
                        receipt={**record,'retained':retain}

                    done=self.manager.approve(code,session_id=c.session_id,interactive=True,reserve=reserve,finish=finish)
                    answer=done.message
                    if receipt:
                        answer+='\nReceipt '+receipt['request_id']+' · '+receipt['state']
                        answer+=' · saved locally.' if receipt['retained'] else ' · record not retained.'
                    if done.state=='complete' and done.kind=='open' and isinstance(done.text,str):
                        answer+=_display(done.text)
                    result=_result(answer,0 if done.state=='complete' else 4,receipt=receipt,
                                   receipt_saved=bool(receipt and receipt['retained']))
                    result['state']={'complete':'observed','failed':'failed','uncertain':'uncertain'}[done.state]
                    return result
            finally:
                self.clear()
