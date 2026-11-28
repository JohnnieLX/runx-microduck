import threading
import types
import unittest

import speech_control as speech


class FakeRecognizer:
    def __init__(self, text='坐下', confidence=1.0, entered=None, release=None):
        self.text, self.confidence = text, confidence
        self.entered, self.release = entered, release

    def recognize(self, pcm, rate=48000):
        if self.entered:
            self.entered.set()
        if self.release:
            self.release.wait(2)
        return {'text': self.text, 'confidence': self.confidence}


class FakeExecutor:
    def __init__(self):
        self.commands = []

    def execute(self, command, allowed):
        if allowed():
            self.commands.append(command)
            return {'accepted': True}
        return {'accepted': False}


class SpeechTests(unittest.TestCase):
    def test_update_marker_invalidates_inflight_and_queued_recognition(self):
        entered,release=threading.Event(),threading.Event();blocked=[False]
        control=self.make(FakeRecognizer(entered=entered,release=release),guard=lambda:not blocked[0])
        control.submit(b'inflight');self.assertTrue(entered.wait(1));control.submit(b'queued')
        blocked[0]=True;release.set();self.assertTrue(control.idle.wait(1))
        self.assertEqual(self.executor.commands,[]);self.assertEqual(self.echoed,[])
        self.assertEqual(len(control.queue),0)

    def make(self, recognizer=None, **kwargs):
        kwargs.setdefault('guard', lambda: True)
        self.echoed = []
        self.executor = FakeExecutor()
        self.control = speech.VoiceControl(
            lambda: recognizer or FakeRecognizer(), self.executor, self.echoed.append, **kwargs)
        self.addCleanup(self.control.close)
        self.assertTrue(self.control.ready.wait(1))
        return self.control

    def test_recognized_command_executes_instead_of_echo(self):
        control = self.make()
        control.submit(b'pcm')
        self.assertTrue(control.idle.wait(1))
        self.assertEqual(self.executor.commands, ['sit'])
        self.assertEqual(self.echoed, [])

    def test_merged_utterance_runs_every_command_in_order(self):
        # 端点检测把连说的几句并成一段时的实际形态（2026-11-01 上机实录）
        control = self.make(FakeRecognizer('鸭 鸭 点头 鸭 鸭 摇头 鸭 鸭 歪头', 0.80))
        control.submit(b'pcm')
        self.assertTrue(control.idle.wait(1))
        self.assertEqual(self.executor.commands, ['nod', 'shake', 'tilt'])
        self.assertEqual(control.last_view()['command'], 'tilt')

    def test_stops_at_first_refused_command_in_a_merged_utterance(self):
        class Refusing(FakeExecutor):
            def execute(self, command, allowed):
                self.commands.append(command)
                return {'accepted': command == 'nod',
                        'reason': 'robot is sitting; stand up first'}

        self.echoed = []
        self.executor = Refusing()
        control = speech.VoiceControl(lambda: FakeRecognizer('鸭 鸭 点头 鸭 鸭 摇头', 0.9),
                                      self.executor, self.echoed.append)
        self.addCleanup(control.close)
        self.assertTrue(control.ready.wait(1))
        control.submit(b'pcm')
        self.assertTrue(control.idle.wait(1))
        # 第一条做不成，后面的就不做了——省得在半截状态下继续动作
        self.assertEqual(self.executor.commands, ['nod', 'shake'])
        view = control.last_view()
        self.assertFalse(view['accepted'])
        # 失败原因要带给手机页 / 桌面（robotd 的公开理由，不含识别原话）
        self.assertEqual(view['reason'], 'robot is sitting; stand up first')

    def test_explicit_stop_takes_priority_over_other_commands_in_a_merged_utterance(self):
        control = self.make(FakeRecognizer('走一步 鸭鸭 停下 鸭鸭 点头', 0.9))
        control.submit(b'pcm')
        self.assertTrue(control.idle.wait(1))
        self.assertEqual(self.executor.commands, ['stop'])
        self.assertEqual(control.last_view()['command'], 'stop')

    def test_ready_exposes_existing_recognizer_for_shared_model_without_new_factory(self):
        recognizer = FakeRecognizer()
        control = self.make(recognizer)
        self.assertIs(getattr(control, 'recognizer', None), recognizer)

    def test_disabled_ordinary_asr_keeps_echo_without_using_shared_recognizer(self):
        recognizer = FakeRecognizer()
        recognizer.recognize = lambda data: self.fail('voice-mode off ran posture ASR')
        import inspect
        self.assertIn('recognize_speech', inspect.signature(speech.VoiceControl).parameters)
        control = self.make(recognizer, recognize_speech=False)
        control.submit(b'pcm')
        self.assertTrue(control.idle.wait(1))
        self.assertEqual(self.echoed, [b'pcm'])

    def test_ordinary_low_confidence_and_negative_speech_keep_echo(self):
        for text, score in [('你好', 1), ('坐下', .4), ('不要坐下', 1), ('复读坐下', 1)]:
            control = self.make(FakeRecognizer(text, score))
            control.submit(b'pcm')
            self.assertTrue(control.idle.wait(1))
            self.assertEqual(self.executor.commands, [])
            self.assertEqual(self.echoed, [b'pcm'])
            control.close()

    def test_new_press_cancels_result_still_being_recognized(self):
        entered, release = threading.Event(), threading.Event()
        control = self.make(FakeRecognizer(entered=entered, release=release))
        control.submit(b'pcm')
        self.assertTrue(entered.wait(1))
        control.cancel()
        release.set()
        self.assertTrue(control.idle.wait(1))
        self.assertEqual(self.executor.commands, [])
        self.assertEqual(self.echoed, [])

    def test_expired_recognition_never_executes(self):
        entered, release = threading.Event(), threading.Event()
        now = [0.0]
        control = self.make(FakeRecognizer(entered=entered, release=release), clock=lambda: now[0])
        control.submit(b'pcm')
        self.assertTrue(entered.wait(1))
        now[0] = 7
        release.set()
        self.assertTrue(control.idle.wait(1))
        self.assertEqual(self.executor.commands, [])

    def test_model_failure_preserves_echo(self):
        def failure():
            raise RuntimeError('missing model')
        self.echoed = []
        self.executor = FakeExecutor()
        with self.assertLogs('duck-echo', level='ERROR'):
            control = speech.VoiceControl(failure, self.executor, self.echoed.append, guard=lambda: True)
            self.addCleanup(control.close)
            self.assertTrue(control.ready.wait(1))
        control.submit(b'pcm')
        self.assertTrue(control.idle.wait(1))
        self.assertEqual(self.echoed, [b'pcm'])

    def test_shadow_mode_recognizes_but_does_not_move(self):
        control = self.make(execute_commands=False)
        control.submit(b'pcm')
        self.assertTrue(control.idle.wait(1))
        self.assertEqual(self.executor.commands, [])
        self.assertEqual(self.echoed, [b'pcm'])


class FakeDialogue:
    def __init__(self):
        self.handled = []
        self.reset_count = 0

    def handle(self, pcm, allowed):
        self.handled.append((pcm, allowed()))
        return {'ok': True, 'reply_chars': 4}

    def reset(self):
        self.reset_count += 1


class RemoteDialogueRoutingTests(unittest.TestCase):
    def test_remote_dialogue_receives_original_pcm_without_loading_vosk(self):
        dialogue = FakeDialogue()
        def forbidden_factory():
            raise AssertionError('Vosk must not load in off + dialogue mode')
        voice = speech.VoiceControl(
            forbidden_factory, FakeExecutor(), lambda pcm: None, execute_commands=False,
            recognize_speech=False, dialogue=dialogue, guard=lambda: True)
        self.addCleanup(voice.close)
        self.assertTrue(voice.ready.wait(1))
        self.assertIsNone(voice.recognizer)
        voice.submit(b'pcm')
        self.assertTrue(voice.idle.wait(1))
        self.assertEqual(dialogue.handled, [(b'pcm', True)])
        self.assertEqual(voice.last_result['dialogue']['ok'], True)

    def test_remote_dialogue_precedes_local_exact_command(self):
        dialogue, executor = FakeDialogue(), FakeExecutor()
        def forbidden_factory():
            raise AssertionError('dialogue mode must not run the on-board grammar')
        voice = speech.VoiceControl(
            forbidden_factory, executor, lambda pcm: None, execute_commands=True,
            dialogue=dialogue, guard=lambda: True)
        self.addCleanup(voice.close)
        voice.submit(b'command')
        self.assertTrue(voice.idle.wait(1))
        self.assertEqual(executor.commands, [])
        self.assertEqual(dialogue.handled, [(b'command', True)])

    def test_non_command_uses_dialogue_instead_of_echo(self):
        dialogue, echoed = FakeDialogue(), []
        voice = speech.VoiceControl(
            FakeRecognizer, FakeExecutor(), echoed.append, execute_commands=False, dialogue=dialogue, guard=lambda: True)
        self.addCleanup(voice.close)
        voice.submit(b'chat')
        self.assertTrue(voice.idle.wait(1))
        self.assertEqual(dialogue.handled, [(b'chat', True)])
        self.assertEqual(echoed, [])

    def test_cancel_resets_remote_transaction_and_history(self):
        dialogue = FakeDialogue()
        voice = speech.VoiceControl(
            FakeRecognizer, FakeExecutor(), lambda pcm: None, dialogue=dialogue, guard=lambda: True)
        self.addCleanup(voice.close)
        voice.cancel()
        self.assertEqual(dialogue.reset_count, 1)


class LocalAsrTests(unittest.TestCase):
    def test_model_is_loaded_once_and_transcript_is_returned(self):
        loads = []
        recognizer = FakeRecognizer('你好鸭')

        def factory():
            loads.append(recognizer)
            return recognizer

        asr = speech.LocalAsr('/models/vosk', recognizer_factory=factory)
        self.assertEqual(asr.transcribe(b'\0' * 4), '你好鸭')
        self.assertEqual(asr.transcribe(b'\0' * 4), '你好鸭')
        self.assertEqual(loads, [recognizer])

    def test_missing_text_becomes_an_empty_transcript(self):
        asr = speech.LocalAsr('m', recognizer_factory=lambda: FakeRecognizer(''))
        self.assertEqual(asr.transcribe(b'\0' * 4), '')


if __name__ == '__main__':
    unittest.main()


class DialogueRefreshTests(unittest.TestCase):
    """Studio 改模型后，下一轮对话前热切换 LLM/TTS，不重启 daemon。"""

    def make(self, refresh):
        voice = speech.VoiceControl.__new__(speech.VoiceControl)
        voice.dialogue = FakeDialogue()
        voice.dialogue.llm, voice.dialogue.tts = 'old-llm', 'old-tts'
        voice.dialogue_refresh = refresh
        return voice

    def test_swaps_llm_and_tts_when_refresh_returns_adapters(self):
        adapters = types.SimpleNamespace(llm='new-llm', tts='new-tts')
        voice = self.make(lambda: adapters)
        voice._maybe_reload_dialogue()
        self.assertEqual(voice.dialogue.llm, 'new-llm')
        self.assertEqual(voice.dialogue.tts, 'new-tts')

    def test_keeps_old_model_when_refresh_fails(self):
        def boom():
            raise RuntimeError('broken override file')
        voice = self.make(boom)
        voice._maybe_reload_dialogue()
        self.assertEqual(voice.dialogue.llm, 'old-llm')

    def test_noop_without_refresh_hook(self):
        voice = self.make(None)
        voice._maybe_reload_dialogue()
        self.assertEqual(voice.dialogue.llm, 'old-llm')
