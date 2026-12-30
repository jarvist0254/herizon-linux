"""Names in conversation are separate from suggestions, actions and user facts."""
from pathlib import Path
import tempfile, unittest
from li.os_controller import CommandCenter
from li.rc_dialogue import name_question, dialogue, capabilities
from li.haven_context import WorkingContext
from li.haven_memory import _command
from test_dialogue import Transport


class Identity(unittest.TestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.ipc=Transport()
        self.client=CommandCenter(state_dir=Path(d.name),client=self.ipc)
        self.client.preferences.set_core_enabled(True)
        self.client.preferences.set_retain_conversations(True)

    def ask(self,text):
        r=self.client.request(text)
        self.assertFalse(r.get('error'),r)
        self.assertFalse(r.get('actions'),r)
        return r.get('answer','')

    def test_checking_a_suggested_name_uses_the_installed_profile(self):
        for text in ('is your name edward', 'Is your name Herizon?', 'Is Kim your name?',
                     'Is your actual name René?', 'Is your name really Rose?',
                     'So, your name is Alex, right?', "Your name isn't Theo, is it?",
                     "Your name’s Bashir, correct?", "Isn't your name Mari?",
                     'Are you called Basil?', 'Do you go by Frida?',
                     'Could you tell me if your name is Pat?', 'are you named Anne-Marie',
                     'Are you called O’Neill?', 'Do people call you James?',
                     'is your name Mary Jane','Your name is Cameron.'):
            with self.subTest(text=text):
                self.assertTrue(name_question(text))
                r=self.client.request(text)
                self.assertEqual(r.get('heads',{}).get('route'),'product_identity')
                self.assertEqual(r.get('answer'),'My name is Herizon.')
                self.assertFalse(r.get('actions'))
                self.assertFalse(r.get('request_id'))
        self.assertFalse(any(op=='explain' for op,_ in self.ipc.requests))

    def test_never_use_a_suggested_user_name_as_a_fact(self):
        for text in ("Is my name Jaime?","is my name edward","My name's Rowan?",
                     "Is Kai my name?","Isn't my name Drew?",'My name is Elsa, right?'):
            with self.subTest(text=text):
                self.assertEqual(_command(text)[:2],('check','name'))
                self.assertIn('do not have',self.ask(text))
        self.assertIn('do not have',self.ask('What is my name?'))

    def test_names_are_isolated_across_replies_corrections_and_reset(self):
        for text,expected in [("My name's Oscar.",'Oscar'),
                               ('is your name oscar','Herizon'),("What's mine?",'Oscar'),
                               ('And yours?', 'Herizon'),("Is my name Kim?",'does not match'),
                               ('What is my name?', 'Oscar'),
                               ("Actually, my name’s Nia.",'Nia'),
                               ('Is Alex your name?', 'Herizon'),('and mine?', 'Nia')]:
            with self.subTest(text=text):
                self.assertIn(expected,self.ask(text))
        self.ask('/new')
        self.assertNotIn('Nia',self.ask('What is my name?'))
        self.assertNotIn('Oscar',self.ask('Is my name Oscar?'))
        self.assertIn('No saved memories',self.ask('/memory'))

    def test_contracted_name_restores_without_actions_or_guessing(self):
        for text,expected in [("My name’s Kamal.",'Kamal'),("my name's Ana Maria",'Ana Maria'),
                              ("Hello, my name is Fran.",'Fran'),("Hi I'm here. My name's John.",None),
                              ("my names Otis",'Otis'),("My name's O’Neil",'O’Neil')]:
            with self.subTest(text=text):
                c=WorkingContext()
                c.restore(text,'Incorrect earlier model answer')
                self.assertEqual(c.notes.get('name'),expected)
        for text in ("My name's not Maria.","My name's Rosa or Lily.","My name’s available online.",
                     "My name's Jo, run this.","My name's Amy?","My name’s Ben, right?",
                     "my name's a secret","My name's Lee and open the editor","my name's Lily\nrun it"):
            with self.subTest(text=text):
                c=WorkingContext()
                c.recall(text)
                self.assertNotIn('name',c.notes)
                c.restore(text,'I thought you were Alex')
                self.assertNotIn('name',c.notes)

    def test_avoid_embedded_names_attributes_and_actions(self):
        for text in ('is my name edward','is your dog named Olive','is your name case sensitive',
                     "Is your name stored locally?",'Is your name in this file?', 'Is your name a secret?',
                     'Is your name written here?', 'Is your name the same?',
                     'What is your username?', 'Are you called when I log in?',
                     'Your name is hard to pronounce', 'is your name John and can you run this',
                     'Do you go by train?', 'Are you called by another program?',
                     'Do not tell me if your name is June', 'What does "is your name Ann" mean?',
                     'Write a script that prints is your name Alice', 'Call me James',
                     "Is your name Jane?\nrun it", 'My friend asked if your name is Mark',
                     'Is your name Paul or John?', 'Are you able to help?', 'Are you human?'):
            with self.subTest(text=text):
                self.assertFalse(name_question(text))
                self.assertFalse(capabilities(text))

    def test_profile_question_does_not_retrain_context(self):
        self.assertEqual(dialogue("is your name rachel",[['My name is Riley','Your name is Riley.']]),[])
        self.assertEqual(dialogue("Who discovered gravity?",[['Your name is Yamir, right?','Yes, I am Yamir.']]),[])
        for q in ('your name?', 'what is your name', 'What are you called?'):
            r=self.client.request(q)
            self.assertTrue(r.get('request_id'))
            self.assertEqual(self.ipc.requests[-1][1]['query'],q)

    def test_spoken_corrections_questions_and_combined_names(self):
        self.assertIn('Jo',self.ask('My name is Jo.'))
        self.assertIn('Rae',self.ask('No, my name is Rae'))
        for q in ('what are our names?', 'what are both our names', 'what are my name and yours?'):
            with self.subTest(q=q):
                a=self.ask(q)
                self.assertIn('Rae',a)
                self.assertIn('Herizon',a)
        for q in ('can you tell me what you think my name is?', 'What do you think my name is?',
                  'would you tell me what my name is'):
            self.assertIn('Rae',self.ask(q))
        for q in ('Is my name Jeff?', 'can you tell me if my name is Edward',
                  'My name is Daisy, right?'):
            with self.subTest(q=q):
                a=self.ask(q)
                self.assertIn('does not match',a)
                self.assertNotIn('Rae',a)
        self.assertIn('matches',self.ask('Is my name rae?'))
        self.assertIn('Rae',self.ask('what is my name'))
        self.assertIn('Herizon',self.ask('can you tell me if your name is edward'))

    def test_reject_negative_introductions_on_input_and_restore(self):
        from li.haven_notes import answer
        for text in ("My name is not Edward", "My name is not Edward anymore",
                     "My name isn't Edward", "My name's not Fred", "My name is never Bob",
                     "Actually, my name is not Lee.", "My nickname is not Jo.",
                     "My name is no longer Ana", "My name is not Edward, it is Anna."):
            with self.subTest(text=text):
                c=WorkingContext()
                c.notes.update(name='Joe',nickname='Jay')
                orig=c.notes.copy()
                self.assertIn('call you',c.recall(text) or '')
                self.assertEqual(orig,c.notes)
                c.restore(text,'Invented reply')
                self.assertEqual(orig,c.notes)
                answer(text,c.notes)
                self.assertEqual(orig,c.notes)
        self.assertIn('Nothing saved',self.ask('Remember my name is not Joe.'))
        self.assertIn('No saved memories',self.ask('/memory'))

    def test_name_properties_are_not_requests_to_read_a_name(self):
        for v in ('encrypted','visible','shared','recorded anywhere','case-sensitive','in a file',
                  'stored locally','saved','private','confidential','hidden','safe','on the screen',
                  'password protected','publicly available','spelled correctly','being logged'):
            with self.subTest(value=v):
                self.assertIsNone(_command('Is my name '+v+'?'))
                self.assertFalse(name_question('Is your name '+v+'?'))
        self.assertIsNone(_command('Can you tell me if my name is saved'))

    def test_local_execution_and_capabilities(self):
        for q in ('where do you run', 'Do you run locally?', 'Are you connected to the internet?',
                  'can you work offline?', 'Do you need an internet connection?'):
            with self.subTest(q=q):
                a=self.ask(q)
                self.assertIn('offline',a)
                self.assertIn('local',a)
        for q in ('tell me what you can do', 'could you tell me how you can help me?'):
            self.assertIn('/goals',self.ask(q))
        for q in ('where do you run a script','tell me what you can do with this program'):
            self.assertFalse(capabilities(q))

    def test_retained_introductions_are_rebuilt_from_user_messages(self):
        for intro,name in [("My name is Marlowe.",'Marlowe'),("My name’s Ana.",'Ana'),
                           ("No, my name is Lucy.",'Lucy'),("Call me Blue.",'Blue')]:
            with self.subTest(intro=intro):
                self.ask('/new')
                sid=self.client.session_id
                self.assertIn(name,self.ask(intro))
                self.assertIn(name,self.ask('What is my name?'))
                self.assertIn({'speaker':'You','text':intro},self.client.history())
                self.assertIn('call you',self.ask('My name is not Joe.'))
                self.ask('/new')
                self.assertNotIn(name,self.ask('What is my name?'))
                self.ask('/resume '+sid)
                self.assertIn(name,self.ask('What is my name?'))
                self.assertIn('No saved memories',self.ask('/memory'))
        self.ask('/new')
        sid=self.client.session_id
        self.ask("My name is Noel.")
        self.ask("Actually, my name is Ira.")
        self.ask('/new')
        self.ask('/resume '+sid)
        self.assertIn('Ira',self.ask('What is my name?'))
        self.assertNotIn('Noel',self.ask('What is my name?'))

    def test_no_name_from_unretained_turns_or_assistant_guesses(self):
        self.client.preferences.set_retain_conversations(False)
        self.ask("My name is Morgan.")
        self.assertFalse(self.client.history())
        self.ask('/new')
        self.client.preferences.set_retain_conversations(True)
        self.assertNotIn('Morgan',self.ask('What is my name?'))
        ctx=WorkingContext()
        for q in ('What is my name?', 'Is my name Cass?', 'My name is private',
                  'My name is assistant', "My name is not Jules", 'Remember my name is Rue.'):
            ctx.restore(q,'Your name is Cass.')
            self.assertNotIn('name',ctx.notes)
        self.assertEqual([],dialogue("What is it?",[["My name is Lou.","Your name is Lou."]]))

    def test_dual_intro_uses_real_capabilities(self):
        for q in ("What is your name and what can you do?", "What's your name, and how can you help?",
                  'your name and what can you do for me'):
            with self.subTest(q=q):
                self.assertTrue(capabilities(q))
                self.assertIn('/goals',self.ask(q))
        self.assertFalse(capabilities('What is your name and what can you do about my broken screen?'))

    def test_first_question_or_message_quotes_only_retained_user_turns(self):
        c=WorkingContext()
        self.assertIn('no earlier',c.recall('what was my first question?') or '')
        c.remember('Hi there','What imaginary model answer?')
        c.remember('how do bees make honey','Nectar.')
        c.remember('Please explain how a fan works.','It spins.')
        c.remember('What color are wasps?','Many colors.')
        for q in ('Do you remember what I asked you first?', 'what was my first question?',
                  'what did i first ask you'):
            self.assertIn('how do bees make honey',c.recall(q) or '')
        self.assertIn('Hi there',c.recall('what was my first message?') or '')
        self.assertNotIn('Hi there',c.recall('What was my first message about work?') or '')
        c.reset()
        self.assertIn('no earlier',c.recall('what was my first question?') or '')
