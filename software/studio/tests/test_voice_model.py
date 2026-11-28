"""鸭子语音回复模型覆盖配置：校验、落盘权限、回落行为。"""
import json
import pathlib
import tempfile
import unittest
from unittest.mock import patch

from studio import voice_model
from studio.ai_connections import AiError


class VoiceModelTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.directory.name)
        self.defaults = self.root / 'duck-echo.defaults'
        self.defaults.write_text(
            'ECHO_LLM_MODEL=qwen3-vl:4b-instruct\n'
            'ECHO_LLM_BASE_URL=https://ollama.mrunx.com/v1\n'
            'ECHO_LLM_API_KEY=sk-system\n', encoding='utf-8')
        self.patch = patch.object(voice_model, 'DEFAULTS', self.defaults)
        self.patch.start()
        self.service = voice_model.VoiceModel(self.root)

    def tearDown(self):
        self.patch.stop()
        self.directory.cleanup()

    def test_default_view_falls_back_to_system_config(self):
        view = self.service.view()
        self.assertEqual(view['effective']['model'], 'qwen3-vl:4b-instruct')
        self.assertEqual(view['effective']['source'], 'system')
        self.assertTrue(view['system']['has_key'])
        self.assertFalse(view['studio']['has_key'])

    def test_save_writes_private_file_and_takes_effect(self):
        view = self.service.save({'model': 'qwen2.5:7b', 'base_url': 'https://llm.example/v1',
                                  'api_key': 'sk-own', 'tts_voice': 'zh-female'})
        self.assertEqual(view['effective'], {'model': 'qwen2.5:7b',
                                             'base_url': 'https://llm.example/v1',
                                             'tts_base_url': '', 'asr_base_url': '',
                                             'source': 'studio'})
        self.assertTrue(view['studio']['has_key'])
        path = self.root / 'voice-dialogue.json'
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['model'], 'qwen2.5:7b')
        # 明文 key 不回显给页面
        self.assertNotIn('sk-own', json.dumps(view, ensure_ascii=False))

    def test_partial_save_keeps_system_values_for_unset_fields(self):
        view = self.service.save({'model': 'only-model'})
        self.assertEqual(view['effective']['model'], 'only-model')
        self.assertEqual(view['effective']['base_url'], 'https://ollama.mrunx.com/v1')
        self.assertFalse(view['studio']['has_key'])

    def test_clear_restores_system_model(self):
        self.service.save({'model': 'temp'})
        view = self.service.clear()
        self.assertEqual(view['effective']['source'], 'system')
        self.assertFalse((self.root / 'voice-dialogue.json').exists())
        self.assertEqual(self.service.clear()['effective']['source'], 'system')  # 幂等

    def test_custom_tts_and_asr_endpoints(self):
        view = self.service.save({'model': 'model-x',
                                  'tts_base_url': 'http://192.168.3.10:1181/tts',
                                  'tts_api_key': 'sk-tts',
                                  'asr_base_url': 'http://127.0.0.1:1181',
                                  'asr_api_key': 'sk-asr'})
        self.assertEqual(view['effective']['tts_base_url'], 'http://192.168.3.10:1181/tts')
        self.assertEqual(view['effective']['asr_base_url'], 'http://127.0.0.1:1181')
        self.assertTrue(view['studio']['tts_has_key'])
        self.assertTrue(view['studio']['asr_has_key'])
        self.assertNotIn('sk-tts', json.dumps(view, ensure_ascii=False))

    def test_public_plain_http_is_rejected_but_private_is_allowed(self):
        with self.assertRaises(AiError):
            self.service.save({'model': 'model-x', 'base_url': 'http://api.example.com/v1'})
        self.service.save({'model': 'model-x', 'base_url': 'http://10.0.0.9:11434/v1'})

    def test_asr_can_switch_back_to_local(self):
        view = self.service.save({'model': 'model-x', 'asr_base_url': 'local'})
        self.assertEqual(view['effective']['asr_base_url'], 'local')

    def test_voice_list_reads_the_effective_tts_service(self):
        import http.server, threading
        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'
            def do_GET(self):
                body = '{"voices":[{"id":"xiaobei","desc":"活泼"}]}'.encode('utf-8')
                self.send_response(200); self.send_header('Content-Type','application/json')
                self.send_header('Content-Length', str(len(body))); self.end_headers()
                self.wfile.write(body)
            def log_message(self, *a): pass
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            self.service.save({'model': 'model-x',
                               'tts_base_url': 'http://127.0.0.1:%d' % server.server_address[1]})
            result = self.service.voices()
            self.assertEqual(result['voices'], [{'id': 'xiaobei', 'desc': '活泼'}])
        finally:
            server.shutdown(); server.server_close()

    def test_voice_list_falls_back_to_studio_tts_config(self):
        import http.server, threading
        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'
            def do_GET(self):
                body = b'{"voices":[{"id":"default","desc":"d"}]}'
                self.send_response(200); self.send_header('Content-Type','application/json')
                self.send_header('Content-Length', str(len(body))); self.end_headers()
                self.wfile.write(body)
            def log_message(self, *a): pass
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            (self.root / 'tts-settings.json').write_text(json.dumps({
                'enabled': True, 'provider': 'custom', 'speaker': 'default',
                'base_url': 'http://127.0.0.1:%d' % server.server_address[1],
                'api_key': 'sk-x'}), encoding='utf-8')
            self.assertEqual([v['id'] for v in self.service.voices()['voices']], ['default'])
        finally:
            server.shutdown(); server.server_close()

    def test_voice_list_reports_unreachable_without_raising(self):
        self.service.save({'model': 'model-x', 'tts_base_url': 'http://127.0.0.1:1'})
        result = self.service.voices()
        self.assertEqual(result['voices'], [])
        self.assertEqual(result['error'], 'unreachable')

    def test_model_is_required(self):
        with self.assertRaises(AiError) as caught:
            self.service.save({'base_url': 'https://llm.example/v1'})
        self.assertEqual(caught.exception.code, 'validation')
        self.assertFalse((self.root / 'voice-dialogue.json').exists())

    def test_base_url_must_be_http(self):
        for value in ('ftp://x/v1', 'llm.example/v1', 'https://a b/v1'):
            with self.subTest(value=value):
                with self.assertRaises(AiError):
                    self.service.save({'model': 'm', 'base_url': value})

    def test_control_characters_and_unknown_fields_are_rejected(self):
        with self.assertRaises(AiError):
            self.service.save({'model': 'm\n', 'tts_voice': 'x'})
        with self.assertRaises(AiError):
            self.service.save({'model': 'm', 'mystery': 'x'})
        with self.assertRaises(AiError):
            self.service.save({'model': 42})

    def test_broken_file_is_treated_as_unset(self):
        (self.root / 'voice-dialogue.json').write_text('{oops', encoding='utf-8')
        self.assertEqual(self.service.view()['effective']['source'], 'system')

    def test_missing_defaults_file_does_not_raise(self):
        self.defaults.unlink()
        view = self.service.view()
        self.assertEqual(view['system']['model'], '')
        self.assertFalse(view['system']['has_key'])
        self.assertEqual(view['effective']['model'], '')


if __name__ == '__main__':
    unittest.main()
