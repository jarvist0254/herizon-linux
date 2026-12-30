"""Prior user turns must come from eligible local history, never model output."""
import unittest
from li.haven_context import WorkingContext
from li.rc_dialogue import dialogue

class LocalTurnRecall(unittest.TestCase):
    def setUp(self):
        self.c=WorkingContext()
        self.ask="Can it inflate tires?"
        self.c.remember(self.ask,"This is an assistant claim.")

    def test_recognize_formulations_with_a_direct_subject(self):
        for text in (
            "What was the last question I asked?", "What did I last ask you?",
            "What did I ask you?", "What was my previous question?",
            "What's the last question I asked you?", "Repeat my last question.",
            "Do you remember what I just asked you?", "Remind me what I asked.",
            "Can you repeat the question I just asked?", "What'd I ask you last?",
        ):
            with self.subTest(text=text):
                result=self.c.recall(text) or ""
                self.assertIn(self.ask,result)
                self.assertNotIn("assistant claim",result)
                self.assertNotIn(text,result)

    def test_questions_and_messages_are_different(self):
        self.c.remember('My tent is orange.', 'Thanks.')
        for text in ("What was the last thing I said?", "What did I just say?",
                     "Could you repeat what I just told you?", "Repeat my last message.",
                     "Can you remind me what I typed?"):
            self.assertIn("orange",self.c.recall(text) or "",text)
        for text in ("What did I ask?", "Which question did I ask last?", "My last question?"):
            self.assertIn(self.ask,self.c.recall(text) or "",text)

    def test_no_evidence_for_a_command_or_arbitrary_anchor(self):
        self.c.remember('/status', 'active')
        self.c.remember('What shape is it?', 'round')
        for q in ('What was the last question I asked before the status check?',
                  'What did I ask before the restart?', 'What was my question before /status?'):
            result=self.c.recall(q) or ""
            self.assertIn('can’t verify',result)
            self.assertIn('What shape is it?',result)
            self.assertNotIn('active',result)
            self.assertNotIn(self.ask,result)

    def test_retained_turns_restore_in_order(self):
        c=WorkingContext()
        c.restore("Where is the bridge?", "You should ask where the map is.")
        c.restore("It is just across the river.", "Thank you.")
        answer=c.recall("What's the last question I asked you?")
        self.assertIn('Where is the bridge?',answer or "")
        self.assertNotIn("map",answer)

    def test_no_question_never_invents_one(self):
        for mode in (False,True):
            self.c.reset()
            if mode:self.c.remember("The bus is green.", "Are you sure?")
            value=self.c.recall("What was the last question I asked?")
            self.assertTrue(value and 'no earlier' in value.lower(),value)
            self.assertNotIn('tires',value)
            self.assertNotIn('green',value)

    def test_no_sensitive_or_command_text(self):
        self.c.remember('What is my password for this account?', 'X')
        self.c.remember('/run p-bbbbbbbbbbbb 77', 'Y')
        self.c.remember("What was in the blue envelope?", "My password is confidential.")
        self.assertIn(self.ask,self.c.recall("Can you tell me what I just asked?") or "")

    def test_punctuation_and_intervening_chatter(self):
        self.c.remember("where is the bus stop", "I have no location information.")
        self.c.remember("thanks","You are welcome.")
        self.assertIn("where is the bus stop",self.c.recall("Last question I asked?") or "")

    def test_existing_before_that_quotes_the_two_turns(self):
        self.c.remember("My book is called Night.",'I will remember that.')
        answer=self.c.recall("What did I say just before that?")
        self.assertIn("Night",answer)
        self.assertIn(self.ask,answer)

    def test_stays_out_of_ordinary_topic_and_project_prompts(self):
        for text in ("What should I ask a mechanic?", "What was the last question on the exam?",
                     "What did I ask you to write?", "What was the last thing I ate?",
                     "What does my last question mean?", "What is the previous prime before 19?",
                     "What did I say about the trip?", "What did she ask you?",
                     "What did I ask you to make for dinner?", "run it", "save it",
                     "Tell me what I said and open the editor"):
            self.assertIsNone(self.c.turns.answer(text),text)

    def test_prior_recall_is_not_a_chat_example(self):
        a='I can’t verify that point. Your most recent question was “Can it inflate tires?”'
        rows=[['What was the last question I asked before the status check?',a]]
        self.assertEqual(dialogue('Can it handle a bigger tire?',rows),[])

class TopicAndDetailRecall(unittest.TestCase):
    def test_discussion_requires_user_evidence(self):
        c=WorkingContext()
        for q in ("What were we talking about?", "What were we just discussing?",
                  "Do you remember what we talked about?", "Where did we leave off?"):
            self.assertIn('no earlier', (c.recall(q) or '').lower(),q)
        c.remember('How are fruit trees pollinated?', 'A made-up answer.')
        c.remember('What was my previous question?', 'You asked about ornithology.')
        value=c.recall('Remind me what we were discussing.')
        self.assertIn('fruit trees',value or '')
        self.assertNotIn('ornithology',value)
        self.assertNotIn('made-up',value)
        self.assertNotIn('previous question',value)
        c.reset()
        self.assertIn('no earlier',(c.recall('What were we discussing?') or '').lower())

    def test_indirect_personal_references(self):
        c=WorkingContext()
        c.remember('My cat is called Floss.', 'ok')
        c.remember('I renamed my cat Willow.', 'ok')
        for text in ("What did I say my cat’s name was?", "What did I tell you my cat was called?",
                     "What did I say I named my cat?", "Do you remember what I called my cat?",
                     "What did I tell you the name of my cat was?"):
            self.assertIn('Willow',c.recall(text) or '',text)
        self.assertIn('Floss',c.recall("What did I say my cat's previous name was?") or '')
        self.assertNotIn('Willow',c.recall("What did I say my bike's name was?") or '')
        c.reset()
        self.assertNotIn('Willow', c.recall("What did I say my cat's name was?") or '')

    def test_topic_is_recent_bounded_and_private(self):
        c=WorkingContext()
        c.remember('What is the secret location?', 'hidden')
        c.remember('/status','ok')
        c.remember('What did I just say?', 'Nothing')
        self.assertIn('no earlier',(c.recall("What were we talking about?") or '').lower())
        c.remember('What is a fern?', 'an example')
        c.remember('How do I make bread?', 'example')
        self.assertIn('make bread',c.recall('What was our last topic?') or '')
        self.assertNotIn('secret',c.recall('What was our last topic?') or '')
        self.assertIsNone(c.turns.answer('What was the talk about?'))
        self.assertIsNone(c.turns.answer('What did I say my dog ate?'))
        self.assertIsNone(c.turns.answer('What did I tell you to open?'))

    def test_ordinary_capability_question_enters_only_its_chat(self):
        import tempfile
        from pathlib import Path
        from li.os_controller import CommandCenter
        from test_dialogue import Transport
        with tempfile.TemporaryDirectory() as directory:
            t=Transport()
            def new():
                return CommandCenter(state_dir=Path(directory),client=t)
            c=new()
            c.preferences.set_core_enabled(True)
            c.preferences.set_retain_conversations(True)
            self.assertIn('/goals',c.request('What can you do?')['answer'])
            self.assertIn('What can you do?',c.request('What did I ask you?')['answer'])
            c.request('/new')
            c.request('How can you help me?')
            c.request('/capabilities')
            other=new()
            other.request('/resume '+c.session_id)
            self.assertIn('How can you help me?',other.request("What was my last question?")['answer'])
            other.request('/new')
            self.assertNotIn('How can you help me?',other.request("What was my last question?")['answer'])
            self.assertFalse([op for op,payload in t.requests if op=="explain"])

    def test_no_capability_history_while_disabled_or_unretained(self):
        import tempfile
        from pathlib import Path
        from li.os_controller import CommandCenter
        from test_dialogue import Transport
        with tempfile.TemporaryDirectory() as directory:
            c=CommandCenter(state_dir=Path(directory),client=Transport())
            c.preferences.set_retain_conversations(True)
            c.preferences.set_core_enabled(False)
            self.assertIn('/goals',c.request('What can you do?')['answer'])
            self.assertEqual(c.history(),[])
            c.preferences.set_core_enabled(True)
            c.preferences.set_retain_conversations(False)
            c.request('/capabilities')
            self.assertFalse(c._working.turns.entries)
            c.request('What can you do?')
            self.assertEqual(c.history(),[])
            self.assertIn('What can you do?', c.request('What did I ask you?')['answer'])
