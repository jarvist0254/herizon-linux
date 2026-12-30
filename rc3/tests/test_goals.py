"""Run with PYTHONPATH=src/opt/herizon python3 -m unittest discover -s tests -p 'test_goal*.py'."""
import os
import sys
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from li import rc_goal as goal, rc_artifact as art

REQ = 'Write a Python script called cubes.py that prints cubes of 1 through 4'
CODE = 'for n in range(1, 5):\n    print(n ** 3)\n'


class Controller:
    def __init__(self):
        self.session_id = 'first'
        self._stream = SimpleNamespace(callback=None)
        self._stop_goal = threading.Event()
        self.calls = []

    def _operation(self, name, data):
        self.calls.append(data)
        return dict(request_state='complete', answer=CODE)


class Lifecycle(unittest.TestCase):
    def _patch(self,ctx):
        ctx.start()
        self.addCleanup(ctx.stop)

    def setUp(self):
        self.c = Controller()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.desktop = self.home / 'Desktop'
        self.desktop.mkdir()
        self._patch(patch.dict(os.environ, HOME=str(self.home), XDG_CONFIG_HOME=str(self.home)))
        if sys.platform == 'win32':
            def private_path(code, name):
                path = self.home / ('private-' + str(len(self.c.calls)) + '.py')
                path.write_bytes(code.encode())
                return path
            self._patch(patch('li.rc_project.publish_path', private_path))
            self._patch(patch('li.rc_project.desktop', return_value=self.desktop))

    def ask(self, text):
        return goal.handle(self.c, text)

    def draft(self):
        r = self.ask(REQ)
        self.assertIn('project_id', r, r)
        self.assertIn(CODE.strip(), r['answer'])
        self.assertTrue(self.c.calls[-1]['query'].startswith('Python source:'))
        self.assertIn(REQ, self.c.calls[-1]['query'])
        return r['project_id']

    def test_clarify(self):
        r = self.ask('make me a 3000 line python script')
        self.assertIn('3000', r['answer'])
        self.assertIn('?', r['answer'])
        self.assertFalse(self.c.calls)
        self.assertNotIn('confirm_project', self.ask('confirm'))
        self.assertIn('3000', self.ask('did you make the python script?')['answer'])
        self.assertFalse(self.c.calls)

    def test_large_then_small(self):
        key = self.ask('write a 3,000-line python script')['project_id']
        r = self.ask('It should calculate cubes of numbers 1 through 4')
        self.assertEqual(key, r['project_id'])
        self.assertIn('3000', r['answer'])
        self.assertIn('2 lines', r['answer'])
        self.assertNotIn('complete', r['answer'].lower())
        self.assertNotEqual(key, self.draft())

    def test_no_shadow(self):
        for q in ['What is your name?', 'Explain Python scripts', '/goal plan a Linux migration',
                  '/run os-action', 'How do I run a script?', '/goal resume 2026122512121200-1234abcd']:
            self.assertIsNone(self.ask(q), q)

    def test_permissions(self):
        key = self.draft()
        self.assertNotIn('confirm_project', self.ask('yes'))
        self.assertFalse(list(self.desktop.iterdir()))
        self.assertNotIn('confirm_project', self.ask('/review '+key))
        self.assertTrue(goal.finish(self.c, key, True)['error'])
        token = self.ask('/save '+key)['confirm_project']
        self.assertFalse(goal.finish(self.c, token, False).get('saved_path'))
        self.assertTrue(goal.finish(self.c, token, True)['error'])
        self.assertFalse(list(self.desktop.iterdir()))

    def test_ambiguous_and_wrong(self):
        key = self.draft()
        self.draft()
        self.assertNotIn('confirm_project', self.ask('run it'))
        self.assertTrue(self.ask('/save bogus')['error'])
        self.assertIn('confirm_project', self.ask('/run '+key))
        self.assertNotIn('confirm_project', self.ask('confirm'))
        self.assertFalse(list(self.desktop.iterdir()))

    def test_expiry_session_cancel(self):
        key = self.draft()
        token = self.ask('save it')['confirm_project']
        with patch('li.rc_goal.time.monotonic', return_value=10**15):
            self.assertTrue(goal.finish(self.c, token, True)['error'])
        self.assertFalse(goal.pending(self.c))
        key = self.draft()
        token = self.ask('/run '+key)['confirm_project']
        self.c.session_id = 'second'
        self.assertTrue(goal.finish(self.c, token, True)['error'])
        self.assertNotIn(key, self.ask('/goals')['answer'])
        self.draft()
        goal.cancel(self.c)
        self.assertFalse(goal.pending(self.c))

    @unittest.skipUnless(sys.platform == 'linux', 'Linux file identity and link semantics')
    def test_save_collision(self):
        key = self.draft()
        target = self.desktop / 'cubes.py'
        token = self.ask('/save '+key)['confirm_project']
        target.write_text('existing')
        self.assertTrue(goal.finish(self.c, token, True)['error'])
        self.assertEqual('existing',target.read_text())
        target.unlink()
        token = self.ask('/save '+key)['confirm_project']
        result = goal.finish(self.c, token, True)
        self.assertEqual(str(target), result['saved_path'])
        self.assertEqual(target.read_text(),CODE)
        self.assertEqual(target.stat().st_mode & 0o777,0o600)
        self.assertIn(str(target),self.ask('did you make the python script?')['answer'])
        self.assertTrue(goal.finish(self.c,token,True)['error'])

    @unittest.skipUnless(sys.platform == 'linux' and shutil.which('bwrap'), 'installed sandbox')
    def test_isolated(self):
        key = self.draft()
        token = self.ask('/run '+key)['confirm_project']
        result = goal.finish(self.c, token, True)
        self.assertIn('1\n8\n27\n64',result['answer'])
        self.assertFalse(list(self.desktop.iterdir()))



    def test_clarification_continuation_and_scope(self):
        for text in ('write me a 3k line Python utility', 'build a huge python program'):
            r = self.ask(text)
            self.assertIn('?',r['answer'])
            self.assertFalse(self.c.calls)
            self.ask('/cancel '+r['project_id'])
        g = self.ask('make me a 3000 line program in Python')
        r = self.ask('make it a script that prints cubes from 1 to 4')
        self.assertEqual(g['project_id'],r['project_id'])
        self.assertIn('3000',r['answer'])

    def test_independent_followups(self):
        self.ask('make a Python utility')
        for q in ('write a poem about rivers', 'I want to know about Paris', 'a question about dinner'):
            self.assertIsNone(self.ask(q),q)
        self.assertFalse(self.c.calls)

    def test_waiting_replies_explain_why_the_requested_action_cannot_happen(self):
        first=self.ask('make me a 3000 line Python script')
        actions=[self.ask(q) for q in ('confirm','did you make the python script?','run it','save it')]
        for result in actions:
            self.assertIn(first['project_id'],result['answer'])
            self.assertIn('3000',result['answer'])
            self.assertNotIn('confirm_project',result)
        self.assertEqual(5,len({r['answer'] for r in [first,*actions]}))
        self.assertIn('approve',actions[0]['answer'].lower())
        self.assertIn('no draft',actions[1]['answer'].lower())
        self.assertIn('run',actions[2]['answer'].lower())
        self.assertIn('save',actions[3]['answer'].lower())
        self.assertFalse(self.c.calls)

    def test_fix_failure_does_not_replay_input_output_or_approval(self):
        values=iter(('print(100 / int(input()))','n=int(input())\nprint(100 / n if n else "undefined")'))
        def infer(operation,data):
            self.c.calls.append(data)
            return dict(request_state='complete',answer=next(values))
        self.c._operation=infer
        key=self.ask('make a Python program that reads a number and prints 100 divided by it')['project_id']
        token=self.ask('run it with 0.000')['confirm_project']
        with patch.object(art,'run_reviewed',side_effect=art.ProgramFailure('ZeroDivisionError','private-err 0.000')) as run:
            failed=goal.finish(self.c,token,True)
            self.assertTrue(failed['error'])
            revised=self.ask('fix it')
            self.assertEqual(1,run.call_count)
        self.assertEqual(key,revised['project_id'])
        self.assertIn('Revision 2',revised['answer'])
        self.assertIn('not run',revised['answer'])
        self.assertNotIn('confirm_project',revised)
        self.assertIn('ZeroDivisionError',self.c.calls[-1]['query'])
        self.assertNotIn('private-err',self.c.calls[-1]['query'])
        self.assertNotIn('0.000',self.c.calls[-1]['query'])
        self.assertTrue(goal.finish(self.c,token,True)['error'])
        self.assertNotIn('confirm_project',self.ask('run it'))
        self.assertIn('confirm_project',self.ask('run it with 9'))

    def test_repair_is_not_unchecked_generation(self):
        self.assertIsNone(self.ask('fix it'))
        key=self.draft()
        self.assertIn(key,self.ask('can you fix it?')['answer'])
        self.assertEqual(len(self.c.calls),1)
        token=self.ask('run it')['confirm_project']
        with patch.object(art,'run_reviewed',side_effect=RuntimeError('Sandbox unavailable')):
            self.assertTrue(goal.finish(self.c,token,True)['error'])
        self.assertNotIn("confirm_project",self.ask("fix it"))
        self.assertEqual(len(self.c.calls),1)
        self.draft()
        self.assertIn('Which project',self.ask('fix it')['answer'])
        self.assertEqual(len(self.c.calls),2)
        self.c.desktop=SimpleNamespace(pending=True)
        self.assertNotIn('confirm_project',self.ask('fix it'))
        self.assertEqual(len(self.c.calls),2)

    def test_no_silent_unsupported_multiline_program(self):
        r=self.ask('Write a Python program to read two integers on separate lines and print the larger one')
        self.assertIn('one line',r['answer'].lower())
        self.assertNotIn('Source preview:',r['answer'])
        self.assertFalse(self.c.calls)

    def test_one_line_contract_rejects_repeated_reads_and_scalar_parse(self):
        for text in ['Read two integers on the same line and print the larger number.',
                     'Read a pair of numbers separated by spaces and print their sum.',
                     'Take three space-separated integers and print the smallest.']:
            for raw in ('a=int(input().strip())\nb=int(input())\nprint(max(a,b))',
                        'print(int(input()))',
                        'print(max(int(input()) for _ in range(2)))'):
                with self.subTest(text=text,raw=raw):
                    with self.assertRaisesRegex(ValueError,'one line'):
                        art._purpose(raw,text)
            art._purpose('s=input().strip()\nnums=list(map(int,s.split()))\nprint(max(nums))',text)
            art._purpose('print(max(int(x) for x in input().split()))',text)

    def test_input_contract_survives_retry_and_preserves_commas(self):
        queries=[]
        answers=iter(['a=int(input())\nb=int(input())\nprint(a+b)',
                      'print(sum(map(int,input().split(","))))'])
        def infer(prompt):
            queries.append(prompt)
            return next(answers)
        code=art.generate('Read two comma-separated integers on one line and print the sum.',
                          infer,lambda:False)['code']
        self.assertEqual(len(queries),2)
        self.assertTrue(all('one line' in q and 'comma' in q and 'once' in q for q in queries))
        self.assertEqual(1,code.count('input()'))

    def test_one_line_contract_does_not_override_output_or_constants(self):
        art._purpose('n=int(input())\nprint(n,2*n,sep="\\n")',
                     'Read a number and print two numbers on separate lines.')
        art._purpose('print(sum(range(1,101)))','Print the sum of all integers from 1 to 100.')
        art._purpose('print(input().upper())','Read one line of text and output uppercase.')

    @unittest.skipUnless(sys.platform=='linux','real bwrap required')
    def test_failed_program_exposes_only_fixed_error_type_to_repair(self):
        with self.assertRaises(art.ProgramFailure) as raised:
            art.run_reviewed('print(3 / int(input()))',[([], '0\n', ())],lambda: False)
        self.assertEqual(raised.exception.kind,'ZeroDivisionError')

    def test_delimited_input_does_not_suggest_the_wrong_parser(self):
        original='Write a Python script to read three comma-separated integers and print the sum.'
        for stage,req in enumerate([original,original+'\nRevision: Print the minimum instead.',
                                     'Read two integers and print their sum.\nRevision: Use commas instead.']):
            seen=[]
            outputs=iter(('print(sum(map(int,input().split())))',
                          'print(sum(map(int,input().split(","))))'))
            def gen(q):
                seen.append(q)
                return next(outputs)
            art.generate(req,gen,lambda:False)
            self.assertEqual(len(seen),2)
            for prompt in seen:
                self.assertIn("input().split(',')",prompt)
                self.assertNotIn('input().split()',prompt)
            with self.assertRaisesRegex(ValueError,'comma'):
                art._purpose('line=input().strip()\nprint(sum(map(int,line.split())))',req)
            art._purpose('print(sum(map(int,input().replace(",", " ").split())))',req)
            art._purpose('s=input().strip()\nprint(sum(map(int,s.split(","))))',req)
        self.assertEqual('space',art.input_layout(original+'\nRevision: Separate the inputs with spaces instead.'))
        self.assertEqual('comma',art.input_layout(original+'\nRevision: Print the results separated by spaces instead.'))
        art._purpose('print(sum(map(int,input().split())))','Read two tab-separated integers and print their sum.')

    def test_repair_cannot_just_raise_the_error_again(self):
        task='Read an integer from input and print 100 divided by it.\nRevision: The isolated run raised ZeroDivisionError. Print a message and finish normally.'
        with self.assertRaisesRegex(ValueError,'raise'):
            art._purpose('n=int(input())\nif n==0:\n    raise ZeroDivisionError("zero")\nprint(100/n)',task)
        art._purpose('n=int(input())\nprint("Cannot divide by zero" if not n else 100/n)',task)
        art._purpose('try:\n    print(100/int(input()))\nexcept ZeroDivisionError:\n    print("undefined")',task)

    def test_repair_does_not_print_implicit_none(self):
        task='Read an integer and print 100 divided by it.\nRevision: The isolated run raised ZeroDivisionError. Display a helpful message and finish normally.'
        body='def divide(n):\n    if not n:\n        print("undefined")\n        return\n    return 100/n\n'
        main='value=divide(int(input()))\nprint(value)'
        fixed=body.replace('print("undefined")\n        return','return "undefined"')+main
        for bad in (body+main, body.replace('return\n','return None\n')+'print(divide(int(input())))'):
            prompts=[]
            def infer(prompt):
                prompts.append(prompt)
                return bad if len(prompts)==1 else fixed
            product=art.generate(task,infer,lambda:False,prior='print(100/int(input()))')
            self.assertEqual(product['code'].strip(),fixed)
            self.assertEqual(len(prompts),2)
            self.assertIn("None",prompts[1])
        art._purpose(body+'value=divide(int(input()))\nif value is not None:\n    print(value)',task)
        art._purpose(body.replace('return 100/n','print(100/n)')+'divide(int(input()))',task)
        art._purpose('try:\n    n=int(input())\n    if not n:\n        raise ValueError("zero")\n    print(100/n)\nexcept ValueError:\n    print("undefined")',task)

    def test_numeric_check_does_not_conflate_casts_inside_branches(self):
        art._purpose('x=input()\nif x:\n    x=float(x)\n    print(x/2)', 'Read input and print half')

    def test_ambiguous_requirements(self):
        first = self.ask('make a 3000 line Python program')['project_id']
        self.ask('write another Python script')
        r = self.ask('It should print the sum of two numbers')
        self.assertFalse(self.c.calls)
        self.assertIn('which',r['answer'].lower())
        self.assertIn(first,r['answer'])

    def test_run_input_and_failure(self):
        self.c._operation = lambda *a:dict(request_state='complete',answer='print(int(input()) * 5)')
        key = self.ask('make a python utility that multiplies the input by five')['project_id']
        r = self.ask('/run '+key+' 7')
        self.assertIn('7',r['answer'])
        with patch.object(art,'run_reviewed',side_effect=RuntimeError('Sandbox timed out')):
            out = goal.finish(self.c,r['confirm_project'],True)
        self.assertTrue(out['error'])
        self.assertIn('Sandbox timed out',out['answer'])
        self.assertIn('failed',self.ask('did you run the script?')['answer'])
        self.assertFalse(list(self.desktop.iterdir()))

    def test_retargeted_review_and_stale_ids(self):
        key = self.draft()
        token = self.ask('/save '+key)['confirm_project']
        self.c._goal_book.goals[key].product['dest'] = self.desktop/'other.py'
        with patch('li.rc_project.save_reviewed') as save:
            self.assertTrue(goal.finish(self.c,token,True)['error'])
            save.assert_not_called()
        self.assertFalse(list(self.desktop.iterdir()))

    def test_other_pending_action(self):
        self.assertIn('No pending',self.ask('run it')['answer'])
        self.draft()
        self.ask('run it')
        self.c.desktop = SimpleNamespace(pending=True)
        self.assertNotIn('confirm_project',self.ask('yes'))
        self.assertNotIn('confirm_project',self.ask('run it'))

    def test_wrong_run_id(self):
        self.draft()
        self.assertTrue(self.ask('/run p-000000000000')['error'])
        self.assertNotIn('confirm_project',self.ask('/confirm p-000000000000'))

    def test_negation(self):
        key = self.draft()
        tok = self.ask('/save '+key)['confirm_project']
        self.assertIn('approved',self.ask("don't save it")['answer'].lower())
        self.assertTrue(goal.finish(self.c,tok,True)['error'])
        self.assertFalse(list(self.desktop.iterdir()))

    def test_non_boolean_rejected(self):
        key = self.draft()
        token = self.ask('/run '+key)['confirm_project']
        with patch.object(art,'run_reviewed',side_effect=AssertionError('must not run')) as run:
            self.assertTrue(goal.finish(self.c,token,'yes')['error'])
            run.assert_not_called()

    @unittest.skipUnless(sys.platform == 'linux', 'Linux symlinks')
    def test_swapped_desktop_and_private_symlink(self):
        key = self.draft()
        token = self.ask('/save '+key)['confirm_project']
        self.desktop.rename(self.home/'older')
        self.desktop.mkdir()
        self.assertTrue(goal.finish(self.c,token,True)['error'])
        self.assertFalse(list(self.desktop.iterdir()))
        p = self.c._goal_book.goals[key].product['path']
        p.rename(p.with_suffix('.old'))
        p.symlink_to(p.with_suffix('.old'))
        self.assertTrue(self.ask('/run '+key)['error'])

    def test_no_implicit_write_and_replay(self):
        key = self.draft()
        a = self.ask('run it')
        self.assertEqual('run',a['project_action'])
        b = self.ask('yes')
        self.assertEqual('run',b['project_action'])
        self.assertNotEqual(a['confirm_project'], b['confirm_project'])
        self.assertTrue(goal.finish(self.c,a['confirm_project'],True)['error'])
        r = self.ask('/save '+key)
        self.assertIsNone(self.ask('How many moons does Mars have?'))
        self.assertTrue(goal.finish(self.c,r['confirm_project'],True)['error'])
        self.assertFalse(list(self.desktop.iterdir()))
        self.assertNotIn('confirm_project',goal.handle(self.c,'save it',allow_project=False))

    def test_failed_backend(self):
        self.c._operation = lambda *a:dict(request_state='failed',answer=CODE)
        r=self.ask(REQ)
        self.assertTrue(r['error'])
        self.assertIn('/doctor',r['answer'])
        self.assertFalse(goal.pending(self.c))
        self.assertFalse(list(self.desktop.iterdir()))

    def test_untrusted_text(self):
        for q in ('write me a Python program called ../oops.py to print cubes',
                  'write a Python script to print my password', 'make a python program named /tmp/a.py'):
            self.assertTrue(self.ask(q)['error'],q)
        self.assertFalse(self.c.calls)

    def test_run_prompts_for_sample(self):
        self.c._operation = lambda *a:dict(request_state='complete',answer='print(input()[::-1])')
        key = self.ask('Make a Python script to reverse a line of input')['project_id']
        for text in ('run it','/run '+key):
            out = self.ask(text)
            self.assertNotIn('confirm_project',out)
            self.assertIn('/run '+key,out['answer'])
            self.assertIn('input',out['answer'])
        for text,sample in [('run it with 7','7'),('run it with input Hello World!','Hello World!'),
                           ('/run '+key+' Hello  World!','Hello  World!')]:
            out = self.ask(text)
            self.assertEqual('run',out['project_action'])
            self.assertIn(repr(sample+'\n'),out['answer'])
        self.assertNotIn('confirm_project',self.ask('run it with input my password'))
        self.assertFalse(list(self.desktop.iterdir()))

    def test_sample_reply_allows_csv_or_labeled_text_only_while_waiting(self):
        self.c._operation = lambda *a:dict(request_state='complete',answer='print(input()[::-1])')
        self.ask('Make a Python script to reverse a line of input')
        for line,want in [('8, 2,-4','8, 2,-4'),('input: Red, blue!','Red, blue!'),('sample: 42','42')]:
            self.assertIsNone(self.ask(line))
            self.ask('run it')
            result=self.ask(line)
            self.assertEqual('run',result['project_action'])
            self.assertIn(repr(want+'\n'),result['answer'])
            self.assertTrue(result['confirm_project'])
            self.ask('review it')
        self.ask('run it')
        self.assertIsNone(self.ask('what is your name?'))
        self.ask('run it')
        self.assertNotIn('confirm_project',self.ask('input: my password'))
        self.assertFalse(list(self.desktop.iterdir()))

    def test_stdin_detection(self):
        for source in ('print(input())','import sys as s\nprint(s.stdin.read())',
                       'from sys import stdin as f\nprint(f.readline())'):
            self.assertTrue(art.needs_input(source))
        self.assertFalse(art.needs_input("print('input()')"))

    def test_same_pending_noun_phrase(self):
        for follow in ('a python script that reverses the input','a tip calculator'):
            key = self.ask('make a 3000 line script')['project_id']
            ans = self.ask(follow)
            self.assertEqual(key,ans['project_id'])
            self.assertIn('3000',ans['answer'])
            self.assertIn(follow,self.c.calls[-1]['query'])
            self.ask('/cancel '+key)

    def test_refinement_invalidates_review_without_granting_authority(self):
        key = self.draft()
        token = self.ask('/save '+key)['confirm_project']
        self.assertTrue(self.ask('/goal refine '+key+' remember my password')['error'])
        self.assertTrue(goal.finish(self.c,token,True)['error'])
        self.assertTrue(goal.handle(self.c,'/goal refine '+key+' add four more',allow_project=False)['error'])
        reviewed=self.ask('/run '+key)
        r=self.ask('/goal refine '+key+' add four more')
        self.assertEqual(key,r['project_id'])
        self.assertNotIn('confirm_project',r)
        self.assertTrue(goal.finish(self.c,reviewed['confirm_project'],True)['error'])
        self.assertFalse(list(self.desktop.iterdir()))

    def test_ambiguous_stdin_and_noun_phrase(self):
        a = self.ask('make me a 3000-line Python script')['project_id']
        b = self.ask('write me a 45-line Python program')['project_id']
        self.assertIn('Which project',self.ask('a tip calculator')['answer'])
        self.assertFalse(self.c.calls)
        self.ask('/cancel '+b)
        r=self.ask('a 20-line python script that reverses the input')
        self.assertEqual(a,r['project_id'])
        self.assertIn('20 lines',r['answer'])
        self.assertNotIn('3000 lines',r['answer'])
        self.draft()
        self.assertNotIn('confirm_project',self.ask('run it with 7'))

    @unittest.skipUnless(sys.platform == 'linux','Linux saved goals')
    def test_legacy_listing_explicit_only(self):
        with patch('li.haven_goals.run',return_value='legacy listing') as old:
            self.ask('/goals')
            self.ask('/goal list')
            old.assert_not_called()
            self.assertEqual(self.ask('/goal list saved')['answer'],'legacy listing')
            old.assert_called_once_with('/goal list',None)

    @unittest.skipUnless(sys.platform == 'linux' and shutil.which('bwrap'),'installed sandbox')
    def test_natural_sample_end_to_end(self):
        self.c._operation = lambda *a:dict(request_state='complete',answer='print(input()[::-1])')
        self.ask('make a python script to reverse a line of input')
        self.assertNotIn('confirm_project',self.ask('run it'))
        r = self.ask('run it with input Hello World!')
        token = r['confirm_project']
        self.assertIn('!dlroW olleH',goal.finish(self.c,token,True)['answer'])
        self.assertTrue(goal.finish(self.c,token,True)['error'])
        self.assertFalse(list(self.desktop.iterdir()))

    def test_revision_progress(self):
        key = self.ask('make a 3000 line python script to print cubes')['project_id']
        self.c._operation = lambda *a:dict(request_state='complete',answer='for i in range(5):\n    v=i**3\n    print(v)')
        r = self.ask('/goal refine '+key+' also print cubes of zero')
        self.assertEqual(r['project_id'],key)
        self.assertIn('3000',r['answer'])
        self.assertIn('3 lines',r['answer'])
        self.assertIn('2 lines',r['answer'])
        self.assertIn('confirm_project',self.ask('run it'))
        self.c._operation = lambda *a:dict(request_state='failed',answer='')
        self.assertTrue(self.ask('refine it to also print squares')['error'])
        self.assertIn('3 lines',self.ask('/review '+key)['answer'])
        self.assertIn('confirm_project',self.ask('run it'))

    def test_latest_and_archived(self):
        self.assertEqual(self.ask('/goals')['answer'],self.ask('/goal list')['answer'])
        old = self.ask('create a 3000-line Python script to print cubes')['project_id']
        self.assertNotIn('Scope still open',self.ask('/cancel '+old)['answer'])
        latest = self.draft()
        self.assertTrue(self.ask('did you make the python script?')['answer'].startswith(latest))
        self.assertEqual(self.ask('/goals')['answer'],self.ask('/goal list')['answer'])
        with patch('li.rc_goal.time.monotonic',return_value=10**15):
            self.assertNotIn('/goal refine',self.ask('/goals')['answer'])

    def test_legacy_recipe_fallthrough(self):
        self.assertIsNone(self.ask('/goal write a Bash system health report with JSON output'))
        self.assertIsNone(self.ask('/goal status 2026122512121200-1234abcd'))
        self.assertIsNone(self.ask('/goal resume 2026122512121200-1234abcd'))

    def test_echoed_revision_keeps_old_source_out_of_implicit_review(self):
        key=self.draft()
        result=self.ask('Change it to print squares instead')
        self.assertTrue(result.get('error'),result)
        self.assertIn('Revision failed',result['answer'])
        self.assertNotIn('confirm_project',self.ask('run it'))
        self.assertIn(CODE.strip(),self.ask('/review '+key)['answer'])
        self.assertIn('confirm_project',self.ask('run it'))

    def test_revision_keeps_goal_identity(self):
        key = self.draft()
        # Supply real revised source. The default stub repeats the cube program,
        # which is a failed edit and must never be offered as the new program.
        def revised(name,data):
            self.c.calls.append(data)
            return dict(request_state='complete',answer=CODE.replace('** 3','** 2'))
        self.c._operation=revised
        updated = self.ask('Change it to print squares instead')
        self.assertFalse(updated.get('error'),updated)
        self.assertIn('** 2',updated['answer'])
        self.assertIn('Revision 2',updated['answer'])
        self.assertEqual(updated['project_id'],key)
        self.assertIn('squares',self.c.calls[-1]['query'])
        self.assertIn('cubes',self.c.calls[-1]['query'])
        self.assertIn(key,self.ask('/goals')['answer'])
        self.assertIn('confirm_project',self.ask('run it'))

    def test_explicit_limits(self):
        r = self.ask('Write a Python script under 100 lines that prints cubes')
        self.assertIn('under 100 lines',r['answer'])
        self.assertNotIn('Scope still open',r['answer'])
        self.assertIn('Scope still open', self.ask('write a python script of at least 10 lines that prints cubes')['answer'])

    def test_cancel_and_change_detection(self):
        key = self.draft()
        r = self.ask('/run '+key)
        path=self.c._goal_book.goals[key].product['path']
        path.write_bytes(b'print(123)')
        self.assertTrue(goal.finish(self.c,r['confirm_project'],True)['error'])
        self.ask('/cancel '+key)
        self.assertFalse(goal.pending(self.c))
        self.assertNotIn('confirm_project',self.ask('yes'))

    def test_slash_and_old_recipes(self):
        self.assertIsNone(self.ask('/goal create a Python script to inventory files and report duplicates as CSV'))
        r=self.ask('/goal generate a Python script that prints cubes from one to four')
        self.assertTrue(r['project_id'])
        self.assertEqual('run',self.ask('/run '+r['project_id']+' sample')['project_action'])

    @unittest.skipUnless(sys.platform == 'linux' and shutil.which('bwrap'), 'installed sandbox')
    def test_existing_utilities_in_sandbox(self):
        for name in ['word counter','task report','unit converter','multiplication quiz']:
            key = self.ask('make a Python '+name)['project_id']
            r = goal.finish(self.c,self.ask('/run '+key)['confirm_project'],True)
            self.assertFalse(r['error'],r)
        self.assertFalse(list(self.desktop.iterdir()))

class Validation(unittest.TestCase):
    def test_unconverted_input_is_not_a_numeric_operand(self):
        req='Write a Python program that takes input and multiplies it by 2.54.'
        bad="def scale(length):\n    return length * 2.54\nn=input().strip()\nprint(scale(n))"
        fixed=bad.replace('n=input().strip()','n=float(input())')
        prompts=[]
        def infer(prompt):
            prompts.append(prompt)
            return bad if len(prompts)==1 else fixed
        with patch('subprocess.Popen',side_effect=AssertionError):
            p=art.generate(req,infer,lambda:False)
        self.assertEqual(len(prompts),2)
        self.assertIn('float',prompts[-1])
        self.assertEqual(p['code'].strip(),fixed)
        for raw in ('print(input()/2)', 'v=input().strip()\nprint(v-2)', 'print(1.25 * input())'):
            with self.subTest(raw=raw),self.assertRaises(ValueError):
                art.generate(req,lambda _:raw,lambda:False)

    def test_numeric_operand_check_retains_valid_text_and_casts(self):
        for source in ('print(input()*3)', 'print(input()+"!")', 'print(len(input())*1.2)',
                       'x=input()\nx=float(x)\nprint(x/2)', 'def calc(x):\n    return float(x) * 2.54\nprint(calc(input()))',
                       'print(100/int(input()))', 's=input()\nrate=1.25*2\nprint(s,rate)'):
            with self.subTest(source=source):
                self.assertEqual(art.generate('Read input and print the result',lambda _:source,lambda:False)['code'].strip(),source)

    def test_unknown_not_template(self):
        for raw in ['', '{"project":"word_counter"}', 'hello', 'print("hello")', 'def func():\n    print(1)', 'import subprocess\nsubprocess.call(["ls"])']:
            with self.assertRaises((ValueError,RuntimeError)):
                art.generate(REQ,lambda prompt:raw,lambda:False)

    def test_missing_names(self):
        with self.assertRaises(ValueError):
            art.validate("def main():\n    print(items)\nmain()")
        art.validate("def double(n):\n    return n*2\nprint(double(3))")

    def test_no_unsafe_code(self):
        for code in ('import os\nos.system("id")', 'print(open("file").read())',
                     'print((1).__class__)', 'eval(input())', 'print("\\x1b")\nexec("x")'):
            with self.assertRaises(ValueError):
                art.validate(code)

    def test_echo_is_not_a_counter(self):
        with self.assertRaises(ValueError):
            art.generate('write a python vowel counter',lambda p:'print(input())',lambda:False)
        with self.assertRaises(ValueError):
            art.generate('print the number of vowels',lambda p:'print(input("Text"))',lambda:False)

    def test_exact_utility(self):
        with patch('subprocess.Popen', side_effect=AssertionError):
            p = art.generate('make a python word counter',lambda p:self.fail(),lambda:False)
        self.assertEqual('word_counter.py',p['filename'])
        self.assertIn('not run',p['diagnostics']['functional_test'])
