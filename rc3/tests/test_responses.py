"""Project follow-ups must use live facts, not guesses from earlier dialogue."""
import unittest
from unittest.mock import patch
import test_draft_sessions
from li import rc_goal as goal

class GroundedStatus(unittest.TestCase):
    client=test_draft_sessions.DraftSessions.client
    setUp=test_draft_sessions.DraftSessions.setUp
    create=test_draft_sessions.DraftSessions.create

    def test_question_uses_actual_artifact(self):
        k=self.create()
        p=self.c._goal_book.goals[k].product
        for q in ('how many lines?', 'how many lines is it?', 'How long is the script?',
                  'what did you make?', 'where did you save it?', 'did it run?', 'is it done?',
                  'what is the file called?', 'What do I run?', 'what was the result?'):
            r=self.c.request(q)
            self.assertIn(k,r['answer'],q)
            self.assertIn(str(len(p['code'].splitlines()))+' lines',r['answer'],q)
            self.assertNotIn('confirm_project',r)
        self.assertFalse(self.ipc.requests)
        p['path'].unlink()
        self.assertIn('missing or changed',self.c.request('did you make the script?')['answer'])

    def test_no_goal_status_does_not_fabricate_creation(self):
        self.assertIn('No Python goals',self.c.request('what did you make?')['answer'])
        self.assertFalse(self.ipc.requests)

    def test_delegated_choice_does_not_abandon_first_goal(self):
        key=self.c.request('make me a 3000 line python script')['project_id']
        with patch.object(goal.secrets,'choice',side_effect=lambda choices:choices[0]), \
             patch.object(self.c,'_operation',return_value={'request_state':'complete',
                    'answer':'def power(n):\n    return n**2\nprint(power(int(input())))\n'}):
            r=self.c.request('Surprise me')
        self.assertEqual(r['project_id'],key)
        self.assertEqual(len(self.c._goal_book.goals),1)
        self.assertIn('3000 lines',r['answer'])
        self.assertIn('Scope still open',r['answer'])
        self.assertNotIn('confirm_project',r)

    def test_unsupported_work_is_explained_before_generation(self):
        for q in ('make a script that renames my photos by date and changes their file extensions.',
                  'write a script to count lines in a directory',
                  'make a Python app that downloads current weather data from the internet',
                  'make a Python script to open my files and change their names'):
            r=self.c.request(q)
            self.assertIn('sandbox',r['answer'].lower(),q)
            self.assertNotIn('Source preview:',r['answer'])
            self.assertNotIn('confirm_project',self.c.request('run it'))
            self.c.request('/new')
        self.assertFalse(self.ipc.requests)

    def test_scope_does_not_block_pure_input_or_desktop_review(self):
        with patch.object(self.c,'_operation',return_value={'request_state':'complete',
                    'answer':'print(input().upper())\n'}):
            r=self.c.request('Write a Python script that reads a filename as text and prints it uppercase. Save it on my desktop.')
            self.assertIn('Source preview:',r['answer'])
            self.assertFalse(list((self.home/'Desktop').iterdir()))

    def test_reopen_retains_execution_status_without_stdin(self):
        with patch.object(self.c,'_operation',return_value={'request_state':'complete','answer':'print(input().upper())\n'}):
            key=self.c.request('write a script to read one line and print it uppercase')['project_id']
        sample='CedarValley'
        token=self.c.request('run it with input '+sample)['confirm_project']
        with patch('li.rc_artifact.run_reviewed',return_value=sample.upper()):
            r=self.c.finish_project(token,True)
        self.assertIn('exited 0',r['answer'])
        other=self.client()
        reopened=other.request('/goal resume '+key)['answer']
        self.assertIn('exited 0',reopened)
        self.assertNotIn(sample.lower(),reopened.lower())
        self.assertNotIn(sample.lower(),(self.path/'python-drafts.json').read_text().lower())

    def test_review_after_failure_remains_truthful(self):
        key=self.create()
        token=self.c.request('run it')['confirm_project']
        with patch('li.rc_artifact.run_reviewed',side_effect=RuntimeError('test failed')):
            self.c.finish_project(token,True)
        r=self.client().request('/goal resume '+key)
        self.assertIn('Execution: failed',r['answer'])

    def test_generation_instructions_do_not_invent_numbers_for_text(self):
        seen=[]
        def infer(prompt):
            seen.append(prompt)
            return 'print("".join(w[0] for w in input().split()))\n'
        goal.artifact.generate('Write a Python script that reads text and prints the initials of each word.',infer,lambda:False)
        self.assertIn('first character',seen[0])
        self.assertNotIn('multiple numbers',seen[0])
        self.assertNotIn('word[0]',seen[0])
        goal.artifact.generate('Write a Python script that prints a sequence up to 123.',infer,lambda:False)
        self.assertIn('Do not include any value above 123',seen[-1])
        goal.artifact.generate('Write a Python script that prints up to 123 terms.',infer,lambda:False)
        self.assertNotIn('any value above',seen[-1])

    def test_text_prompt_keeps_standard_input(self):
        seen=[]
        def infer(prompt):
            seen.append(prompt)
            return 'print(input().upper())\n'
        goal.artifact.generate('Write a program to read one line of text and print it in uppercase.',infer,lambda:False)
        self.assertIn('Read one line with input()',seen[0])
        self.assertNotIn('multiple numbers',seen[0])

    def test_delegated_brief_is_disclosed_even_on_rejection(self):
        self.c.request('make a script')
        task='Print all the even numbers from 2 to 20.'
        with patch.object(goal.secrets,'choice',return_value=task):
            r=self.c.request('you choose')
        self.assertTrue(r.get('error'))
        self.assertIn(task,r['answer'])
        self.assertNotIn('confirm_project',r)

    def test_distinct_custom_scripts_get_distinct_destinations(self):
        paths=[]
        for op in ('upper','lower'):
            with patch.object(self.c,'_operation',return_value={'request_state':'complete',
                            'answer':'print(input().'+op+'())\n'}):
                key=self.c.request('Make a script to read one line and print it in '+op+'case.')['project_id']
            g=self.c._goal_book.goals[key]
            self.assertIn(str(g.product['dest']),self.c.request('/review '+key)['answer'])
            r=self.c.request('/save '+key)
            paths.append(self.c.finish_project(r['confirm_project'],True)['saved_path'])
        self.assertNotEqual(*paths)
        self.assertEqual(len(list((self.home/'Desktop').iterdir())),2)
