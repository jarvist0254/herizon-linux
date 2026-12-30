"""Selection and privacy checks for the Linux push-to-talk path."""
import unittest
from unittest.mock import patch
from li import rc_voice as voice

BUILTIN='alsa_input.pci-0000_00_1f.3.analog-stereo'
USB='alsa_input.usb-Plan_Headset-00.mono-fallback'
SINK='alsa_output.usb-Plan_Headset-00.analog-stereo'
BT='bluez_input.01_23_45_67_89_AB.1'
BTOUT='bluez_output.01_23_45_67_89_AB.7'


def source(name,**kw):
    row=dict(name=name,description='Studio Microphone',mute=False,state='SUSPENDED',
             volume={'mono':{'value':44000}},properties={},ports=[],active_port=None)
    return dict(row,**kw)


class Selection(unittest.TestCase):
    def pick(self,rows,default=BUILTIN,sink=SINK,chosen=None):
        return voice.select_microphone(rows,default,sink,chosen)['name']

    def test_unique_headset_on_active_usb_output(self):
        self.assertEqual(self.pick([source(BUILTIN),source(USB)]),USB)

    def test_bluetooth_addresses_match_across_profiles(self):
        self.assertEqual(self.pick([source(BUILTIN),source(BT)],sink=BTOUT),BT)
        self.assertEqual(self.pick([source(BUILTIN),source(BT)],sink=BTOUT.replace('AB','CD')),BUILTIN)

    def test_stereo_speakers_or_unrelated_outputs_do_not_switch_inputs(self):
        name='alsa_input.usb-Desk_Speakers-00.analog-stereo'
        self.assertEqual(self.pick([source(BUILTIN),source(name)],sink=name.replace('input','output')),BUILTIN)
        self.assertEqual(self.pick([source(BUILTIN),source(USB)],sink='hdmi'),BUILTIN)

    def test_explicit_microphone_wins_including_system_default(self):
        rows=[source(BUILTIN),source(USB)]
        self.assertEqual(self.pick(rows,chosen=BUILTIN),BUILTIN)
        self.assertEqual(self.pick(rows,chosen='@DEFAULT_SOURCE@'),BUILTIN)

    def test_explicit_disconnected_input_never_falls_back(self):
        with self.assertRaisesRegex(voice.VoiceError,'[Uu]navailable|[Dd]isconnected'):
            self.pick([source(BUILTIN)],chosen=USB)

    def test_single_mic_survives_default_monitor(self):
        self.assertEqual(self.pick([source(BUILTIN),source('speaker.monitor')],default='speaker.monitor'),BUILTIN)

    def test_no_guess_among_multiple_nonmatching_sources(self):
        with self.assertRaisesRegex(voice.VoiceError,'[Cc]hoose'):
            self.pick([source(BUILTIN),source(USB)],default='other.monitor',sink='hdmi')

    def test_no_monitor_even_with_unusual_name(self):
        for row in [source('speaker.monitor'),source('loop',monitor_of_sink=0),
                    source('output',properties={'device.class':'monitor'})]:
            with self.subTest(row=row), self.assertRaises(voice.VoiceError):
                self.pick([row],default=row['name'])
            with self.assertRaises(voice.VoiceError):
                self.pick([row],chosen=row['name'])

    def test_dead_port_excluded_without_rewriting_any_ports(self):
        data=source(USB,active_port='headset',ports=[dict(name='headset',availability='not available')])
        with self.assertRaises(voice.VoiceError):
            self.pick([data],chosen=USB)
        self.assertEqual(self.pick([data,source(BUILTIN)]),BUILTIN)

    def test_never_route_around_mute_or_zero_volume(self):
        for data in [source(USB,mute=True),source(USB,volume={'l':{'value':0},'r':{'value':0}})]:
            with self.subTest(row=data), self.assertRaisesRegex(voice.VoiceError,'muted|volume'):
                self.pick([source(BUILTIN),data])
        with self.assertRaisesRegex(voice.VoiceError,'muted'):
            self.pick([source(BUILTIN,mute=True),source(USB)],sink='speakers')

    def test_headset_metadata_works_without_brand_hint(self):
        inp=USB.replace('Plan_Headset','Wireless')
        self.assertEqual(self.pick([source(BUILTIN),source(inp,properties={'device.form_factor':'headset'})],
                               sink=SINK.replace('Plan_Headset','Wireless')),inp)

    def test_status_displays_a_clean_short_name(self):
        label=voice.mic_label(source(USB,description='Quiet\nUSB headset microphone'+('a'*220)))
        self.assertIn('USB',label)
        self.assertTrue(label.isprintable())
        self.assertLessEqual(len(label),60)


class Capture(unittest.TestCase):
    def test_broken_recorder_cannot_say_listening_or_leave_a_lock(self):
        import subprocess
        states=[]
        v=voice.VoiceSession(states.append)
        recorder=subprocess.Popen(['/usr/bin/false'],stdout=subprocess.PIPE)
        with patch.object(voice,'resolve_microphone',return_value=source(USB)), \
             patch.object(voice.subprocess,'Popen',return_value=recorder):
            with self.assertRaisesRegex(voice.VoiceError,'[Mm]ic'):
                v.start_capture()
        self.assertNotIn('listening',states)
        self.assertIsNone(v._capture)
        self.assertIsNone(v._audio_fd)
        v.close()

    def test_recorder_disconnect_is_never_transcribed_as_a_partial_command(self):
        import subprocess,threading
        states=[]
        complete=threading.Event()
        def observe(s):
            states.append(s)
            if s=='capture_complete':complete.set()
        v=voice.VoiceSession(observe)
        recorder=subprocess.Popen(['/usr/bin/python3','-Bc','import os,time;os.write(1,b"x"*12288);time.sleep(.35)'],stdout=subprocess.PIPE)
        with patch.object(voice,'resolve_microphone',return_value=source(USB)), \
             patch.object(voice.subprocess,'Popen',return_value=recorder), \
             patch.object(voice,'transcribe_pcm') as transcribe:
            try:
                v.start_capture()
                self.assertIn('listening',states)
                self.assertTrue(complete.wait(3))
                with self.assertRaisesRegex(voice.VoiceError,'[Mm]ic'):
                    v.finish_capture()
                transcribe.assert_not_called()
                self.assertIsNone(v._audio_fd)
            finally:
                v.close()

    def test_cancel_while_resolving_never_grabs_the_mic_after_stop(self):
        import threading
        v=voice.VoiceSession()
        started=threading.Event()
        resume=threading.Event()
        stopped=threading.Event()
        errors=[]
        def lookup(*args):
            started.set()
            resume.wait(3)
            return source(USB)
        def begin():
            try:v.start_capture()
            except voice.VoiceError as error:errors.append(str(error))
        def cancel():
            v.cancel()
            stopped.set()
        with patch.object(voice,'resolve_microphone',side_effect=lookup), \
             patch.object(voice.subprocess,'Popen',side_effect=OSError('late capture')) as spawn:
            worker=threading.Thread(target=begin)
            worker.start()
            try:
                self.assertTrue(started.wait(1))
                closer=threading.Thread(target=cancel)
                closer.start()
                self.assertTrue(stopped.wait(.6),'Stop waited for a blocking audio lookup')
            finally:
                resume.set()
                worker.join(3)
                closer.join(3)
            spawn.assert_not_called()
            self.assertTrue(errors)
        self.assertIsNone(v._audio_fd)

    def test_pre_cancelled_worker_never_launches(self):
        import threading
        token=threading.Event()
        token.set()
        v=voice.VoiceSession()
        with patch.object(voice,'resolve_microphone') as lookup,patch.object(voice.subprocess,'Popen') as spawn:
            with self.assertRaisesRegex(voice.VoiceError,'cancel'):
                v.start_capture(cancelled=token)
            lookup.assert_not_called()
            spawn.assert_not_called()
        self.assertIsNone(v._audio_fd)

    def test_shared_analog_card_label_includes_active_input_port(self):
        row=source(BUILTIN,description='Laptop Audio',active_port='analog-input-internal-mic',
                   ports=[dict(name='analog-input-internal-mic',description='Internal Microphone')])
        self.assertIn('Internal Microphone',voice.mic_label(row))

    def test_muted_default_does_not_trigger_automatic_capture_elsewhere(self):
        rows=[source(BUILTIN,mute=True),source(USB)]
        with self.assertRaisesRegex(voice.VoiceError,'muted'):
            voice.select_microphone(rows,BUILTIN,SINK)
        self.assertEqual(voice.select_microphone(rows,BUILTIN,SINK,USB)['name'],USB)

    def test_delayed_zero_level_during_wake_up_prevents_listening(self):
        import subprocess
        states=[]
        v=voice.VoiceSession(states.append)
        recorder=subprocess.Popen(['/usr/bin/python3','-Bc','import os,time;os.write(1,b"x"*4096);time.sleep(2)'],stdout=subprocess.PIPE)
        with patch.object(voice,'resolve_microphone',side_effect=[source(USB),voice.VoiceError('Mic volume is zero.')]), \
             patch.object(voice.subprocess,'Popen',return_value=recorder):
            try:
                with self.assertRaisesRegex(voice.VoiceError,'volume is zero'):
                    v.start_capture()
                self.assertNotIn('listening',states)
                self.assertIsNone(v._capture)
                self.assertIsNone(v._audio_fd)
            finally:v.close()


class StoppedCapture(unittest.TestCase):
    """Delay only the device reply. The capture worker and pipes are real."""
    def setUp(self):
        import subprocess
        self.states=[]
        self.row=source(USB,index=72,active_port='headset')
        self.session=voice.VoiceSession(self.states.append)
        self.addCleanup(self.session.close)
        recorder=subprocess.Popen(['/usr/bin/python3','-Bc',
            'import os,time;os.write(1,b"x"*8192);time.sleep(20)'],stdout=subprocess.PIPE)
        with patch.object(voice,'resolve_microphone',return_value=self.row), \
             patch.object(subprocess,'Popen',return_value=recorder):
            self.session.start_capture()
        self.assertEqual(self.states,['listening'])
        # Listening starts after the first 4096-byte read. The stopped-capture
        # trials require the entire 8192-byte fixture before pressing Done.
        import time
        until=time.monotonic()+2
        while len(self.session._buf)<8192 and time.monotonic()<until:time.sleep(.005)
        self.assertEqual(len(self.session._buf),8192)
        self.recorder=recorder

    def reply(self,rows,delay=0):
        import json,subprocess
        launch=subprocess.Popen
        def spawn(argv,**kw):
            self.assertEqual(argv,['/usr/bin/pactl','-f','json','list','sources'])
            self.assertIsNotNone(self.recorder.poll())
            self.assertIsNone(self.session._audio_fd)
            self.assertFalse(self.session._buf)
            self.check=launch(['/usr/bin/python3','-Bc',
                f'import time;time.sleep({delay});print({json.dumps(rows)!r})'],**kw)
            return self.check
        return patch.object(subprocess,'Popen',side_effect=spawn)

    def test_material_gap_before_done_blocks_partial_speech(self):
        import time
        time.sleep(.83)  # The recorder process is alive but has stopped delivering samples.
        with self.reply([self.row]),patch.object(voice,'transcribe_pcm') as recognize:
            with self.assertRaisesRegex(voice.VoiceError,'interrupted'):
                self.session.finish_capture()
        recognize.assert_not_called()
        self.assertIsNone(self.session._audio_fd)
        self.assertFalse(self.session._buf)
        self.assertFalse(self.session._transcribing)

    def test_timer_closing_during_gap_cannot_recover_a_fragment(self):
        import time
        time.sleep(.83)
        self.session._capture_deadline(self.recorder)
        self.assertIn('capture_complete',self.states)
        with self.reply([self.row]),patch.object(voice,'transcribe_pcm') as recognize:
            with self.assertRaisesRegex(voice.VoiceError,'interrupted'):
                self.session.finish_capture()
        recognize.assert_not_called()

    def test_delay_after_auto_stop_keeps_the_complete_recording(self):
        import time
        self.session._capture_deadline(self.recorder)
        time.sleep(.83)
        with self.reply([self.row]),patch.object(voice,'transcribe_pcm') as recognize:
            self.session.finish_capture()
        self.assertEqual(recognize.call_args.args[0],b'x'*8192)

    def test_receiving_more_samples_does_not_erase_a_gap(self):
        import subprocess,time
        self.session.close()
        self.session=voice.VoiceSession(self.states.append)
        self.addCleanup(self.session.close)
        self.recorder=subprocess.Popen(['/usr/bin/python3','-Bc',
            'import os,time;os.write(1,b"a"*8192);time.sleep(.99);os.write(1,b"b"*8192);time.sleep(10)'],
            stdout=subprocess.PIPE)
        with patch.object(voice,'resolve_microphone',return_value=self.row), \
             patch.object(subprocess,'Popen',return_value=self.recorder):
            self.session.start_capture()
        until=time.monotonic()+3
        while len(self.session._buf)<16384 and time.monotonic()<until:time.sleep(.015)
        self.assertEqual(len(self.session._buf),16384)
        with self.reply([self.row]),patch.object(voice,'transcribe_pcm') as recognize:
            with self.assertRaisesRegex(voice.VoiceError,'interrupted'):
                self.session.finish_capture()
        recognize.assert_not_called()

    def test_slow_validation_recovers_the_original_sentence_without_reopening(self):
        with self.reply([source(BUILTIN),self.row],3.2) as query, \
             patch.object(voice,'transcribe_pcm',return_value=voice.Transcript('still here',.9)) as recognize:
            result=self.session.finish_capture()
        self.assertEqual(result.text,'still here')
        self.assertTrue(result.needs_review)
        self.assertEqual(self.states,['listening','checking_input','transcribing','idle'])
        self.assertEqual(query.call_count,1)
        self.assertEqual(recognize.call_count,1)
        self.assertEqual(recognize.call_args.args[0],b'x'*8192)

    def test_cancel_during_delayed_validation_reaps_query_without_recognition(self):
        import threading,time
        errors=[]
        def finish():
            try:self.session.finish_capture()
            except voice.VoiceError as exc:errors.append(str(exc))
        with self.reply([self.row],8),patch.object(voice,'transcribe_pcm') as recognize:
            worker=threading.Thread(target=finish)
            worker.start()
            try:
                limit=time.monotonic()+2
                while not hasattr(self,'check') and time.monotonic()<limit:time.sleep(.01)
                self.assertTrue(hasattr(self,'check'))
                self.session.cancel()
                worker.join(1)
                self.assertFalse(worker.is_alive())
                self.assertTrue(any('cancel' in x for x in errors))
                self.assertIsNotNone(self.check.poll())
                recognize.assert_not_called()
                self.assertFalse(self.session._transcribing)
            finally:
                worker.join(4)

    def test_expired_device_check_discards_sentence(self):
        with self.reply([self.row],8),patch.object(voice,'transcribe_pcm') as recognize, \
             patch.object(voice,'_POSTSTOP_SECONDS',.15,create=True):
            with self.assertRaisesRegex(voice.VoiceError,'audio service'):
                self.session.finish_capture()
        self.assertIn('checking_input',self.states)
        self.assertIsNotNone(self.check.poll())
        recognize.assert_not_called()
        self.assertFalse(self.session._transcribing)

    def test_replacement_or_mute_does_not_get_a_second_chance(self):
        with patch.object(voice,'transcribe_pcm') as recognize:
            with self.reply([dict(self.row,index=73)]) as query:
                with self.assertRaises(voice.VoiceError):self.session.finish_capture()
                self.assertEqual(query.call_count,1)
            for change in (dict(active_port='other'),dict(mute=True),
                           dict(volume={'mono':{'value':0}}),dict(name=BUILTIN),
                           dict(monitor_of_sink=0)):
                with self.subTest(change=change),self.reply([dict(self.row,**change)]) as query:
                    with self.assertRaises(voice.VoiceError):
                        voice._check_source(self.row,cancel_event=self.session._cancel_event)
                    self.assertEqual(query.call_count,1)
            recognize.assert_not_called()
