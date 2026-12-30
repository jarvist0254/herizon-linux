"""Repeated requests for ideas must not recycle the first generated script."""
import unittest
from unittest.mock import patch
import test_goals
from li import rc_goal as goal


class Ideas(unittest.TestCase):
    setUp=test_goals.Lifecycle.setUp
    _patch=test_goals.Lifecycle._patch
    ask=test_goals.Lifecycle.ask
    draft=test_goals.Lifecycle.draft

    def test_open_question_includes_a_way_to_delegate(self):
        response=self.ask('Make me another Python script.')
        self.assertIn('needs requirements',response['answer'])
        self.assertIn('you choose',response['answer'].lower())
        self.assertFalse(self.c.calls)

    def test_delegation_within_one_request_is_explicit(self):
        for prompt in ('I need a script. You choose what it does.', 'Make a script, surprise me!',
                       'Please make me a Python program. You decide.'):
            self.c.session_id=prompt
            response=self.ask(prompt)
            self.assertIsNotNone(response,prompt)
            self.assertIn('I chose this task',response['answer'])
            self.assertNotIn('confirm_project',response)
            self.assertIn('Python source:',self.c.calls[-1]['query'])

    def test_explicit_requirements_are_not_discarded(self):
        # The ordinary controller always returns a cube loop. Supply a valid
        # literal response for the second call, now checked for exact output.
        operation=self.c._operation
        def generate(name,data):
            reply=operation(name,data)
            if 'prints the words surprise me' in data['query']:
                reply['answer']='print("surprise me")'
            return reply
        self.c._operation=generate
        for prompt in ('Write a Python program to print cubes, you decide.',
                       'Make me a Python script that prints the words surprise me.'):
            response=self.ask(prompt)
            self.assertNotIn('I chose this task',response['answer'])
            self.assertIn(prompt,self.c.calls[-1]['query'])
            self.assertIn('Source preview:',response['answer'])
        for prompt in ('Do not write a script, surprise me','Make me a shell script, you choose',
                       'Give me a movie script, surprise me.','Tell me about a script, you pick.'):
            result=self.ask(prompt) or {}
            self.assertNotIn('I chose this task',result.get('answer',''))
        self.assertEqual(len(self.c.calls),2)

    def test_ordinary_choice_and_exhaustion(self):
        outputs=iter('print(sum(range('+str(n)+')))' for n in range(100,112))
        self.c._operation=lambda *a:dict(request_state='complete',answer=next(outputs))
        with patch.object(goal.secrets,'choice',side_effect=lambda pool:pool[0]):
            briefs=set()
            for _ in range(4):
                key=self.ask('make a script')['project_id']
                result=self.ask('you decide')
                self.assertEqual(result['project_id'],key)
                brief=result['answer'].splitlines()[0]
                self.assertIn('I chose this task',brief)
                self.assertNotIn(brief,briefs)
                briefs.add(brief)
                self.assertIn('cancelled',self.ask('cancel')['answer'])
            self.ask('make a script')
            result=self.ask('surprise me')
            self.assertIn('example input',result['answer'])
            self.assertNotIn('Source preview:',result['answer'])
            self.assertNotIn('confirm_project',self.ask('run it'))
            self.c.session_id='another conversation'
            self.ask('make a script')
            self.assertIn('I chose this task',self.ask('surprise me')['answer'])

    def test_a_model_repeating_the_same_script_cannot_offer_it_again(self):
        self.ask('make a script')
        first=self.ask('you choose')
        self.assertIn('Source preview:',first['answer'])
        self.ask('cancel')
        self.ask('make a script')
        self.c._operation=lambda *a:dict(request_state='complete',answer='# renamed\n'+test_goals.CODE)
        again=self.ask('you choose')
        self.assertNotIn('Source preview:',again['answer'])
        self.assertIn('repeat',again['answer'].lower())
        self.assertNotIn('confirm_project',self.ask('run it'))
        self.assertFalse(any(self.desktop.iterdir()))

    def test_no_direct_draft_on_noninteractive_or_declined_request(self):
        result=goal.handle(self.c,'Make a script, surprise me.',allow_project=False)
        self.assertTrue(result['error'])
        self.assertFalse(self.c.calls)
        self.ask('make a script')
        self.ask('make a script')
        response=self.ask('you choose')
        self.assertIn('Which project?',response['answer'])
        self.assertFalse(self.c.calls)

if __name__=='__main__':
    unittest.main()
