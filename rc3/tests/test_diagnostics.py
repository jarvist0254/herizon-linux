"""Engine diagnostics must distinguish absent assets, idle workers and failed requests."""
from pathlib import Path
import unittest,tempfile
from unittest.mock import patch
from li import qwen_runtime as qr
from li.os_local_models import LocalControllerModel
from li.os_controller import CommandCenter
from li.rc_commands import invoke

class Diagnostics(unittest.TestCase):
    def test_absent_assets_are_named_without_local_paths(self):
        with tempfile.TemporaryDirectory() as d:
            m=LocalControllerModel(Path(d)/'missing-secret.json')
            m.activate()
            try:
                with self.assertRaises(qr.LocalReplyError) as cm:m._start()
                self.assertIn('model',str(cm.exception))
                self.assertNotIn('missing-secret',str(cm.exception))
            finally:m.close()

    def test_model_budget_only_for_actual_source_prompt(self):
        from types import SimpleNamespace as Stub
        from threading import RLock
        captured=[]
        cache=[]
        process=Stub(poll=lambda:None)
        def http(path,params,**kw):
            captured.append(params['max_tokens'])
            cache.append(params['cache_prompt'])
            return {'usage':{'completion_tokens':12,'prompt_tokens':100,'unused':'x'},
                    'choices':[{'message':{'role':'assistant','content':'yes'},'finish_reason':'stop'}]}
        owner=Stub(_qwen_serial=RLock(),_lock=RLock(),_start=lambda:process,process=process,_disabled=False,_http=http)
        for system,query in ((qr.CHAT,'Python source: demo'),(qr.SOURCE_PROMPT,'hi'),(qr.SOURCE_PROMPT,'Python source: demo')):
            qr.generate(owner,[dict(role='system',content=system),dict(role='user',content=query)],1024,3,lambda x:None)
        self.assertEqual([qr.REPLY,qr.REPLY,qr.SOURCE_BUDGET],captured)
        self.assertEqual([True,True,False],cache)
        self.assertEqual(owner._last_usage,dict(completion_tokens=12,prompt_tokens=100))

    def test_model_error_diagnosis(self):
        for code,word in (('work_deadline','time'),('work_failed','local')):
            result=CommandCenter._failure({'state':'error','error':{'code':code}})
            self.assertIn(word,result['message'].casefold())
            self.assertNotIn('protocol',result['message'].lower())

    def test_status_distinguishes_process_from_session(self):
        from types import SimpleNamespace as Stub
        center=Stub(session_id='main',status=lambda:dict(ai_enabled=True,service_state='available',chat_api=2,
                    model_loaded=True,model_worker=False))
        status=invoke(center,'/status')
        self.assertIn('worker: idle',status['answer'])
        self.assertNotIn('loaded: True',status['answer'])
        center.status=lambda:dict(ai_enabled=True,service_state='available',model_loaded=True)
        self.assertIn('restart',invoke(center,'/status')['answer'].lower())

if __name__=='__main__':unittest.main()
