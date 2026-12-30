"""Only use literal evidence from an eligible user statement."""
import unittest
from li.haven_context import WorkingContext
from li.rc_dialogue import dialogue

class GroundedFollowups(unittest.TestCase):
    def stated(self,q,*earlier):
        c=WorkingContext()
        for t in earlier:c.remember(t,'You bought a laptop and scored 150 points.')
        return c.recall(q) or ''

    def test_irregular_verbs_and_pronouns(self):
        for item,q in [('We bought a piano.', 'What did we buy?'),
                       ('I saw a fox.', 'What did I see?'),
                       ('We got a puppy.', 'What did we get?'),
                       ('I visited a farm.', 'What did I visit?'),
                       ('I have a ukulele.', 'What do I have?')]:
            with self.subTest(item=item):
                answer=self.stated(q,item)
                self.assertIn('“'+item.split(' ',2)[2].rstrip('.')+'”',answer)
                self.assertNotIn(item,answer)
                self.assertNotIn('laptop',answer)

    def test_verified_quantity_requires_the_same_item(self):
        for item,q in [('The green team scored three goals.', 'How many goals did they score?'),
                       ('I have seven marbles.', 'How many marbles do I have?'),
                       ('We found 17 pebbles.', 'How many pebbles did we find?'),
                       ('We bought four apples.','How many apples did we buy?'),
                       ('We collected twelve shells.', 'How many shells did we collect?')]:
            with self.subTest(item=item):
                answer=self.stated(q,item)
                value=item.rsplit(' ',2)[1]+' '+q.split()[2]
                self.assertIn('“'+value+'”',answer)
                self.assertNotIn(item,answer)
                self.assertNotIn('150',answer)
                self.assertNotIn(value,self.stated(q.replace(q.split()[2],'oranges'),item))
                self.assertNotIn(value,self.stated(q,item,"I have a hat."))

    def test_location_is_quoted_only_if_the_subject_matches(self):
        item='The keys are in the drawer.'
        for q in ('Where are they?', 'Where are the keys?'):
            self.assertIn('“in the drawer”',self.stated(q,item))
        for q in ('Where is the cat?', 'Where are we?', 'What are the keys?',
                  'Where are the keys made?', 'Where is Paris?'):
            self.assertFalse(self.stated(q,item))

    def test_no_invented_recollection_or_cross_subject_match(self):
        for q in ('What did we buy?','What did I see?','What did I get?'):
            self.assertIn('detail',self.stated(q).lower(),q)
        for item in ('I bought a piano.', 'We did not buy a piano.', 'We bought a piano?',
                     'We bought a piano and sold it.', 'Did we buy a piano?', 'We bought a secret.'):
            value=self.stated('What did we buy?',item)
            self.assertNotIn('piano',value)
            self.assertNotIn('secret',value)
            self.assertNotIn('laptop',value)

    def test_no_arithmetic_public_facts_command_or_draft_capture(self):
        item='We bought four apples.'
        for q in ('How many apples did they buy in total?', 'How many apples are left after we eat two?',
                  'How many people live in Paris?', 'What did I ask you to do?',
                  'What did I ask you to run?', 'What did I name my new file?',
                  'What do I have to do?', 'What did we buy yesterday and how do I cook it?',
                  'When did I buy this?', 'How many apples did the shop sell?', 'Run it'):
            # A file name can have an existing local response of its own.
            from li.rc_dialogue import stated_detail,normal
            self.assertIsNone(stated_detail(normal(q),item),q)
            self.assertEqual(self.stated(q,item),self.stated(q),q)

    def test_literally_extract_casing_and_untrusted_wording(self):
        self.assertIn('“a Yamaha Piano”',self.stated("What did we buy?", "We bought a Yamaha Piano!"))
        self.assertFalse(self.stated("Where is it?", "The bag is inside."))
        self.assertNotIn('code',self.stated("What did we buy?", "We bought a code."))
        self.assertNotIn('piano',self.stated("What did we buy?", "We bought a piano.", "I got a drum."))

    def test_reset_and_restore(self):
        c=WorkingContext()
        c.restore('We bought a painting.','Thanks.')
        q='What did we buy?'
        answer=c.recall(q)
        self.assertIn('painting',answer or '')
        c.remember(q,answer)
        self.assertNotIn(answer,str(dialogue('What is it?',c.export())))
        c.reset()
        self.assertNotIn('painting',c.recall(q) or '')
