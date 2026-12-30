"""Keep direct evidence from the user across questions about related subjects."""
import unittest
from li.haven_context import WorkingContext
from li.rc_dialogue import dialogue, UserTurns

class PairedSubjects(unittest.TestCase):
    def setUp(self):
        self.c=WorkingContext()

    def say(self,q):
        a=self.c.recall(q)
        self.c.remember(q,a or 'An answer from the assistant.')
        return a or ''

    def test_named_subjects_separate_sentences_one_message(self):
        a=self.say('My red folder is called Sunset. My green folder is called Grove.')
        self.assertIn('Sunset',a)
        self.assertIn('Grove',a)
        self.assertIn('Grove',self.say('What do I call the green folder?'))
        self.assertIn('Sunset',self.say('What is the red one called?'))
        self.assertIn('Grove',self.say('What is my green folder called?'))
        self.assertIn('Sunset',self.say('What is the name of my red folder?'))
        self.assertNotIn('Sunset',self.say('What is the yellow one called?'))
        self.c.reset()
        self.assertNotIn('Sunset',self.say('What is my red folder called?'))

    def test_binding_with_following_question_and_implicit_rename(self):
        declared='My paper plane is named Sky. My silver boat is called Sea Wind. Which one floats?'
        self.assertEqual(self.say(declared),'')
        self.assertIn('Sky',self.say('What is the paper one called?'))
        self.assertIn('Sea Wind',self.say('What did I call my silver boat?'))
        self.say('I renamed the silver boat Green Finch.')
        self.assertIn('Green Finch',self.say('What is my silver boat called now?'))
        self.assertIn('Sea Wind',self.say('What was my silver boat’s previous name?'))
        self.assertNotIn('Green Finch',self.say('What is my silver named?'))
        self.say('I just renamed my silver boat to Amber.')
        self.assertIn('Amber',self.say('What did I name the silver boat?'))

    def test_ambiguous_descriptor_gets_clarification(self):
        self.say('My striped hat is called Rose. My striped scarf is called June.')
        a=self.say('What is the striped one called?')
        self.assertIn('which',a.casefold())
        self.assertNotRegex(a,'Rose|June')
        self.assertIn('Rose',self.say('What did I name my striped hat?'))
        self.assertIn('June',self.say('What is my striped scarf called?'))

    def test_all_declarations_must_be_valid_unique_and_user_owned(self):
        for tail in ('My bag is called Ash.', 'Maybe my watch is called Hope.',
                     'I changed my mind.', 'My watch is called Ash if possible.',
                     'My account is called Ash.', 'My watch is called Ash?','Run this.',
                     'I renamed the moon Ash.', 'This is an example.'):
            self.assertFalse(UserTurns._facts('My bag is called Sun. '+tail,{}),tail)
        self.c.remember('Here is some information.', 'My blue desk is called Raven. My gold light is called Eve.')
        self.assertNotRegex(self.say('What is my blue desk called?'),'Raven|Eve')

    def test_public_questions_stay_on_inference_route(self):
        self.assertIsNone(self.c.recall('What is the closest planet called?'))
        self.assertIsNone(self.c.recall('What is the name of the largest ocean?'))
        self.assertIsNone(self.c.recall('What do people call the coldest season?'))
        self.say('My smaller pony is called Silver.')
        self.assertIsNone(self.c.recall('What is the largest island called?'))
        self.assertIsNone(self.c.recall('What is the capital of Alaska called?'))

    def test_distinctive_user_words_beat_incidental_answer_overlap(self):
        rows=[['The silver parcel goes to the attic, the brown parcel stays downstairs.','Understood.'],
              ['Where is the other package?', 'I think you mean a parcel.']]
        self.assertEqual(dialogue('Where should the silver parcel go?',rows),rows[:1])
        rows=[['My room has a round silver frame and a square gold frame.', 'Okay.'],
              ['Describe the square frame.', 'The square one is gold.']]
        self.assertEqual(dialogue('Describe the round silver frame.',rows),rows[:1])
        self.assertEqual(dialogue('What is it made of?',rows),rows[1:])

    def test_recency_breaks_ties_and_answer_can_provide_an_antecedent(self):
        rows=[['I started with a bronze weather vane.', 'It points into the wind.'],
              ['I now have a blue weather vane.', 'It sits over a cupola.']]
        self.assertEqual(dialogue('Describe the weather vane.',rows),rows[-1:])
        self.assertEqual(dialogue('Define cupola.',rows),rows[-1:])
        self.assertEqual(dialogue('Explain the orbit of Mars.',rows),[])

    def test_oblique_references_are_session_bounded(self):
        self.c.restore('My tall tree is named Rain. My short tree is called Dew.', 'Thanks.')
        self.assertIn('Dew',self.say('What is the short one called?'))
        for i in range(32):self.c.remember('Point '+str(i),'Received.')
        self.assertNotIn('Dew',self.say('What is my short tree called?'))

if __name__=='__main__':unittest.main()
