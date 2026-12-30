"""Read-only contract tests for the normally isolated NOCA editor inspection."""
from pathlib import Path
import json
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src/opt/herizon'))
from li import rc_noca as n
from li.rc_desktop import route
from li.rc_voice_picker import CHOICES, permitted


class Editor(unittest.TestCase):
    def test_routes(self):
        for text in ('inspect the text editor with NOCA','inspect Mousepad with NOCA','NOCA editor'):
            self.assertEqual(route(text),'/noca editor')
        for text in ('never inspect the text editor with NOCA','NOCA editor /home/user/a',
                     'inspect the text editor with NOCA and save it','open my editor with NOCA'):
            self.assertNotEqual(route(text),'/noca editor')
        self.assertIn('editor',CHOICES)
        self.assertFalse(permitted('open my editor','editor'))
        self.assertFalse(permitted('editor','editor'))
        self.assertFalse(permitted('NOCA editor','editor'))
        self.assertEqual(route('open Mousepad'),'/desktop editor')

    def test_snapshot_budget_does_not_extend_actions(self):
        with patch.object(n.http.client,'HTTPSConnection') as make:
            make.return_value.getresponse.return_value.status=200
            make.return_value.getresponse.return_value.read.return_value=b'{}'
            n._get_json('/accessibility/snapshot',None,'test')
            self.assertGreater(make.call_args.kwargs['timeout'],1)
            self.assertLess(make.call_args.kwargs['timeout'],n.TIMEOUT_SECONDS)
            n._get_json('/accessibility/action',None,'test')
            self.assertEqual(make.call_args.kwargs['timeout'],1)
            self.assertEqual(make.call_count,2)

    def test_no_user_arguments(self):
        with patch.object(n,'_run') as run:
            for bad in ('editor file','editor --help','editor\nstatus','editor;test','editor /tmp/x'):
                self.assertEqual(n.query(bad)['state'],'invalid')
            run.assert_not_called()

    def test_missing(self):
        with patch.object(n,'_availability',return_value='Controller is missing.'), \
             patch.object(n.subprocess,'Popen') as spawn:
            self.assertEqual(n.query('editor')['state'],'unavailable')
            spawn.assert_not_called()
        with patch.object(n,'_availability',return_value=None), \
             patch.object(n,'_editor_available',return_value=False), \
             patch.object(n.subprocess,'Popen') as spawn:
            self.assertEqual(n.query('editor')['state'],'unavailable')
            spawn.assert_not_called()

    def test_isolation_unchanged(self):
        base=n._command()
        command=n._command(editor=True)
        self.assertEqual(base[:-1],command[:-1])
        self.assertEqual(command[-1],'--editor-worker')
        for flag in ('--clearenv','--unshare-all','--new-session','--die-with-parent'):
            self.assertIn(flag,command)
        for item in ('DISPLAY','DBUS_SESSION_BUS_ADDRESS','/home','/run/user','/root'):
            self.assertNotIn(item,command)

    def setUp(self):
        self.editor=Mock(pid=19)
        self.editor.poll.return_value=None
        self.controller=Mock()
        self.controller.poll.return_value=None
        self.root=dict(pid=19,root_id="R",root_generation=3,title=n.EDITOR_TITLE,
                       provider="linux_atspi",kind="window",bounds={"x":0})
        self.nodes=[dict(role="window",name={"value":n.EDITOR_TITLE}),dict(role="menu_bar")]
        self.nodes.extend(dict(role="menu",name={"value":name},enabled=True)
                          for name in ["File","Edit","View","PRIVATE"])
        self.state=dict(header=dict(root_id="R",root_generation=3),outline=self.nodes)

    def inspect(self):
        paths=["/accessibility/"+path for path in ("roots","snapshot","action")]
        replies=[dict(paths=dict.fromkeys(paths)),dict(ok=True,data=dict(roots=[self.root])),
                 dict(ok=True,data=dict(state=self.state))]
        with patch.object(n,"_get_json",side_effect=replies) as fetch:
            result=n._inspect_editor(None,None,self.editor,self.controller)
            self.assertEqual([call.args[0] for call in fetch.call_args_list],["/openapi.json",*paths[:2]])
            self.assertEqual(json.loads(fetch.call_args.args[-1]),dict(scope=dict(type="root",root_id="R")))
            return result

    def test_only_observed_enabled_menus(self):
        self.nodes.extend([dict(role="menu",name={"value":"Help"},enabled=False),
                           dict(role="button",name={"value":"Document"},enabled=True)])
        report=n._editor_result(self.inspect(),30)
        self.assertTrue(report["ok"])
        self.assertEqual(report["menus"],["File","Edit","View"])
        self.assertNotIn("PRIVATE",json.dumps(report))

    def test_bad_identity_or_structure(self):
        for obj,key,value in ((self.root,"pid",123),(self.root,"title","Other"),
                              (self.state["header"],"root_id","another"),
                              (self.state["header"],"root_generation",4),
                              (self.nodes[0]["name"],"value","Other"),
                              (self.nodes[1],"role","text"),
                              (self.nodes[2],"enabled",False)):
            with self.subTest(key=key,value=value), patch.dict(obj,{key:value}):
                with self.assertRaises(RuntimeError):
                    self.inspect()

    def test_timeout(self):
        process=Mock()
        process.communicate.side_effect=n.subprocess.TimeoutExpired("sandbox",18)
        digest=Mock()
        digest.hexdigest.return_value=n.CONTROLLER_SHA256
        with patch.object(n,"_availability",return_value=None), \
             patch.object(n,"_editor_available",return_value=True), \
             patch.object(n.Path,"open"), \
             patch.object(n.hashlib,"file_digest",return_value=digest,create=True), \
             patch.object(n.subprocess,"Popen",return_value=process), \
             patch.object(n,"_stop") as stop:
            self.assertEqual(n.query("editor")["state"],"timeout")
            stop.assert_called_once_with(process)
            self.assertIsNone(n._active)

    def test_receipts_fail_closed(self):
        receipt=self.inspect()
        for value in (None, [], {**receipt,"menus":["File","Edit","PRIVATE"]},
                      {**receipt,"extra":"PRIVATE"}, {**receipt,"application":"Other"},
                      {**receipt,"menus":["Edit","Edit","Edit"]}, {**receipt,"menus":[]}):
            report=n._editor_result(value,2)
            self.assertFalse(report["ok"])
            self.assertNotIn("PRIVATE",json.dumps(report))

    def test_fixture_cannot_pass_as_editor(self):
        receipt=dict(fields=list(n.FIELDS),provider='linux_atspi',verified_values=len(n.FIELDS))
        self.assertFalse(n._editor_result(receipt,0)['ok'])
        self.assertFalse(n._editor_result({'provider':'linux_atspi','controls':['fake']},0)['ok'])


if __name__=='__main__':
    unittest.main()
