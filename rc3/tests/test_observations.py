"""Local model boundary. Mimic token arrival to check retry and publication only."""
import unittest
from types import SimpleNamespace
from threading import RLock
from li import qwen_runtime as qr
from li.os_local_models import OwnedAssistanceModelSession

class Model:
    def __init__(self,outputs):
        self.outputs=iter(outputs)
        self.calls=[]
    def activate(self):pass
    def guidance(self,messages):
        self.calls.append(messages)
        value=next(self.outputs)
        if isinstance(value,Exception):raise value
        if self._rc_publish:
            for n in range(1,len(value)+1):
                self._rc_publish(value[:n])
        return value

class Recovery(unittest.TestCase):
    def ask(self,prompt,*outputs,rows=None):
        parts=self.parts=[]
        self.model=Model(outputs)
        holder=SimpleNamespace(_closed=False,_session_lock=RLock(),
            center=SimpleNamespace(model=self.model),_rc_publish=lambda s,*args:parts.append(s))
        return OwnedAssistanceModelSession.run(holder,'explain',{'query':prompt,'dialogue':rows or []})

    def test_exact_observation_goes_to_receipt_only_after_inference(self):
        q='The bus is orange.'
        r=self.ask(q,q)
        self.assertEqual(len(self.model.calls),1)
        self.assertEqual(self.model.calls[0][0]['content'],qr.CHAT)
        self.assertEqual(r['heads']['route'],'observation_ack')
        self.assertIn(q,r['answer'])
        self.assertEqual(r['actions'],[])
        self.assertNotRegex(r['answer'].lower(),r'saved|remember|stored|wrote')
        self.assertFalse(any(self.parts))
        from li.rc_dialogue import dialogue
        follow=dialogue('What color is it?',[[q,r['answer']]])
        self.assertEqual(follow[0][0],q)
        self.assertNotIn(r['answer'],str(follow))
        self.assertEqual(dialogue('What is a queue?',[[q,r['answer']]]),[])
        from li.haven_context import WorkingContext
        c=WorkingContext()
        c.remember(q,r['answer'])
        self.assertIn(q,c.recall("What was the last thing I said?"))
        c.reset()
        self.assertNotIn(q,c.recall("What did I just say?"))

    def test_real_reply_preserved(self):
        r=self.ask('Today is my birthday.','Happy birthday!')
        self.assertEqual(r['answer'],'Happy birthday!')
        self.assertEqual(r['heads']['route'],'local_model')
        self.assertIn('Happy birthday!',self.parts)
        self.assertEqual(len(self.model.calls),1)

    def test_no_physical_promises_in_stream_or_receipt(self):
        for q,a in [('I have a guitar.', 'I can play the guitar for you.'),
                    ('I am making soup tonight.', 'I can make soup for you!'),
                    ('We bought a piano.', "I’ll carry your piano for you.")]:
            r=self.ask(q,a)
            self.assertEqual(r['heads']['route'],'observation_ack',r)
            self.assertNotIn(a,r['answer'])
            self.assertFalse(any(self.parts),self.parts)

    def test_no_fake_acknowledgement_for_error(self):
        r=self.ask('The bus is orange.',qr.LocalReplyError())
        self.assertTrue(r['error'])
        self.assertIn('/doctor',r['answer'])
        self.assertNotIn('observation_ack',str(r))

    def test_normal_retry_for_real_questions(self):
        q="How do we know the bus is orange?"
        r=self.ask(q,q,"We can look at the paint on the bus.")
        self.assertEqual(r['heads']['route'],'local_model')
        self.assertEqual(len(self.model.calls),2)
        self.assertIn('paint',r['answer'])
        r=self.ask(q,q,q)
        self.assertTrue(r['error'])
        self.assertNotEqual(r['heads']['route'],'observation_ack')

    def test_not_a_general_fallback(self):
        from li.rc_dialogue import casual_statement
        for q in ('hi', 'how are you?', 'The bus is orange?', 'The bus is orange, right?',
                  'I need a Python script.', 'I want to run it.', 'I am confused about this.',
                  'I have a password.', 'It is an emergency.', 'My name is Dana.',
                  'I am having chest pain.', 'My cat is missing.', 'I am not safe.',
                  'I have been hurt.', 'The disk is full.', 'Please open Text Editor.',
                  'I am asking you to create a file.', 'The text is "red".',
                  'It is late. Help me.', 'Tell me about soup.', 'Remember the cat is red.',
                  'I like cats and can you open the editor', 'Repeat the bus is orange.'):
            self.assertFalse(casual_statement(q),q)
        for q in ('The bus is orange.', 'I am making soup tonight.', 'We bought a piano.',
                  'I have a guitar.', 'The green team scored three goals.'):
            self.assertTrue(casual_statement(q),q)
