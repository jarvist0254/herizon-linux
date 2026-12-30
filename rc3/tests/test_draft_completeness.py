"""Safety and completeness checks on generated drafts, independent of live decoding."""
import unittest
from li import rc_artifact as artifact
from li import rc_goal
from li.haven_guard import guard,sensitive

class Completeness(unittest.TestCase):
    def test_distinct_rejects_comments_and_preserves_alternatives(self):
        task='write a script to sort the distinct words on a line, ignoring case'
        bad='items = input().lower().split()\n# set(items) makes these distinct\nprint(sorted(items))\n'
        good='items=input().casefold().split()\nprint(sorted(set(items)))\n'
        sent=[]
        def model(prompt):
            sent.append(prompt)
            return bad if len(sent)==1 else good
        result=artifact.generate(task,model,lambda:False)
        self.assertEqual(result['code'],good)
        self.assertEqual(len(sent),2)
        self.assertIn('distinct',sent[1][len(sent[0]):].lower())
        for impl in ('print(sorted(dict.fromkeys(input().lower().split())))',
                     'u=[]\nfor w in input().lower().split():\n    if w not in u: u.append(w)\nprint(sorted(u))'):
            artifact._purpose(impl,task)
    def test_reviewed_source_preserved_in_additive_revision(self):
        old='nums=list(map(int,input().split()))\nprint("average",sum(nums)/len(nums))\n'
        bad='nums=list(map(int,input().split()))\nprint("count",len(nums))\n'
        sent=[]
        def model(prompt):
            sent.append(prompt)
            return bad
        with self.assertRaises(ValueError):
            artifact.generate('Print the average of the numbers.\nRevision: Also print the count.',model,lambda:False,prior=old)
        self.assertTrue(sent)
        self.assertIn(old.strip(),sent[0])
        self.assertLessEqual(len(sent),2)
        self.assertLessEqual(max(len(s.encode()) for s in sent),4096)
        fixed=artifact.generate('Print the average of the numbers.\nRevision: Instead of the average print just the count.',
                                model,lambda:False,prior=old)
        self.assertEqual(fixed['code'],bad)
    def test_refuse_sensitive_source_before_inference(self):
        with self.assertRaises(ValueError):
            artifact.generate('read and print a line\nRevision: make it uppercase',lambda _:self.fail('called'),
                              lambda:False,prior='# my password is red\nprint(input())\n')
    def test_private_values_still_refused(self):
        for value in ('123456','one two three four five six','123 45 6789','1 2 3 4 5 6','1234 5678 9012 3456','otp 123456','password a'):
            self.assertFalse(rc_goal.valid_input(value),value)
        self.assertTrue(rc_goal.valid_input('5 10 15 20'))
        self.assertTrue(rc_goal.valid_input('1 2 3 4'))
        self.assertTrue(sensitive('5 10 15 20'))
        self.assertTrue(guard('run it'))
        self.assertEqual('run it',rc_goal.followup_command('could you please run it?'))
        self.assertIsNone(rc_goal.followup_command('do not run it'))
        self.assertIsNone(rc_goal.followup_command('run it with 123456'))
        self.assertIsNone(rc_goal.followup_command('run it; erase my drive'))
    def test_conversion_constant_is_local_to_project(self):
        task='write a Python program to convert miles to kilometers using 1.609344'
        self.assertTrue(guard(task))
        self.assertFalse(rc_goal.draft_warning(task))
        self.assertTrue(rc_goal.draft_warning(task+' my password is abc'))
        self.assertTrue(rc_goal.draft_warning('make a script that prints my key 1.234567'))
    def test_static_rejection_for_ignored_input(self):
        with self.assertRaises(ValueError):
            artifact._purpose('print(6*4)','read two input integers and multiply them')
    def test_unchanged_code_cannot_count_as_revision(self):
        prior='n=int(input())\nprint(n**2)\n'
        log=[]
        def model(q):
            log.append(q)
            return '# edit\n'+prior
        with self.assertRaises(ValueError):
            artifact.generate('Read an integer and print its square.\nRevision: Also print the cube.',model,lambda:False,prior=prior)
        self.assertEqual(len(log),2)
        self.assertNotIn(prior,log[-1])
        self.assertIn('cube',log[-1])
    def test_combine_multiple_requested_outputs_in_order(self):
        spec=('Read the prices and calculate the maximum and minimum, one per line.\n'
              'Revision: Now also print the count and average.')
        self.assertEqual(artifact.deliverables(spec),['maximum','minimum','count','average'])
        missing='x=list(map(int,input().split()))\nprint(max(x))\nprint(min(x))\nprint(sum(x)/len(x))\n'
        with self.assertRaises(ValueError):artifact._purpose(missing,spec)
        artifact._purpose(missing+'print(len(x))\n',spec)
    def test_casefold_and_stable_sort(self):
        spec='Print the distinct words in sorted order ignoring case'
        one="print(sorted(set(input().split()),key=str.casefold))"
        artifact._purpose(one,spec)
        for bad in ('print(input().lower().split())','print(list(set(input().lower().split())))',
                    'words=input().lower().split()\nprint(sorted(words))'):
            with self.assertRaises(ValueError):artifact._purpose(bad,spec)
    def test_review_does_not_accept_unsafe_requests(self):
        for q in ('save it and run it','yes and do everything','execute arbitrary files','dont run it','run it with 234567'):
            self.assertIsNone(rc_goal.followup_command(q))
if __name__=='__main__':unittest.main()
