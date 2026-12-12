import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class Configuration(unittest.TestCase):
    def test_sources_and_template_have_no_machine_specific_paths(self):
        for name in ("app.py", "compat.py", "com.duck.tts.plist.template",
                     "install-macos.sh", "README.md"):
            text = (ROOT / name).read_text(encoding="utf-8")
            self.assertNotIn("/Users/", text, name)
            self.assertNotIn("johnnie", text.lower(), name)

    def test_template_uses_named_placeholders(self):
        text = (ROOT / "com.duck.tts.plist.template").read_text(encoding="utf-8")
        for placeholder in ("__PYTHON__", "__TTS_ROOT__", "__LOG_DIR__",
                            "__DUCK_TTS_DEVICE__", "__DUCK_TTS_PORT__"):
            self.assertIn(placeholder, text)

    def test_model_and_source_paths_follow_environment(self):
        env = os.environ.copy()
        env.update({
            "DUCK_TTS_ENGINE": "piper",
            "DUCK_BRAIN_HOME": "/tmp/duck-brain-home",
            "DUCK_COSYVOICE_SRC": "/tmp/cosyvoice-src",
            "DUCK_PIPER_MODEL": "/tmp/models/huayan.onnx",
            "DUCK_TTS_MODEL": "/tmp/models/CosyVoice2-0.5B",
        })
        result = subprocess.run(
            [sys.executable, "-c",
             "import app; print(app.BRAIN); print(app.SRC); print(app.ASSET); "
             "print(app.PIPER_MODEL); print(app.MODEL_DIR)"],
            cwd=ROOT, env=env, check=True, capture_output=True, text=True,
        )
        lines = result.stdout.splitlines()
        self.assertEqual(lines[-5], "/tmp/duck-brain-home")
        self.assertEqual(lines[-4], "/tmp/cosyvoice-src")
        self.assertEqual(lines[-3], "/tmp/cosyvoice-src/asset")
        self.assertEqual(lines[-2], "/tmp/models/huayan.onnx")
        self.assertEqual(lines[-1], "/tmp/models/CosyVoice2-0.5B")

    def test_installer_renders_all_placeholders(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "com.duck.tts.plist"
            env = os.environ.copy()
            env.update({
                "DUCK_TTS_HOME": str(ROOT),
                "DUCK_PYTHON": sys.executable,
                "DUCK_LOG_DIR": str(Path(tmp) / "logs"),
                "DUCK_LAUNCH_AGENT": str(dest),
                "DUCK_TTS_DEVICE": "cpu",
                "DUCK_TTS_PORT": "1181",
            })
            subprocess.run(["sh", str(ROOT / "install-macos.sh")], cwd=ROOT,
                           env=env, check=True, capture_output=True, text=True)
            text = dest.read_text(encoding="utf-8")
        self.assertNotIn("__", text)
        self.assertIn(sys.executable, text)
        self.assertIn(str(ROOT / "app.py"), text)

    def test_readme_documents_models_and_dependencies(self):
        text = (ROOT / "README.md").read_text(encoding="utf-8")
        for reference in ("rhasspy/piper-voices", "FunAudioLLM/CosyVoice2",
                          "DUCK_PIPER_MODEL", "DUCK_TTS_MODEL", "soundfile",
                          "requirements-piper.txt", "requirements-cosyvoice.txt"):
            self.assertIn(reference, text)


if __name__ == "__main__":
    unittest.main()
