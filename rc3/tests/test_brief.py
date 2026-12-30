"""A purpose question needs the current brief. It must never approve or draft."""
import unittest
from unittest.mock import patch
import test_goals
from li import rc_goal as goal

class Brief(unittest.TestCase):
    setUp=test_goals.Lifecycle.setUp
    _patch=test_goals.Lifecycle._patch
    ask=test_goals.Lifecycle.ask
    draft=test_goals.Lifecycle.draft

    def test_recall_after_review_invalidates_authority(self):
        key=self.draft()
        token=self.ask("save it")['confirm_project']
        for q in ("What did I ask you to make?", "what did I ask you to build",
                  "What is this program supposed to do?", "What does my script do?",
                  "remind me what I requested for this project", "What did I want the code to do?",
                  "Can you remind me what I asked you to write?", "What’s the purpose of the script?",
                  "what were the requirements for my project?", "what should it do?"):
            value=self.ask(q)
            self.assertIsNotNone(value,q)
            self.assertEqual(key,value['project_id'])
            self.assertIn(test_goals.REQ,value['answer'])
            self.assertNotIn('confirm_project',value)
            self.assertNotIn(test_goals.CODE.strip(),value['answer'])
            self.assertNotIn(str(self.home),value['answer'])
        self.assertTrue(goal.finish(self.c,token,True)['error'])
        self.assertEqual(1,len(self.c.calls))
        self.assertFalse(any(self.desktop.iterdir()))

    def test_clarification_then_edit(self):
        key=self.ask("make a 3000 line python script")['project_id']
        self.assertIn("3000",self.ask("what did I ask you to make")['answer'])
        self.assertFalse(self.c.calls)
        self.ask("It should print the cubes of one through four.")
        with patch.object(test_goals,'CODE',"for i in range(1, 5):\n    print(i*i*i)\n"):
            self.assertFalse(self.ask("Change it to print them in a column.")['error'])
        r=self.ask("What did I ask you to write?")
        self.assertIsNotNone(r)
        self.assertEqual(key,r['project_id'])
        self.assertIn('cubes',r['answer'])
        self.assertIn('column',r['answer'])
        self.assertEqual(2,len(self.c.calls))

    def test_scope_reset_ambiguous_and_failed(self):
        q="What did I ask you to make?"
        self.assertIn('No active',self.ask(q)['answer'])
        first=self.draft()
        second=self.draft()
        value=self.ask(q)
        self.assertIn("Which project",value['answer'])
        self.assertIn('/goal status',value['answer'])
        self.assertNotIn(test_goals.REQ,value['answer'])
        self.assertIn(test_goals.REQ,self.ask('/goal status '+first)['answer'])
        self.ask('/cancel '+second)
        self.ask("Make a Bash script to move photos.")
        self.assertNotIn(test_goals.REQ,self.ask(q)['answer'])
        self.c.session_id='fresh'
        self.assertNotIn(first,self.ask(q)['answer'])
        self.assertFalse(self.c._goal_book.goals)

    def test_internal_repair_and_private_data_absent(self):
        key=self.draft()
        item=self.c._goal_book.goals[key]
        item.execution='failed'
        item.failure_kind='ZeroDivisionError'
        with patch.object(test_goals,'CODE',"for i in range(1, 5):\n    print(i*i*i)\n"):
            self.assertFalse(self.ask("fix it")['error'])
        self.assertIn('The isolated run raised',self.c.calls[-1]['query'])
        r=self.ask('what was the script supposed to do?')
        self.assertIsNotNone(r)
        self.assertNotIn('The isolated run raised',r['answer'])
        self.assertIn(test_goals.REQ,r['answer'])
        g=self.c._goal_book.goals[key]
        for bad in ["my password is marigold", "\x1b[91mmarigold", "marigold\u202e"]:
            g.request=bad
            self.assertNotIn('marigold',self.ask('what does the code do?')['answer'])

    def test_dont_intercept_general_questions(self):
        self.draft()
        self.assertIn(test_goals.REQ,self.ask('What does it do?')['answer'])
        self.assertIsNone(self.ask('What is a thermometer?'))
        self.assertIsNone(self.ask('What does it do?'))
        for q in ("what does Python do?", "What does a thermometer do?", "what did I just ask?",
                  "what does a script do?", "What did I ask you to make for dinner?",
                  "what is my project?", "what does my script do and run it now"):
            self.assertIsNone(self.ask(q),q)
        self.assertFalse(self.c._goal_book.review)
        self.assertFalse(self.c._goal_book.awaiting_sample)

    def test_explicit_selection_is_not_approval(self):
        key=self.draft()
        self.ask("run it")
        answer=self.ask("/goal status "+key)
        self.assertIn(test_goals.REQ,answer['answer'])
        self.assertFalse(self.c._goal_book.review)
        self.assertNotIn('confirm_project',answer)
        self.assertIn('Execution: not run',answer['answer'])

    def test_failed_edit_does_not_imply_accepted_change(self):
        self.draft()
        self.assertTrue(self.ask('change it to also print squares')['error'])
        value=self.ask('What did I ask you to make?')['answer']
        self.assertIn('revision failed',value)
        self.assertNotIn(test_goals.REQ,value)

    def test_example_is_attributed(self):
        example=goal._IDEAS[0]
        key=self.ask('make a script')['project_id']
        with patch.object(goal.secrets,'choice',return_value=example), patch.object(
                test_goals,'CODE',"for i in range(2, 21, 2):\n    print(i)\n"):
            self.assertFalse(self.ask('you choose')['error'])
        r=self.ask('What does that program do?')
        self.assertEqual(key,r['project_id'])
        self.assertIn('Chosen example',r['answer'])
        self.assertIn(example,r['answer'])

    def test_automatic_retry_check_error_before_operation(self):
        task='Write a Python program to read an integer and print 100 divided by that integer.'
        data=['def f(n):\n    return 100/n\nprint(f(int(input())))',
              'def f(n):\n    if n==0: raise ZeroDivisionError()\n    return 100/n\nprint(f(int(input())))',
              'n=int(input())\nif n == 0: print("undefined")\nelse: print(100/n)']
        calls=[]
        def infer(name,body):
            calls.append(body['query'])
            return dict(request_state='complete',answer=data[len(calls)-1])
        self.c._operation=infer
        key=self.ask(task)['project_id']
        item=self.c._goal_book.goals[key]
        item.execution='failed'
        item.failure_kind='ZeroDivisionError'
        result=self.ask('fix it')
        self.assertFalse(result['error'])
        self.assertEqual(len(calls),3)
        self.assertIn('only valid input reaches the calculation',calls[-1])
        self.assertIn(task,calls[-1])
        self.assertNotIn('Existing source',calls[-1])
        self.assertNotIn('confirm_project',result)
        self.assertIn('Execution: not run',result['answer'])
        with self.assertRaises(ValueError):
            goal.artifact.validate('print("error")\nexit()')
