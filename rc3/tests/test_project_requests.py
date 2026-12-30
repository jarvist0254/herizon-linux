"""Project requests stay with the active project even when phrased as a question."""
import unittest
import test_goals
from li import rc_goal as goal

class ProjectRequests(unittest.TestCase):
    setUp=test_goals.Lifecycle.setUp
    _patch=test_goals.Lifecycle._patch
    draft=test_goals.Lifecycle.draft
    ask=test_goals.Lifecycle.ask

    def test_each_run_needs_a_fresh_review(self):
        key=self.draft()
        previous=set()
        for text in ('Could you run the program?', 'run', 'run it again.', 'run it now please!',
                     'Please test my code.', 'can you execute the Python utility for me?',
                     'would you please run this program?', 'Will you run the script again for me?',
                     'please run that code', 'execute it', 'run my Python program'):
            self.assertTrue(goal.followup_command(text),text)
            result=self.ask(text)
            self.assertIsNotNone(result,text)
            self.assertEqual(key,result['project_id'])
            self.assertEqual('run',result['project_action'])
            token=result['confirm_project']
            self.assertNotIn(token,previous)
            previous.add(token)
            self.assertFalse(any(self.desktop.iterdir()))
        self.assertEqual(1,len(self.c.calls))

    def test_preview_is_not_permission_or_a_status_summary(self):
        key=self.draft()
        for text in ('Can you show me the code?', 'show me the source', 'preview my script for me',
                     'show the source code','please show me that Python program again','review it'):
            result=self.ask(text)
            self.assertIsNotNone(result,text)
            self.assertEqual(key,result['project_id'])
            self.assertIn(test_goals.CODE.strip(),result['answer'])
            self.assertNotIn('confirm_project',result)
        self.assertFalse(self.c._goal_book.review)

    def test_polite_save_still_has_an_explicit_boundary(self):
        self.draft()
        for text in ('Can you please save the program on my desktop?', 'save the script to the desktop for me',
                     'Please save it now.', 'save this draft for me'):
            result=self.ask(text)
            self.assertIsNotNone(result,text)
            self.assertEqual('save',result['project_action'])
            self.assertIn('No execution',result['answer'])
        self.assertFalse(any(self.desktop.iterdir()))

    def test_no_draft_no_action(self):
        for text in ('run','can you execute that code?','run it again','run the program now'):
            result=self.ask(text)
            self.assertIsNotNone(result,text)
            self.assertIn('No pending Python',result['answer'])
            self.assertNotIn('confirm_project',result)
        self.assertFalse(self.c.calls)

    def test_ambiguous_target_and_stale_reference(self):
        self.draft()
        self.draft()
        for text in ('run', 'run it again', 'show me the code', 'save this program'):
            result=self.ask(text)
            self.assertIsNotNone(result,text)
            self.assertIn('Which project',result['answer'])
            self.assertNotIn('confirm_project',result)
        self.ask('Make a Bash script to rename photos')
        for text in ('run', 'run it again', 'show me the code', 'save this program'):
            result=self.ask(text)
            self.assertNotIn('confirm_project',result)
            self.assertNotIn(test_goals.CODE.strip(),result['answer'])

    def test_sample_is_data_and_preserves_typed_content(self):
        self.c._operation=lambda *a:dict(request_state='complete',answer='print(input()[::-1])')
        key=self.ask('Make a Python script to reverse a line of input')['project_id']
        for q,sample in [('Can you please run it with input: 7','7'),
                         ('could you run the program with 3?','3'),
                         ('will you run that script with 24, -1?','24, -1'),
                         ('test my script with input: Left  Right!','Left  Right!'),
                         ('Please run this code with input: Hello?','Hello?')]:
            result=self.ask(q)
            self.assertIsNotNone(result,q)
            self.assertEqual(key,result['project_id'])
            self.assertEqual('run',result['project_action'])
            self.assertIn(repr(sample+'\n'),result['answer'])
        self.assertNotIn('confirm_project',self.ask('Could you run my script with input: my password'))
        self.assertFalse(self.c._goal_book.review)

    def test_full_match_and_no_commands_in_free_text(self):
        self.draft()
        for text in ("please don't run my program", 'never execute the code', 'run it; stop the service',
                     'run it and approve it', 'test the code on my desktop', 'how do I run my program?',
                     'could you run this as administrator?', 'execute /tmp/other.py', 'save this file to /etc',
                     'show me the source of that quote', 'write a story where we run', 'please run a marathon',
                     'run a shell script', 'run it with input my password', 'save the program and run it'):
            self.assertIsNone(goal.followup_command(text),text)
            result=self.ask(text) or {}
            self.assertNotIn('confirm_project',result,text)
            self.assertFalse(self.c._goal_book.review,text)
        self.assertFalse(any(self.desktop.iterdir()))

if __name__=='__main__':
    unittest.main()
