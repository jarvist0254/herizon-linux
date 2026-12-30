"""Exercise context boundaries with unrelated subjects and private assistant controls."""
import unittest
from li.rc_dialogue import dialogue,unverified_action,repeated,prompt_for,UserTurns
from li.haven_context import WorkingContext
from li.qwen_runtime import CHAT

class DialogueContext(unittest.TestCase):
    def test_topic_change_does_not_prime_next_answer(self):
        prev=[["What is the Milky Way?","The galaxy containing our solar system."],
              ["What is a parsnip?","It is a root vegetable."]]
        self.assertEqual(dialogue("How does a telescope focus light?",prev),[])
        self.assertEqual(dialogue("What is it good for?",prev),prev[1:])
        self.assertEqual(dialogue("Which stars are part of the Milky Way?",prev),prev[:1])
    def test_context_chain_and_correction(self):
        prev=[["What is wind?","Moving air."],["Explain how a bicycle pump works.","It compresses air."],
              ["How does it prevent backflow?","It has a valve."]]
        self.assertEqual(dialogue("What happens if that valve leaks?",prev),prev[1:])
        self.assertEqual(dialogue("Explain how a bicycle pump works.",prev),[])
        self.assertEqual(dialogue("Why?",prev),prev[1:])
    def test_do_not_pass_retained_account_answers_to_generator(self):
        prev=[["What is my favorite color?","Your favorite color is Aqua."],
              ["What is my name?","Your name is Riley."]]
        self.assertEqual(dialogue("Tell me a story about it.",prev),[])
    def test_actions_and_model_failures_never_become_prompts(self):
        prev=[["hi","Hello! What would you like to work on?"],["create a file","I have created a file."],
              ["previous question?","Your previous message was “hello”"],["/run ID","Run now?"]]
        self.assertEqual(dialogue("What is that?",prev),[])
        for answer in ("I deleted the folder", "I’ve run it", "I saved that file.", "I opened your text editor.", "Script was executed"):
            self.assertTrue(unverified_action(answer),answer)
        self.assertFalse(unverified_action("A file may contain newlines."))
    def test_duplicate_detection(self):
        messages=[dict(role='system',content=CHAT),dict(role='user',content='hello'),
                  dict(role='assistant',content='How can I help you today?'),dict(role='user',content='Who are you?')]
        self.assertTrue(repeated('Who are you?','How can I help you today?',messages))
        self.assertFalse(repeated('hello','How can I help you today?',messages))
    def test_requested_format_is_independent_of_the_subject(self):
        self.assertIn('two-sentence',prompt_for('Describe cells in 2 short sentences',CHAT))
        self.assertIn('three-sentence',prompt_for('three-sentence description of a star',CHAT))
        self.assertEqual(CHAT,prompt_for('How do I connect blocks?',CHAT))
    def test_ellipsis_and_long_context_do_not_invent_user_names(self):
        state=WorkingContext()
        state.remember('My bicycle is called Fern.','Noted.')
        for i in range(16):state.remember('Tell me fact '+str(i),'Some text about plants.')
        self.assertIn('Fern',state.recall("What is my bicycle's name?"))
        self.assertIn('fact 15',state.recall('What was my previous message?'))
        state.reset()
        self.assertNotIn('Fern',state.recall("What is my bicycle's name?"))
        self.assertFalse(state.export())
if __name__=='__main__':unittest.main()
