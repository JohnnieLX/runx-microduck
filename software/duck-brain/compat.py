"""macOS compat: torchaudio 2.15 dropped the soundfile backend, replace load_wav."""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BRAIN = Path(os.environ.get("DUCK_BRAIN_HOME", ROOT.parent))
SRC = Path(os.environ.get("DUCK_COSYVOICE_SRC", BRAIN / "repo" / "cosyvoice-src"))
for p in (str(SRC), str(SRC / "third_party" / "Matcha-TTS")):
    if p not in sys.path:
        sys.path.insert(0, p)

import numpy as np
import soundfile as sf
import torch
import cosyvoice.utils.file_utils as _fu


def load_wav(path, target_sr=16000):
    data, sr = sf.read(str(path), dtype="float32", always_2d=True)
    speech = torch.from_numpy(np.ascontiguousarray(data.T))
    if sr != target_sr:
        import torchaudio.functional as F
        speech = F.resample(speech, sr, target_sr)
    return speech


_fu.load_wav = load_wav
