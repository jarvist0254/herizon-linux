"""Local answer boundaries and changed synthetic facts; no external network."""
import builtins
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from li import rc_local_answers as local


class LocalIntentTests(unittest.TestCase):
    def test_second_review_language_disambiguation(self):
        self.assertNotIn('French', local.prompt_guidance('Summarize my resume in 3 sentences.'))
        for prompt in ('¿Cuánto espacio libre hay?', 'Por favor, explique qué es la RAM',
                       'Explain RAM in Danish in two sentences.', 'Explain in Swedish what RAM is.',
                       'Explain RAM in العربية in two sentences.'):
            with self.subTest(prompt=prompt):
                self.assertIsNone(local.answer(prompt))
                self.assertNotIn('French', local.prompt_guidance(prompt))
        self.assertEqual(local._intent('How much free space is left in storage?'), 'disk')

    def test_second_review_concepts_other_devices_and_app_versions_defer(self):
        for prompt in ('What is free disk space?', 'What is memory usage?',
                       'How does an internet connection work?', 'What is the capacity of a USB drive?',
                       'How much memory does a human brain have?', 'How much RAM does a Raspberry Pi 5 have?',
                       'What version of Git is installed on my Linux machine?',
                       'What Git version is installed on my Linux machine?',
                       'Quelle version de Firefox est installée sur mon ordinateur ?',
                       'What is the current Debian release?',
                       'How much free disk space does my friend have?',
                       'How much available RAM do other devices have?'):
            with self.subTest(prompt=prompt):
                self.assertIsNone(local.answer(prompt))

    def test_review_french_machine_and_concept_phrases(self):
        cases = (
            ('Quel noyau Linux est installé ?', 'noyau'),
            ("Quel est l’espace libre sur /home ?", '/home'),
            ("Quel est l’état du réseau ?", 'interfaces'),
            ('Suis-je connectée à Internet ?', 'internet'),
            ("Vérifier l’espace libre sur /", '/'),
            ('Indique la RAM disponible.', 'mémoire'),
            ('Définis la RAM en deux phrases.', 'mémoire vive'),
        )
        for prompt, word in cases:
            with self.subTest(prompt=prompt):
                self.assertEqual(local.language(prompt), 'fr')
                response = local.answer(prompt)
                self.assertIsNotNone(response)
                self.assertIn(word.casefold(), response.casefold())

    def test_review_nonlocal_other_formats_and_languages_defer(self):
        prompts = (
            'What is a kernel?', 'How does the Linux kernel work?',
            'What is a Linux distribution?', 'What version of Python is installed on Linux?',
            'Is shopping online safe?', 'What is online privacy?', 'Do you work offline?',
            'Is github.com online?', "Qu’est-ce qu’une connexion Internet ?",
            'How do I check my Wi-Fi password?', 'How do I check disk health?',
            'How many types of computer memory are there?', 'What is the capacity of a DVD drive?',
            'Explain what RAM is in Spanish', 'Explain what RAM is in 6 sentences',
            'Explain RAM in Danish.', 'Explain RAM in العربية.',
            'Describe RAM in seven sentences.', 'Explain RAM as a list.', 'Explain RAM in bullet points.',
            'How much RAM does my computer have in one sentence?',
        )
        for prompt in prompts:
            with self.subTest(prompt=prompt):
                self.assertIsNone(local.answer(prompt))

    def test_machine_paraphrases(self):
        cases = {
            'How much free disk space do I have?': 'disk',
            'How much storage does my computer have?': 'disk',
            'Please report available storage on /home.': 'disk',
            'Combien d’espace libre reste sur mon disque ?': 'disk',
            'How much RAM does my computer have?': 'memory',
            'Show available memory on this machine.': 'memory',
            'Combien de mémoire vive est disponible ?': 'memory',
            'Which version of Linux am I running?': 'release',
            'What kernel version is running on this system?': 'release',
            'Quelle version de Linux est installée ?': 'release',
            'How can I check whether my computer is connected to the Internet?': 'network',
            'Check my network connection.': 'network',
            'Am I online?': 'network',
            'Can you check whether my computer is connected to the internet?': 'network',
            'Suis-je connecté à Internet ?': 'network',
        }
        for prompt, expected in cases.items():
            with self.subTest(prompt=prompt):
                self.assertEqual(local._intent(prompt), expected)

    def test_unrelated_compound_and_action_requests_fall_through(self):
        prompts = (
            'Find my invoice and check disk space.',
            'What is the total amount of invoice AE-INV-4821?',
            'Write a reminder to send invoice AE-INV-4821 tomorrow.',
            'Write a polite invoice reminder for Marie tomorrow.',
            'Explain the difference between RAM and disk.',
            'How much RAM does Windows need?',
            'How much RAM is used by the browser?',
            'How much disk space does my project occupy?',
            'Check whether my phone is connected to the internet.',
            'Are you connected to the internet?',
            'Are you currently online?',
            'Do you have internet access?',
            'Es-tu connecté à Internet ?',
            'Explain RAM speed in three sentences.',
            'What is an internet connection?',
            'How do I free disk space?',
            'Which Linux version should I install?',
            'What is the latest Linux version?',
            'How much free disk space and available RAM do I have?',
            'Which Linux version is installed and how much RAM is available?',
            'What is memory?',
            '/plan open a file',
            'Show me the folder that contains disk space reports.',
        )
        for prompt in prompts:
            with self.subTest(prompt=prompt):
                self.assertIsNone(local.answer(prompt))

    def test_english_french_and_sentence_counts(self):
        cases = (
            ('Explain in one sentence what RAM is.', 'RAM', 1),
            ('Explain in three simple sentences what RAM is.', 'RAM', 3),
            ('Give me a 3-sentence explanation of RAM.', 'RAM', 3),
            ('Donne une explication de la RAM en trois phrases.', 'mémoire vive', 3),
            ('Describe computer memory in two short sentences.', 'memory', 2),
            ("Explique en trois phrases simples ce qu’est la mémoire RAM.", 'mémoire vive', 3),
            ("Explique-moi en français ce qu’est un système d’exploitation, en trois phrases simples.", 'ordinateur', 3),
            ('Explain what an operating system does in four sentences.', 'operating system', 4),
            ('Explain what RAM is in French in one sentence.', 'mémoire vive', 1),
        )
        for prompt, word, count in cases:
            with self.subTest(prompt=prompt):
                answer = local.answer(prompt)
                self.assertIsNotNone(answer)
                self.assertIn(word.casefold(), answer.casefold())
                self.assertEqual(answer.count('.'), count)
                if local.language(prompt) == 'fr':
                    self.assertNotIn('computer', answer.casefold())

    def test_general_format_guidance_is_advisory(self):
        self.assertEqual(local.sentence_count('En deux phrases courtes, résume ceci.'), 2)
        self.assertEqual(local.sentence_count('Give me a 3-sentence explanation.'), 3)
        self.assertIsNone(local.sentence_count('Give me three examples.'))
        self.assertIn('French', local.prompt_guidance('Explain this in French in three sentences.'))
        self.assertIn('exactly 3', local.prompt_guidance('Explain this in French in three sentences.'))
        self.assertNotIn('English', local.prompt_guidance('¿Qué es la memoria?'))
        self.assertEqual(local.language('Explain what mémoire vive means.'), 'en')

    def test_invoice_reminder_preserves_date_and_requested_language(self):
        cases = (
            ('Write a polite reminder to send an invoice tomorrow.', 'tomorrow'),
            ('Draft a friendly message asking them to forward the invoice on Friday.', 'on friday'),
            ('Rédige un rappel courtois pour envoyer une facture demain.', 'demain'),
            ('Écris un message professionnel pour transmettre la facture le 12 février 2028.', '12 février 2028'),
            ('Write a polite reminder in French to send an invoice tomorrow.', 'demain'),
            ('Rédige en anglais un rappel poli pour envoyer la facture demain.', 'tomorrow'),
        )
        for prompt, date in cases:
            with self.subTest(prompt=prompt):
                answer = local.answer(prompt)
                self.assertIsNotNone(answer)
                self.assertIn(date, answer.casefold())
                self.assertIn('Bonjour' if local.language(prompt) == 'fr' else 'Hello', answer)


class GroundingTests(unittest.TestCase):
    def test_second_review_untrusted_paths_are_never_truncated_to_another_mount(self):
        stat = SimpleNamespace(f_frsize=1, f_bsize=1, f_blocks=4 * local._GIB,
                               f_bfree=3 * local._GIB, f_bavail=2 * local._GIB)
        mounts = {'/': 'ext4', '/home': 'xfs', '/mnt/données': 'ext4'}
        prompts = ('Show free disk space on ~/', 'Show free disk space on ~/home',
                   'Show free disk space on ./home', 'Show free disk space on ../home',
                   'Show free disk space on //home', 'Show free disk space on file:///home',
                   'Show free disk space on /home/été', 'Show free disk space on /home/$USER',
                   'Show free disk space on /home/*', 'Show free disk space on /home/?',
                   'Show free disk space on C:\\', 'How much free space is on my USB drive?',
                   'Show free disk space on the boot partition.', 'Show free disk space on disk C.')
        with patch.object(local, '_mounts', return_value=mounts), \
             patch.object(local.os, 'statvfs', return_value=stat) as probe:
            for prompt in prompts:
                with self.subTest(prompt=prompt):
                    before = probe.call_count
                    local.answer(prompt)
                    self.assertEqual(probe.call_count, before)
            self.assertIn('/mnt/données', local.answer('Show free disk space on /mnt/données'))
            self.assertIn('/home', local.answer("Quel est l’espace libre sur la partition home ?"))
            self.assertEqual([c.args[0] for c in probe.call_args_list], ['/mnt/données', '/home'])

    def test_disk_uses_current_values_for_two_mounts_and_no_network_fs(self):
        rows = [SimpleNamespace(f_frsize=1024, f_bsize=512, f_blocks=4000000,
                                f_bfree=2000000, f_bavail=1500000),
                SimpleNamespace(f_frsize=4096, f_bsize=512, f_blocks=9000000,
                                f_bfree=4000000, f_bavail=1000000)]
        with patch.object(local, '_mounts', return_value={'/': 'ext4', '/home': 'xfs', '/net': 'nfs'}), \
             patch.object(local.os, 'statvfs', side_effect=rows) as stat:
            first = local.answer('Show free space on / and /home.')
            self.assertIn('1.43 GiB available', first)
            self.assertIn('1.91 GiB free', first)
            self.assertIn('3.81 GiB available', first)
            self.assertEqual([c.args[0] for c in stat.call_args_list], ['/', '/home'])
            no_probe = local.answer('Check free disk space on /net.')
            self.assertIn('no measurement was made', no_probe)
            self.assertEqual(stat.call_count, 2)

    def test_quoted_mount_with_spaces_is_a_single_exact_path(self):
        stat = SimpleNamespace(f_frsize=1, f_bsize=1, f_blocks=4 * local._GIB,
                               f_bfree=3 * local._GIB, f_bavail=2 * local._GIB)
        with patch.object(local, '_mounts', return_value={'/media/Work Drive': 'ext4'}), \
             patch.object(local.os, 'statvfs', return_value=stat) as probe:
            answer = local.answer('Show free disk space on "/media/Work Drive".')
        self.assertIn('2.00 GiB available', answer)
        probe.assert_called_once_with('/media/Work Drive')

    def test_changed_values_and_probe_errors_are_visible(self):
        first = SimpleNamespace(f_frsize=1, f_bsize=1, f_blocks=4 * local._GIB,
                                f_bfree=3 * local._GIB, f_bavail=2 * local._GIB)
        second = SimpleNamespace(f_frsize=1, f_bsize=1, f_blocks=4 * local._GIB,
                                 f_bfree=2 * local._GIB, f_bavail=local._GIB)
        with patch.object(local, '_mounts', return_value={'/': 'ext4'}), \
             patch.object(local.os, 'statvfs', side_effect=[first, second, PermissionError('denied')]):
            self.assertIn('2.00 GiB available', local.answer('How much free disk space?'))
            self.assertIn('1.00 GiB available', local.answer('How much free disk space?'))
            self.assertIn('unavailable', local.answer('How much free disk space?'))
        with patch.object(local, '_mounts', side_effect=PermissionError('denied')):
            self.assertIn('unknown', local.answer('How much free disk space?'))

    def test_review_mount_normalization_home_and_failed_footer(self):
        stat = SimpleNamespace(f_frsize=1, f_bsize=1, f_blocks=4 * local._GIB,
                               f_bfree=3 * local._GIB, f_bavail=2 * local._GIB)
        with patch.object(local, '_mounts', return_value={'/': 'ext4', '/home': 'xfs', '/net': 'nfs'}), \
             patch.object(local.os, 'statvfs', return_value=stat) as probe:
            self.assertIn('/home (xfs)', local.answer('Check disk space on /home/.'))
            self.assertIn('/ (ext4)', local.answer('How much disk space on my home computer?'))
            self.assertNotIn('statvfs reading', local.answer('Check disk space on /net.'))
            self.assertIn('not listed', local.answer('Check disk space on /home/..'))
            self.assertEqual([c.args[0] for c in probe.call_args_list], ['/home', '/'])
        with patch.object(local, '_mounts', return_value={'/': 'ext4'}), \
             patch.object(local.os, 'statvfs', side_effect=PermissionError('denied')):
            self.assertNotIn('statvfs reading', local.answer('How much free disk space?'))

    def test_memory_uses_current_kernel_data_and_missing_fields(self):
        with patch.object(local, '_read', side_effect=[
            'MemTotal: 4194304 kB\nMemAvailable: 1048576 kB\n',
            'MemTotal: 8388608 kB\n',
            PermissionError('denied')]):
            self.assertIn('4.00 GiB', local.answer('How much RAM does my computer have?'))
            changed = local.answer('How much RAM does my computer have?')
            self.assertIn('8.00 GiB', changed)
            self.assertIn('unknown', changed)
            self.assertIn('unknown', local.answer('How much RAM does my computer have?'))

    def test_release_sources_are_separate_and_changed(self):
        values = ['PRETTY_NAME="Fictional Linux 7"\nVERSION_CODENAME=cedar\n', '13.7\n']
        with patch.object(local, '_read', side_effect=values), \
             patch.object(local.os, 'uname', return_value=SimpleNamespace(release='7.1-test')):
            answer = local.answer('Which version of Linux am I running?')
        for expected in ('Fictional Linux 7', 'cedar', '13.7', '7.1-test'):
            self.assertIn(expected, answer)
        with patch.object(local, '_read', side_effect=PermissionError('denied')), \
             patch.object(local.os, 'uname', side_effect=OSError('failed')):
            self.assertIn('unknown', local.answer('Which Linux version is installed?'))

    def test_network_layers_never_assert_internet_without_a_test(self):
        cases = (
            {'links': [('eth0', 'down')], 'routes': [], 'route_errors': [], 'dns': 0},
            {'links': [('eth0', 'up')], 'routes': [], 'route_errors': [], 'dns': 1},
            {'links': None, 'routes': [], 'route_errors': ['IPv4', 'IPv6'], 'dns': None},
            {'links': [('eth0', 'up')], 'routes': ['IPv4'], 'route_errors': [], 'dns': 1},
        )
        for facts in cases:
            with self.subTest(facts=facts), patch.object(local, '_network_facts', return_value=facts), \
                 patch('socket.socket', side_effect=AssertionError('network access attempted')):
                answer = local.answer('Check my internet connection.')
                self.assertIn('Internet reachability: unknown', answer)
                self.assertIn('resolution was not tested', answer)
                self.assertIn('no external connection', answer)
                if facts['route_errors']:
                    self.assertIn('unreadable', answer)

    def test_network_sources_are_local_and_route_flags_are_checked(self):
        source = {
            '/proc/net/route': ('Iface Destination Gateway Flags RefCnt Use Metric Mask MTU Window IRTT\n'
                                'eth0 00000000 0101A8C0 0001 0 0 0 00000000 0 0 0\n'),
            '/proc/net/ipv6_route': '',
            '/etc/resolv.conf': 'nameserver 127.0.0.53\n',
        }
        original_read = local._read
        def fake_read(path, limit=local._LIMIT):
            name = str(path).replace('\\', '/')
            if name.endswith('/operstate'):
                return 'up\n'
            return source[name]
        with patch.object(local, '_read', side_effect=fake_read), \
             patch.object(local.Path, 'iterdir', return_value=[local.Path('/sys/class/net/eth0')]), \
             patch('socket.socket', side_effect=AssertionError('network access attempted')):
            facts = local._network_facts()
        self.assertEqual(facts['routes'], ['IPv4'])
        self.assertEqual(facts['links'], [('eth0', 'up')])
        self.assertEqual(facts['dns'], 1)


if __name__ == '__main__':
    unittest.main()
