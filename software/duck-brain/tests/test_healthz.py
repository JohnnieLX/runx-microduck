import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient

import app as tts


class Healthz(unittest.TestCase):
    def setUp(self):
        self._saved = dict(tts._state)
        self.client = TestClient(tts.app)

    def tearDown(self):
        tts._state.clear()
        tts._state.update(self._saved)

    def ready(self):
        tts._state.update(ready=True, loading=False, error=None,
                          sample_rate=22050, load_seconds=1.25)

    def test_ready_is_200(self):
        self.ready()
        response = self.client.get("/healthz")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["ok"])
        self.assertTrue(body["resident"])
        self.assertEqual(body["sample_rate"], 22050)
        self.assertEqual(body["voices"], ["duck-default"])

    def test_loading_is_503_with_retry_hint(self):
        tts._state.update(ready=False, loading=True, error=None)
        response = self.client.get("/healthz")
        self.assertEqual(response.status_code, 503)
        body = response.json()
        self.assertFalse(body["ok"])
        self.assertEqual(body["retry_after_ms"], 3000)

    def test_load_error_is_503_and_reports_error(self):
        tts._state.update(ready=False, loading=False, error="OSError: missing model")
        response = self.client.get("/healthz")
        self.assertEqual(response.status_code, 503)
        body = response.json()
        self.assertFalse(body["ok"])
        self.assertEqual(body["degraded"], "error")
        self.assertIn("missing model", body["error"])

    def test_voices_still_refuses_before_ready(self):
        tts._state.update(ready=False, loading=True, error=None)
        self.assertEqual(self.client.get("/voices").status_code, 503)


if __name__ == "__main__":
    unittest.main()
