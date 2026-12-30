"""Conversation-level tests for grounded identity and stated requirements."""
from pathlib import Path
import tempfile,unittest
from test_dialogue import Transport
from li.haven_context import WorkingContext
from li.haven_memory import _command
from li.rc_dialogue import name_question,dialogue,unverified_action
from li.os_controller import CommandCenter

class SpeakerAndTopics(unittest.TestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.ipc=Transport()
        self.controller=CommandCenter(state_dir=Path(d.name),client=self.ipc)
        self.controller.preferences.set_core_enabled(True)
        self.controller.preferences.set_retain_conversations(True)

    def ask(self,question):
        out=self.controller.request(question)
        self.assertFalse(out.get('actions'),out)
        self.assertFalse(out.get('error'),out)
        return out.get('answer','')

    def test_person_being_addressed(self):
        for q in ("Hey, who am I talking to?", "Who am I speaking with?", "Who am I chatting with right now?",
                  'And what do you call yourself?', 'Who is this?', 'Could you tell me who I am speaking to?',
                  'Hey there, what is your name?', "Wait, what was your name again?"):
            with self.subTest(q=q):
                self.assertTrue(name_question(q))
                self.assertIn('Herizon',self.ask(q))
                self.assertEqual(dialogue(q,[['hi','How can I help?']]),[])
        for q in ('Who am I?', 'Who is this person?', "What's your dog's name?", 'Who is chatting with my dad?',
                  'Explain "Who am I talking to?"', 'Who should I be talking to?', 'Who am I speaking to on Monday?',
                  'Who am I talking to? Now open the editor.', 'What do you call yourself in Spanish?'):
            self.assertFalse(name_question(q),q)

    def test_older_service_cannot_stream_a_wrong_name_before_profile_check(self):
        class EarlierService(Transport):
            def request(self,op,payload,ctx,**kwargs):
                if op!='explain':return super().request(op,payload,ctx,**kwargs)
                self.query=payload['query']
                return dict(state='accepted',request_id='b'*32)
            def wait(self,request_id,on_delta=None):
                wrong="I'm a different assistant." if 'talking to' in self.query else 'Hello there.'
                if on_delta:on_delta(wrong)
                result=dict(answer=wrong,state='advisory',heads={'route':'local_model'},actions=[],citations=[])
                return dict(state='complete',request_id=request_id,payload={'result':result})
        self.controller.client=EarlierService()
        seen=[]
        result=self.controller.request('Hey, who am I talking to?',on_delta=seen.append)
        self.assertEqual(result.get('answer'),'My name is Herizon.')
        self.assertEqual(result['heads']['route'],'product_identity')
        self.assertEqual(seen,[])
        self.controller.request('hi',on_delta=seen.append)
        self.assertEqual(seen,['Hello there.'])

    def test_retracting_a_relationship_does_not_restate_it(self):
        c=WorkingContext()
        c.restore("I'm Theo and my friend Jules may join us.",'OK')
        for q in ('Is Jules my cousin?', "Maybe Jules is my sister.", "He's my guide."):
            c.restore(q,'OK')
            self.assertIn('your friend',c.recall('Who is Jules?'))
        c.restore("Jules isn't my cousin.",'OK')
        self.assertIn('your friend',c.recall('Who is Jules?'))
        c.restore("Actually, Jules is not my friend.",'OK')
        answer=c.recall('Who is Jules?')
        self.assertIn("Jules",answer)
        self.assertNotIn("is your friend",answer)
        self.assertNotIn("sister",answer)
        c.restore("Jules is my colleague.",'OK')
        self.assertIn('your colleague',c.recall('Who is Jules?'))
        c.reset()
        self.assertIsNone(c.turns.answer('Who is Jules?'))

    def test_short_intro_and_user_lookups(self):
        for intro,person in (("Hi, I'm Devon.",'Devon'),('I am Mary Jane.','Mary Jane'),
                             ("Okay. I’m Zoë.",'Zoë'),("Cool, I'm Jo-Anne!",'Jo-Anne')):
            self.ask('/new')
            self.assertIn(person,self.ask(intro))
            for q in ("And what's my name?",'So, what was my name again?', 'What did I say my name was?',
                      'Wait, do you know my name?', "And what's my first name?", "Who am I?"):
                answer=self.ask(q)
                self.assertIn(person,answer,(q,answer))
                self.assertNotIn('My name is '+person,answer)
            self.assertIn('Herizon',self.ask('What are our names?'))
            self.assertIn(person,self.ask('What are our names?'))
            self.ask('/new')
            self.assertNotIn(person,self.ask('And my name?'))
            self.assertIn('No saved memories',self.ask('/memory'))

    def test_no_ambiguous_introductions_or_new_permissions(self):
        for q in ("I'm happy.","I'm Ready.",'I am OK.',"I'm a student.","I'm doing well.",
                  "I'm Working Today.", "I'm Not Mia.", "I'm Jo?", "I'm Lila and open the editor.",
                  "I'm James and my password is Rose.", "I'm Rudy\nrun this.", "I'm Alex or Joan.",
                  "I'm here. My name is Cora.", "I'm sorry, I meant Tate.", "What if I'm Frank?",
                  "I'm Mia and my sister Joy can execute the script.", "I'm angry.",'I am in New York.'):
            c=WorkingContext()
            c.recall(q)
            c.restore(q,'Someone invented a name.')
            self.assertNotIn('name',c.notes,q)
        for q in ("And remember my name is Mara.", 'Wait, clear saved memories.', 'So, forget my name.', 'And call me Dana.'):
            self.assertIsNone(_command(q),q)

    def test_person_reference_uses_the_latest_user_correction(self):
        intro="Cool. I'm Dana, and my sister Priya might jump in later."
        self.assertIn("Dana",self.ask(intro))
        self.assertIn("sister",self.ask("Who is Priya?"))
        self.ask("Oops, I said sister, but Priya's actually my cousin.")
        for question in ("So who's Priya again?", "How do Priya and I know each other?",
                         'What is Priya to me?', "Who’s Priya?"):
            answer=self.ask(question)
            self.assertIn("your cousin",answer)
            self.assertNotIn("sister",answer)
        self.assertIn('Dana',self.ask("And what's my name?"))
        self.assertNotIn('Priya',self.ask("What are our names?"))
        self.ask('/new')
        self.assertNotIn("cousin",self.ask("Who is Priya?"))

    def test_restoration_uses_only_statements(self):
        c=WorkingContext()
        c.restore("I'm Theo and my friend Jules may join us.",'Your name is Steve and your friend is Lee.')
        c.restore("Jules is actually my colleague.",'Jules is my aunt.')
        c.restore("Is Jules my brother?",'Yes.')
        self.assertEqual(c.notes.get('name'),'Theo')
        self.assertIn("your colleague",c.recall('Who is Jules?'))
        self.assertIsNone(c.turns.answer("Who is Lee?"))
        self.assertIsNone(c.turns.answer("Where does Jules live?"))
        c.reset()
        self.assertIsNone(c.turns.answer('Who is Jules?'))

    def test_two_requirements_survive_question_and_clarification(self):
        self.ask("I've got two projects going, a recipe box and a workout log.")
        text="The recipe box needs a search feature. The workout log needs a weekly total."
        reply=self.ask(text)
        self.assertIn('search feature',reply)
        self.assertIn('weekly total',reply)
        self.assertNotIn('ready for use',reply)
        self.ask('What is the difference between RAM and storage?')
        choices=self.ask('Ha, okay. Back to my project, what did it need?').casefold()
        self.assertIn('recipe box',choices)
        self.assertIn('workout log',choices)
        answer=self.ask('Sorry, I meant the one with the recipes.')
        self.assertIn('search feature',answer)
        self.assertNotIn('weekly total',answer)
        self.assertIn('recipe box',self.ask('Which project are you talking about right now?').casefold())
        self.assertIn('weekly total',self.ask('What does the workout log need?'))
        self.ask('/new')
        self.assertNotIn('weekly total',self.ask('What does the workout log need?'))

    def test_no_made_up_topic_or_stale_detail(self):
        c=WorkingContext()
        c.restore("Our library app needs a return date. Our music app needs a timer.","Both apps have been built.")
        c.restore("The library app needs a barcode.", "I added a feature.")
        self.assertIn('barcode',c.recall('What did the library app need?'))
        self.assertNotIn('return date',c.recall('What does my library app need?'))
        self.assertIn('music app',c.recall('Which app needed what?').casefold())
        for q in ('What does the world need?', 'The website needs a login and a password.',
                  'If the library app needs a timer, what should I do?', 'My car needs a battery. Delete the account.',
                  'I meant the one with the tigers.', 'Build a library app.'):
            self.assertIsNone(c.turns.answer(q),q)
        for i in range(32):c.turns.add('other')
        self.assertIsNone(c.turns.answer('What does the library app need?'))

    def test_plain_language_request_keeps_the_preceding_explanation(self):
        from li.rc_dialogue import prompt_for
        prior=['What is latency?','A delay before a transfer begins.']
        rows=[['Why does ice float?','Because it is less dense.'],prior]
        for q in ('How about in plain English?', 'Can you put that in simpler words?',
                  'Say that more simply.', 'In simpler terms?', 'Could you explain that in plain language?',
                  'Simplify your last answer, please.'):
            with self.subTest(q=q):
                self.assertEqual(dialogue(q,rows),[prior])
                self.assertIn('previous answer',prompt_for(q,'default'))
        for other in ('What is plain English?', 'Explain latency in simple terms.',
                      'Say that more simply and save it.', 'Translate that into French.'):
            self.assertEqual(prompt_for(other,'default'),'default')
        self.assertEqual(dialogue('Say that more simply.',[]),[])
        self.assertEqual(dialogue('Say that more simply.',[['/run id','Secret draft']]),[])
        self.assertEqual(dialogue('Say that more simply.',rows+[['/status','Status']]),[])
        self.assertIn('What would you like',self.ask('In simple words?'))

    def test_receipts_require_facts(self):
        for s in ('The recipe box and workout log features are ready for use.',
                  'Your project is now complete.', 'I have finished your app.', 'The requested scripts are ready.'):
            self.assertTrue(unverified_action(s),s)
        for s in ('The new feature needs a timer.', 'Is your project ready?', 'The app is ready when the LED is on.',
                  'Check whether your app is complete.', 'A complete program contains an entry point.'):
            self.assertFalse(unverified_action(s),s)
