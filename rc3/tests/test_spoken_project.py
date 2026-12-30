"""Ordinary phrasing must reach the same review and code checks as concise commands."""
import unittest
from li import rc_artifact as art, rc_goal as goal
import test_goals


class SpokenProject(unittest.TestCase):
    setUp=test_goals.Lifecycle.setUp
    _patch=test_goals.Lifecycle._patch
    ask=test_goals.Lifecycle.ask
    draft=test_goals.Lifecycle.draft

    def test_casual_requests_open_a_review_not_an_approval(self):
        key=self.draft()
        for text in ('ok run it','Okay, could you run it for me?','go ahead and run that please',
                     'alright, test the program', 'yeah, run it now', 'please run this again'):
            with self.subTest(text=text):
                result=self.ask(text) or {}
                self.assertEqual(result.get('project_id'),key)
                self.assertEqual(result.get('project_action'),'run')
                self.assertTrue(result.get('confirm_project'))
                self.assertNotIn('saved_path',result)
        self.assertFalse(list(self.desktop.iterdir()))

    def test_prefix_never_discards_a_negative_or_condition(self):
        self.draft()
        for text in ("ok, don't run it", "yeah definitely do not save it", 'run it if safe',
                     'should I run it?', 'okay tell me how to run it', 'run it and save it',
                     'never execute this', 'only run that after I say so'):
            with self.subTest(text=text):
                self.assertIsNone(goal.followup_command(text))
                self.assertNotIn('confirm_project',self.ask(text) or {})

    def test_prompt_keeps_its_data(self):
        self.assertEqual(goal.sample_request('OK, test it with input: A  Blue Hat'),'A  Blue Hat')
        self.assertEqual(goal.sample_request('Alright run it with 8 9?'),'8 9')
        self.assertIsNone(goal.sample_request('no, run it with 7'))

    def test_informal_cancel_routes_only_complete_denials(self):
        key=self.draft()
        result=self.ask('actually, cancel that') or {}
        self.assertEqual(result.get('project_id'),key)
        self.assertIn('cancelled',result['answer'])
        self.assertNotIn('confirm_project', self.ask('run it') or {})
        for q in ('okay please cancel it','cancel the script please','never mind','actually, stop'):
            self.assertTrue(goal.cancel_request(q),q)
        for q in ('what does cancel mean?','cancel a dinner reservation','do not cancel','cancel and run it'):
            self.assertFalse(goal.cancel_request(q),q)

    def test_choice_is_scoped_to_a_requested_script(self):
        self.assertIsNone(self.ask('your call'))
        for text in ('just something simple, your call','anything simple, you decide',
                     'your call','pick something for me','whatever you want'):
            with self.subTest(text=text):
                self.c.session_id=text
                key=self.ask('make me a script')['project_id']
                r=self.ask(text) or {}
                self.assertEqual(r.get('project_id'),key)
                self.assertIn('I chose this task',r['answer'])
                self.assertNotIn('confirm_project',r)

    def test_action_with_two_drafts_needs_identification(self):
        self.draft()
        self.draft()
        r=self.ask('ok run it') or {}
        self.assertIn('Which project',r.get('answer',''))
        self.assertNotIn('confirm_project',r)


class LiteralDraft(unittest.TestCase):
    def test_obvious_mismatch_rejected_before_any_review(self):
        prompt='Can you make me a script that prints hello world?'
        for code in ('numbers=input().split()\nprint(sum(map(int,numbers)))',
                     'print("hello")','print(0+3)','print(input())','print("Hello World")',
                     'if False:\n    print("hello world")','print("hello world")\nprint(3)'):
            with self.subTest(code=code),self.assertRaises(ValueError):
                art.generate(prompt,lambda _prompt:code,lambda:False)

    def test_generates_from_model_and_keeps_requested_text(self):
        prompts=[]
        def decode(prompt):
            prompts.append(prompt)
            if len(prompts)==1:return 'print(input())'
            return 'print("Ready, Captain!")'
        data=art.generate('Write a program to display "Ready, Captain!"',decode,lambda:False)
        self.assertEqual(len(prompts),2)
        self.assertNotIn('input().split()',prompts[0])
        self.assertEqual(data['code'],'print("Ready, Captain!")\n')
        self.assertEqual(data['diagnostics']['model_status'],'generated')

    def test_quotes_and_short_text_in_a_followup(self):
        for text,want in [('make a script\nit should print the words Offline Mode','Offline Mode'),
                          ('Can you make a Python program that says “All done!”?','All done!'),
                          ("Print 'warm tea'.",'warm tea'),
                          ('write a script that prints Good Morning','Good Morning')]:
            self.assertEqual(art._literal_output(text),want,text)

    def test_transformations_are_not_literal_outputs(self):
        for task in ('print a greeting using the supplied name','print numbers one through five',
                     'print hello three times','read a name and print hello','write a script to print the average',
                     'make a script to print the word welcome three times on separate lines',
                     'print Hello and the current date','print the first line of text','print exactly 4 decimal places',
                     'given two numbers, print the larger one','write a script that prints the sum of two integers'):
            self.assertIsNone(art._literal_output(task),task)
