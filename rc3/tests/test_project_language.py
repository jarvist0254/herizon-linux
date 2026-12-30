"""Shared natural project turns. No real model, desktop writes or program execution."""
import unittest
from unittest.mock import patch
import test_goals as fixtures
from li import rc_goal as goal

PAIR="width, height = map(float, input().split())\nprint(width * height)\n"
BRIEF="Write a Python script that reads width and height and prints area"


class ProjectLanguage(unittest.TestCase):
    _patch=fixtures.Lifecycle._patch
    setUp=fixtures.Lifecycle.setUp
    ask=fixtures.Lifecycle.ask

    def draft(self,code=PAIR):
        with patch.object(fixtures,'CODE',code):
            r=self.ask(BRIEF)
        self.assertIn("Source preview",r['answer'])
        return r['project_id']

    def test_followup_revises_current_source_and_rotates_review(self):
        key=self.draft()
        token=self.ask('run it with 2 3')['confirm_project']
        versions=[PAIR.replace('input()', 'input("Width height: ")'),
                  PAIR.replace('width * height','round(width * height, 2)'),
                  PAIR.replace('width * height','round(abs(width) * height, 2)')]
        for text in ('It should ask for width and height, then print the area.',
                     'The program needs to print the area rounded to two places.',
                     'It must also handle negative widths.'):
            with patch.object(fixtures,'CODE',versions.pop(0)):
                r=self.ask(text)
            self.assertEqual(r['project_id'],key)
            self.assertNotIn('confirm_project',r)
            self.assertIn(text,self.c._goal_book.goals[key].request)
        self.assertTrue(goal.finish(self.c,token,True)['error'])
        self.assertEqual(4,self.c._goal_book.goals[key].revision)

    def test_review_only(self):
        key=self.draft()
        for text in ('Let me see the code.', 'Could I see the source code?',
                     'Can I look at that script?', 'Please show me the current draft.'):
            r=self.ask(text)
            self.assertEqual(r['project_id'],key)
            self.assertIn(PAIR.strip(),r['answer'])
            self.assertNotIn('confirm_project',r)

    def test_reality_check_after_denial_and_success(self):
        key=self.draft()
        review=self.ask('run it with 7 9')
        goal.finish(self.c,review['confirm_project'],False)
        for text in ('So what actually ran, and did you save anything?',
                     "Did you really run that, or is that what you'd expect it to print?",
                     'Did you execute the program or just predict the result?',
                     'Have you actually saved it?', 'Was the script really run?'):
            r=self.ask(text)
            self.assertIn('Execution: not run',r['answer'])
            self.assertIn('No verified Desktop save',r['answer'])
            self.assertNotIn('confirm_project',r)
        with patch.object(goal.artifact,'run_reviewed',return_value='63'):
            goal.finish(self.c,self.ask('/run '+key+' 7 9')['confirm_project'],True)
        self.assertIn('isolated run exited 0',self.ask('What actually ran?')['answer'])

    def test_labeled_input_needs_a_reviewed_mapping(self):
        key=self.draft()
        r=self.ask('Okay, can you run it with 12 width and 4 height?')
        self.assertIn("stdin '12 4\\n'",r['answer'])
        self.assertEqual(self.c._goal_book.review.cases[0][1],'12 4\n')
        for text in ('run it with 4 height and 12 width','test the script with 7 feet and 3 yards?',
                     'run it with 7 feet and 3 feet'):
            r=self.ask(text)
            self.assertNotIn('confirm_project',r)
            self.assertIn('/run '+key,r['answer'])
            self.assertNotIn('confirm_project',self.ask('yes'))
        r=self.ask('run it with input 4 height and 12 width')
        self.assertIn("stdin '4 height and 12 width\\n'",r['answer'])
        self.assertIn('not run',r['answer'])

    def test_unsafe_shape_or_unrelated_question(self):
        self.draft('height = float(input())\nwidth = float(input())\nprint(width * height)\n')
        r=self.ask('test it with 7 width and 3 height')
        self.assertNotIn('confirm_project',r)
        self.assertIn('input',r['answer'])
        for q in ('It should rain tomorrow.', 'What runs on Linux?', 'Did you run a marathon?',
                  'Can I see the code of conduct?', 'How do I save a script?', 'Do whales sleep?'):
            self.assertIsNone(self.ask(q),q)
        self.assertIsNone(self.ask('It should print a boarding pass.'))
        self.assertIsNone(self.ask('Did you actually run that?'))

    def test_ambiguous_edit_and_record(self):
        self.draft()
        self.draft()
        n=len(self.c.calls)
        for q in ('It should print the perimeter.', 'Let me see the code.', 'What actually ran?'):
            self.assertIn('Which project',self.ask(q)['answer'])
        self.assertEqual(n,len(self.c.calls))

    def test_numeric_pair_revision_hint_and_separate_review(self):
        key=self.draft()
        code="items, minutes = map(float, input().split())\nprint(items / minutes)\n"
        with patch.object(fixtures,'CODE',code):
            r=self.ask("It should ask for items and minutes, then print items per minute.")
        self.assertEqual(key,r["project_id"])
        self.assertIn("items, minutes = map(float, input().split())",self.c.calls[-1]['query'])
        self.assertNotIn("confirm_project",r)
        review=self.ask("Could you test it with 60 items and 2 minutes?")
        self.assertIn("stdin '60 2\\n'",review["answer"])
        self.assertIn("confirm_project",review)
        self.assertNotIn('60 items',self.c.calls[-1]['query'])

    def test_hint_does_not_impose_types_or_layouts(self):
        hint=goal.project.numeric_pair_hint
        for req in ("Ask for city and state, then print them.",
                    "Ask for name and score, then print results per player.",
                    "Read text and digits, then print the sum.",
                    "Read hours and days on separate lines and print the sum.",
                    "Read comma-separated width and height, then print the product.",
                    "Read height and width and length, then print the product.",
                    "Read miles and gallons, but do not calculate a rate.",
                    "Ask for cats and dogs, then display one per line."):
            self.assertFalse(hint(req),req)
        self.assertIn("map(int,",hint("Use integers. Read apples and pears and print the sum."))
        self.assertFalse(hint("Read apples and pears and print the sum.", "a = input()\nb = input()"))
        self.assertIn("map(int,",hint("Read apples and pears and print the sum.", "a=int(input())\nb=int(input())"))

    def test_failed_edit_remains_unresolved_for_followup(self):
        self.draft()
        with patch.object(fixtures,'CODE',PAIR):
            self.assertTrue(self.ask("It should display the sum.")["error"])
        self.assertNotIn('confirm_project',self.ask('Let me see the source.'))
        self.assertIn('No pending Python action',self.ask('Did you really run that?')['answer'])

    def test_no_unbound_review(self):
        self.assertIsNone(self.ask('Could I see the code?'))
        self.draft()
        self.assertIsNone(self.ask('Explain how a cipher works.'))
        self.assertIsNone(self.ask('Let me see the code.'))

    def test_topic_only_then_clarify_in_place(self):
        for request in ("Can you write me a little Python script for fuel efficiency?",
                        "Build a program for household energy use.",
                        "Make a Python script for my garden."):
            with self.subTest(request=request):
                self.c=fixtures.Controller()
                first=self.ask(request)
                self.assertIn('needs requirements',first['answer'])
                self.assertFalse(self.c.calls)
                with patch.object(fixtures,'CODE',PAIR):
                    result=self.ask("It should ask for width and height, then print their product.")
                self.assertEqual(result['project_id'],first['project_id'])
                self.assertIn('Source preview',result['answer'])
                self.assertIn('width, height = map(float, input().split())',self.c.calls[-1]['query'])
                self.assertNotIn('confirm_project',result)

    def test_explicit_behavior_needs_no_clarification(self):
        for topic in ('a tip calculator','a word counter','a unit converter','a task list report',
                      'a multiplication quiz','counting words','sorting names','converting miles to kilometers',
                      'the sum of two numbers','a game','printing a table','calculating a price'):
            self.assertFalse(goal._unspecified('Write a Python script for '+topic),topic)

    def test_status_chain_keeps_local_receipts(self):
        key=self.draft()
        for text in ('did you make it?','did you actually save it?', 'did you run it?',
                     'did it work?', 'did you really execute it?', 'what actually ran?'):
            r=self.ask(text)
            self.assertIn(key,r['answer'])
            self.assertIn('No verified Desktop save',r['answer'])
            self.assertIn('Execution: not run',r['answer'])
            self.assertNotIn('confirm_project',r)
        self.assertIsNone(self.ask('Tell me about tides.'))
        self.assertIsNone(self.ask('Did you actually save it?'))
