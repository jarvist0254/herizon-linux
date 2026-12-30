from types import SimpleNamespace
from unittest import TestCase, mock

from li import rc_goal as goal
from li.rc_intent import classify, unsupported_language


class SpokenGoals(TestCase):
    def test_pending_then_choose(self):
        for text in ('Hi Herizon. Can you write a script for me?',
                     'hey could you draft a Python program',
                     'Herizon please create a script',
                     'Good morning, Herizon! Build me a simple utility.'):
            with self.subTest(text=text), mock.patch.object(goal, '_draft') as draft:
                c = SimpleNamespace(session_id='qa')
                self.assertEqual(classify(text, [])['kind'], 'artifact')
                result = goal.handle(c, text)
                key = result['project_id']
                g = c._goal_book.goals[key]
                self.assertEqual(g.state, 'needs requirements')
                self.assertEqual(g.request, text)
                draft.assert_not_called()
                with mock.patch.object(goal, '_prepare', return_value={'answer':'draft'}) as prepare:
                    reply = goal.handle(c, 'please pick something')
                    task = c._goal_book.ideas[key]
                    prepare.assert_called_once_with(c, c._goal_book, task, g)
                    self.assertIn('I chose this task: '+task, reply['answer'])

    def test_scope(self):
        for text in ('Hey, do not write a script', 'Hi never build a program',
                     'Herizon, "write a script"', 'Explain: hi write a script',
                     'Hi. /goal write a script', 'Hello create a movie script',
                     'Hey write a script but do not save', 'Hi, save it', 'Hey run it',
                     'Herizon yes', 'Hello /run', 'Hi, /save', 'Hi write something'):
            with self.subTest(text=text):
                self.assertNotEqual(classify(text, [])['kind'], 'artifact')
                self.assertIsNone(goal.handle(SimpleNamespace(session_id='qa'), text))

    def test_language_and_specifics(self):
        self.assertEqual(unsupported_language('Hello, write a bash script'), 'Bash')
        self.assertFalse(goal._unspecified('Hi write a script to count words'))
        self.assertFalse(goal._unspecified('Write a script to print hello'))

    def test_help_request(self):
        for text in ('can you help me write a script?', 'Help me create a Python program',
                     'Hey please help me make a simple utility', 'Could you help me build an app'):
            with self.subTest(text=text), mock.patch.object(goal, '_draft') as draft:
                c = SimpleNamespace(session_id='qa')
                self.assertEqual(classify(text, [])['kind'], 'artifact')
                result = goal.handle(c, text)
                self.assertIn('What should the script do', result['answer'])
                draft.assert_not_called()
        for text in ('Help me learn to write a script', 'Help me write a tutorial about Python',
                     'Can you help me write a script tutorial?', 'Help me write a story about a script',
                     'Please do not help me write a script', 'Help me write a script but never save',
                     'Help me write "a script"', 'Help me write a letter about my calculator'):
            with self.subTest(text=text):
                self.assertNotEqual(classify(text, [])['kind'], 'artifact')
        self.assertEqual(unsupported_language('Can you help me make a Bash script?'), 'Bash')

    def test_future_purpose(self):
        c = SimpleNamespace(session_id='qa')
        g = goal.Goal('Write a script to count vowels', None)
        g.state = 'draft'
        book = goal._ledger(c)
        book.goals[g.key] = g
        self.assertIsNone(goal.handle(c, 'What will it do?'))
        for q in ('What will the script do?', 'What will it do?', 'Explain what it will do.'):
            with self.subTest(q=q):
                self.assertIn('count vowels', goal.handle(c, q)['answer'])

    def test_cancelled_followup(self):
        c = SimpleNamespace(session_id='qa')
        key = goal.handle(c, 'Write a script')['project_id']
        book = c._goal_book
        book.ideas[key] = goal._IDEAS[0]
        goal.handle(c, '/cancel '+key)
        self.assertEqual(book.goals[key].state, 'cancelled')
        with mock.patch.object(goal, '_prepare') as prepare:
            answer = goal.handle(c, 'okay try something else')
            self.assertIn('cancelled', answer['answer'])
            prepare.assert_not_called()
        self.assertIsNone(goal.handle(c, 'try something else'))
        self.assertEqual(list(book.goals), [key])
        self.assertIsNone(book.review)
