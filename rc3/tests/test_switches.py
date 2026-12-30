"""A failed request cannot silently select an earlier program. No real action in these tests."""
import io, os, threading, unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace
import test_goals
from li import rc_goal as goal, rc_terminal
from li.os_local_models import OwnedAssistanceModelSession

class Target(unittest.TestCase):
    setUp=test_goals.Lifecycle.setUp
    _patch=test_goals.Lifecycle._patch
    draft=test_goals.Lifecycle.draft
    ask=test_goals.Lifecycle.ask

    def implicit_blocked(self):
        for q in ('run it','run it with 9','save it','yes','review it','please test it','confirm'):
            r=self.ask(q)
            self.assertIsNotNone(r,q)
            self.assertNotIn('confirm_project',r,q)
            self.assertNotIn('Source preview:',r['answer'],q)
            self.assertFalse(self.c._goal_book.awaiting_sample,q)
            self.assertFalse(self.c._goal_book.review,q)

    def test_shell_followup_cannot_reselect_older_python(self):
        key=self.draft()
        token=self.ask('run it')['confirm_project']
        r=self.ask('Make a shell script that lists files in Downloads.')
        self.assertIsNotNone(r)
        self.assertIn('Python',r['answer'])
        self.assertIn('shell',r['answer'].lower())
        self.assertNotIn('Source preview:',r['answer'])
        self.assertEqual(1,len(self.c.calls))
        self.implicit_blocked()
        self.assertNotIn('confirm_project',self.ask('did you create the script?'))
        self.assertTrue(goal.finish(self.c,token,True)['error'])
        p=self.ask('/run '+key)
        self.assertIn('confirm_project',p)
        self.assertFalse(any(self.desktop.iterdir()))

    def test_incompatible_requests_have_an_explanation(self):
        for q in ('Write a Bash script to count words','I need a PowerShell script for a report',
                  '/goal write a JavaScript program','Please make a script in Ruby',
                  'Can you create a Java program?', 'give me a C++ program to sum two numbers',
                  'Create a script in TypeScript that prints Hello','Please write a shell script'):
            with self.subTest(q=q):
                r=self.ask(q)
                self.assertIsNotNone(r)
                self.assertIn('Python',r['answer'])
                self.assertNotIn('confirm_project',r)
        self.assertFalse(self.c.calls)

    def test_learning_creative_questions_and_negative_forms_unchanged(self):
        for q in ('What is a shell script?', 'Explain Bash', 'Do not write a PowerShell script',
                  'How do I write a Ruby program?', 'Write a movie script about Java',
                  'Tell me about JavaScript', 'What is a Python script?',
                  'Please do not create a JavaScript program'):
            self.assertIsNone(self.ask(q),q)
        self.assertFalse(self.c.calls)

    def test_language_in_data_is_not_the_target(self):
        self.ask('Make a Python script that prints the word Bash')
        self.assertTrue(self.c.calls)

    def test_gui_and_terminal_recognize_the_same_complete_repair_requests(self):
        from li.haven_guard import guard
        self.assertIsNotNone(guard('fix it'))
        for text in ('fix it','Can you fix this for me?', 'Please repair that.',
                     'could you debug it please?', 'Correct this'):
            self.assertTrue(goal.followup_command(text),text)
            self.assertIsNone(self.ask(text))
        key=self.draft()
        for text in ('fix it','Can you repair that for me?', 'Please debug this'):
            answer=self.ask(text)
            self.assertEqual(answer['project_id'],key)
            self.assertIn('What needs to change',answer['answer'])
            self.assertNotIn('confirm_project',answer)
        self.assertEqual(len(self.c.calls),1)
        for text in ('do not fix it','never repair that','fix it and run it',
                     'fix it with extra parameters','debug this: password=secret'):
            self.assertIsNone(goal.followup_command(text),text)
        self.draft()
        self.assertIn('Which project',self.ask('fix it')['answer'])
        self.assertEqual(len(self.c.calls),2)

    def test_failed_new_draft_does_not_retarget(self):
        old=self.draft()
        b=self.ask('Write a Python script to count the files in a folder')
        self.assertIn('failed',b['answer'])
        self.implicit_blocked()
        self.assertIn('failed',self.ask('did you make it?')['answer'])
        self.assertIn('Source preview:',self.ask('/review '+old)['answer'])
        self.assertIn('confirm_project',self.ask('run it'))

    def test_unsupported_change_cannot_resume_pending_brief(self):
        key=self.ask('Make a script')['project_id']
        r=self.ask('Make it a shell script instead')
        self.assertIsNotNone(r)
        self.assertIn('Python',r['answer'])
        self.implicit_blocked()
        self.ask('Read numbers and sum them.')
        self.assertFalse(self.c.calls)
        self.assertEqual(self.c._goal_book.goals[key].state,'needs requirements')
        self.assertIn('needs requirements',self.ask('/review '+key)['answer'])

    def test_failed_revision_keeps_file_but_not_implicit_permission(self):
        key=self.draft()
        old=self.c._goal_book.goals[key].product['sha']
        r=self.ask('Change it to rename my photos by date.')
        self.assertTrue(r.get('error'),r)
        self.implicit_blocked()
        self.assertIn(old,self.ask('/review '+key)['answer'])

    def test_new_goal_after_unsupported_request_gets_its_own_review(self):
        self.ask('Write a shell script.')
        key=self.draft()
        self.assertEqual(self.ask('run it')['project_id'],key)

class Inference(unittest.TestCase):
    def setUp(self):
        session=self.session=object.__new__(OwnedAssistanceModelSession)
        session._session_lock=threading.RLock()
        session._closed=False
        session.center=SimpleNamespace(model=Mock(),head_service=Mock())
        session.center.head_service.call.return_value={'predictions':{'intent':{'label':'help'}}}
        self.model=session.center.model
        self.model._last_usage={}
        self.model.guidance.return_value='A clear answer.'
        self.shown=[]
        session._rc_publish=lambda text,usage=None:self.shown.append(text) if text else None
        for name in ('li.rc_dialogue.service_help','li.topics.guidance'):
            p=patch(name,return_value=None)
            p.start()
            self.addCleanup(p.stop)

    def ask(self,text):
        return self.session.run('explain',dict(query=text))

    def test_plain_replies_do_not_start_unrelated_heads(self):
        for q in ('hi','your name?','Why does bread rise?','How should I address you?'):
            self.ask(q)
        self.assertEqual(self.model.guidance.call_count,4)
        self.session.center.head_service.call.assert_not_called()
        self.session.center.head_service.activate.assert_not_called()

    def test_grounded_help_still_uses_labels(self):
        with patch('li.manual_qrag.retrieve',return_value=[]), patch(
                'li.herizon_grounding.build_grounded_system_prompt',return_value='Give short help.') as build:
            self.ask('How do I change settings on my Linux desktop?')
            self.session.center.head_service.call.assert_called_once()
            self.assertEqual(build.call_args.args[1],{'intent':'help'})

    def test_manual_path_remains_independent(self):
        with patch('li.manual_qrag.retrieve',return_value=['text']),patch(
                'li.manual_qrag.select',return_value=('Manual answer',[])):
            self.assertEqual(self.ask('Search the manual for setup')['answer'],'Manual answer')
        self.session.center.head_service.call.assert_not_called()

    def test_same_question_is_not_published_as_an_answer(self):
        q='How might two colors blend together?'
        def generate(messages):
            if self.model.guidance.call_count==1:
                self.model._rc_publish(q[:15])
                self.model._rc_publish(q)
                return q
            return 'Mixing two pigments can produce a new color.'
        self.model.guidance.side_effect=generate
        answer=self.ask(q)
        self.assertFalse(self.shown)
        self.assertIn('pigments',answer['answer'])
        self.assertEqual(self.model.guidance.call_count,2)
        first,second=[c.args[0] for c in self.model.guidance.call_args_list]
        self.assertNotEqual(first,second)
        self.assertEqual(first[-1],second[-1])

    def test_second_echo_is_explicit_error_without_an_action(self):
        q='Describe why ice floats in water'
        self.model.guidance.return_value=q+'.'
        r=self.ask(q)
        self.assertTrue(r.get('error'))
        self.assertFalse(r['actions'])
        self.assertEqual(self.model.guidance.call_count,2)

    def test_short_answers_and_requested_repetitions_are_valid(self):
        for q in ('Basil','Repeat after me, word for word: Hello!'):
            self.model.guidance.reset_mock()
            self.model.guidance.return_value=q
            self.assertEqual(self.ask(q)['answer'],q)
            self.assertEqual(self.model.guidance.call_count,1)

class Feedback(unittest.TestCase):
    def test_waiting_status_only_for_interactive_terminal_and_only_while_waiting(self):
        stream=io.StringIO()
        stream.isatty=lambda:True
        with patch.dict(os.environ,TERM='xterm-256color'),patch('sys.stderr',stream):
            silent=rc_terminal._TerminalWait(False)
            silent.update(7)
            progress=rc_terminal._TerminalWait(True)
            progress.update(.1)
            self.assertEqual(stream.getvalue(),'')
            progress.update(2)
            progress.update(2.1)
            self.assertEqual(stream.getvalue().count('Ctrl+C'),1)
            progress.clear()
            self.assertTrue(stream.getvalue().endswith('\r\x1b[2K'))

    def test_redirected_diagnostics_are_clean(self):
        stream=io.StringIO()
        with patch('sys.stderr',stream):
            progress=rc_terminal._TerminalWait(True)
            progress.update(12)
            progress.clear()
        self.assertFalse(stream.getvalue())

if __name__=='__main__':unittest.main()
