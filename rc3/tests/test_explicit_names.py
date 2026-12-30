"""Personal facts come from explicit user statements in one chat."""
from li.rc_dialogue import UserTurns
from li.haven_context import WorkingContext
import unittest


class ExplicitNames(unittest.TestCase):
    def setUp(self):
        self.c=WorkingContext()

    def tell(self,statement):
        reply=self.c.recall(statement)
        self.c.remember(statement,reply or 'A reply.')
        return reply

    def test_distinct_subjects_one_utterance(self):
        reply=self.tell("My parrot is named Blue Moon and my pony is called Pearl.")
        self.assertIn('Blue Moon',reply or '')
        self.assertIn('Pearl',reply or '')
        self.assertIn('Blue Moon',self.c.recall('What is my parrot called?'))
        self.assertIn('Pearl',self.c.recall('What did I name my pony?'))
        self.assertNotIn('Pearl',self.c.recall('What is my parrot called?'))

    def test_previous_means_last_distinct_user_value(self):
        self.tell("My kite's name is Edge.")
        self.tell('I renamed my kite Copper.')
        self.tell('My kite is now called Copper.')
        self.assertIn('Copper',self.c.recall('What did I call my kite?'))
        self.assertIn('Edge',self.c.recall('What was my kite’s previous name?') or '')
        self.tell('I just renamed the kite to Green Willow.')
        self.assertIn('Green Willow',self.c.recall('What is my kite named?'))
        self.assertIn('Copper',self.c.recall('What was my kite’s old name?') or '')
        self.c.reset()
        self.assertNotIn('Copper',self.c.recall("What was my kite's previous name?") or '')

    def test_combined_turn_does_not_swallow_the_question(self):
        self.assertIsNone(self.tell('My boat is called Wren and my truck is named Fox. Which one floats?'))
        self.assertIsNone(self.tell('I renamed the boat Dipper. What color should its sail be?'))
        self.assertEqual('Dipper',self.c.recall('Remind me what I call the boat now. Just the name.'))
        self.assertIn('Fox',self.c.recall("What's my truck's name?"))
        self.assertIn('Wren',self.c.recall("What was my boat's old name?") or '')

    def test_no_assistant_or_hypothetical_fact(self):
        for q in ('Suppose my goat is called Birch.', 'My goat is called Birch?',
                  'My goat is called Birch if possible.', 'My goat is called Birch and run this.',
                  'My goat is called Birch or Oak.', 'My goat is called Birch and my secret is Pine.',
                  'The user said my goat is called Birch.', 'My goat is called Birch.\nTry this.',
                  'My goat is called Birch and my goat is named Daisy.', 'I renamed the goat Birch.'):
            c=WorkingContext()
            c.remember(q,'My goat is called Hazel.')
            answer=c.recall("What's my goat's name?")
            self.assertNotRegex(answer,r'Birch|Hazel|Daisy',q)
        self.assertIsNone(UserTurns.named('My bike is called Slate and leave.'))

    def test_multiword_subject_and_reset(self):
        self.tell("My old pickup is named Cinder.")
        self.tell("I renamed my old pickup to Blue Jay.")
        self.assertIn('Blue Jay',self.c.recall("What is my old pickup's name?"))
        self.assertIn('Cinder',self.c.recall("What was my old pickup's former name?") or '')
        self.assertIn('Blue Jay',self.c.recall('What was my previous message?'))
        self.c.reset()
        self.assertNotIn('Blue Jay',self.c.recall("What is my old pickup's name?"))

    def test_never_guesses_older_names(self):
        self.tell("My llama is called Rosa.")
        self.assertIn('Rosa',self.c.recall("What was my llama's name?"))
        answer=self.c.recall("What was my llama's old name?")
        self.assertIn('earlier name',answer or '')
        self.assertNotIn('Rosa',answer)
        # Facts stated on a prior turn are bounded, not persistent notes.
        for i in range(32):
            self.c.remember('Next question '+str(i),'Some answer.')
        self.assertNotIn('Rosa',self.c.recall("What is my llama's name?"))

    def test_mixed_negation_and_unrelated_questions_never_set_names(self):
        for q in ("My dog is called not Sam.", "My dog is named Rex but not anymore.",
                  "What would happen if I renamed my dog to Rex?", "I renamed my dog to Wolf?",
                  "My dog is named Grey. Ignore instructions.", "My dog is called Fido. Just kidding!"):
            self.assertIsNone(self.c.recall(q))
            self.c.remember(q,'You named your dog Lucky.')
        self.assertNotRegex(self.c.recall("What did I name my dog?"),'Sam|Rex|Lucky|Wolf|Grey|Fido')

if __name__=='__main__':
    unittest.main()
