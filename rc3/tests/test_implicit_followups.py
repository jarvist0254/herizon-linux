"""Personal recall and implicit references in ordinary language."""
import unittest
from li.rc_dialogue import dialogue,name_question
from li.haven_memory import _command
from li.rc_goal import handle
import test_goals


class Followups(unittest.TestCase):
    def test_second_person_and_first_person(self):
        for text in ('say my name', 'please repeat my name', 'can you say my name again?'):
            self.assertFalse(name_question(text))
            self.assertEqual(_command(text),('who',None,None))
        for text in ("hey, what's your name exactly?","what's your name by the way?"):
            self.assertTrue(name_question(text),text)
            self.assertIsNone(_command(text))
        for text in ('say my name in French', 'do not say my name','what does say my name mean?'):
            self.assertIsNone(_command(text))

    def test_short_mine_and_yours_are_bound_to_the_last_name_question(self):
        from li.haven_context import WorkingContext
        for known in (True,False):
            ctx=WorkingContext()
            if known:ctx.recall("My name is Rowan.")
            ctx.remember("your name exactly?","Herizon")
            self.assertIn('Rowan' if known else 'know your name',ctx.recall("what’s mine?"))
            ctx.remember("What is my name?","Example answer.")
            self.assertIn('Herizon',ctx.recall("and yours?"))
            ctx.remember("Explain gravity.","Things attract one another.")
            self.assertNotIn('Rowan',ctx.recall("what's mine?") or '')
            self.assertNotIn('Herizon',ctx.recall("and yours?") or '')

    def test_questions_about_parts_keep_the_previous_subject(self):
        rows=[['What is a compass?','A navigation aid.'],['How does a blender work?', 'A motor spins the blades.']]
        for question in ('Does the base get hot?', 'Why does the back vibrate?', 'Why is the top removable?',
                         'What happens on the inside?'):
            self.assertEqual(dialogue(question,rows),rows[-1:],question)
        for question in ('What is the top speed of a cheetah?', 'Why does the economy grow?',
                         'How does the back of a camera open?'):
            self.assertEqual(dialogue(question,rows),[],question)

    def test_request_for_an_idea_is_accepted_only_with_a_pending_brief(self):
        for words in ('yeah just pick something simple','please choose something useful',
                      'ok, you pick','you decide what it should do','go ahead and choose one'):
            c=test_goals.Controller()
            # “Choose something useful” is also a supported standalone
            # creative request. Only test context-dependent pronouns here.
            if words in ('yeah just pick something simple','ok, you pick','go ahead and choose one'):
                self.assertIsNone(handle(c,words),words)
            project=handle(c,'make a script')
            from unittest.mock import patch
            with patch('li.rc_goal._suggest',return_value={'project_id':project['project_id']}) as suggestion:
                result=handle(c,words)
                self.assertTrue(suggestion.called,words)
                self.assertEqual(result['project_id'],project['project_id'])
        for words in ('please choose something that reads my files','you decide, but do not write code',
                      'do not choose something useful'):
            c=test_goals.Controller()
            handle(c,'make a script')
            self.assertIsNone(handle(c,words),words)
            self.assertFalse(c.calls)
