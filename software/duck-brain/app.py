#!/usr/bin/env python3
"""duck-tts: TTS HTTP service for Microduck (macOS, 127.0.0.1 only).

Two engines, selected by DUCK_TTS_ENGINE:
  piper      (default) zh_CN-huayan-medium, 22.05kHz, RTF~0.02
  cosyvoice2 CosyVoice2-0.5B, 24kHz, RTF~1.7-2.2 (kept for quality comparison)
"""
import logging
import os
import re
import sys
import threading
import time
import wave
from io import BytesIO
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse, Response, StreamingResponse
import uvicorn

# All paths are templates: defaults resolve relative to this file, and every one
# can be overridden without editing code. No machine-specific absolute path is
# required to start the service.
ROOT = Path(os.environ.get("DUCK_TTS_HOME", Path(__file__).resolve().parent))
BRAIN = Path(os.environ.get("DUCK_BRAIN_HOME", ROOT.parent))
SRC = Path(os.environ.get("DUCK_COSYVOICE_SRC", BRAIN / "repo" / "cosyvoice-src"))
ASSET = Path(os.environ.get("DUCK_COSYVOICE_ASSET", SRC / "asset"))

ENGINE = os.environ.get("DUCK_TTS_ENGINE", "piper").strip().lower()
PIPER_MODEL = Path(os.environ.get("DUCK_PIPER_MODEL", BRAIN / "models" / "piper" / "zh_CN-huayan-medium.onnx"))
MODEL_DIR = Path(os.environ.get("DUCK_TTS_MODEL", BRAIN / "models" / "CosyVoice2-0.5B"))
DEVICE = os.environ.get("DUCK_TTS_DEVICE", "cpu")
HOST = os.environ.get("DUCK_TTS_HOST", "127.0.0.1")
PORT = int(os.environ.get("DUCK_TTS_PORT", "1181"))
MAX_CHARS = 200
MAX_TOTAL = 2000

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
LOG = logging.getLogger("duck-tts")

PIPER_VOICES = {
    "duck-default": {"length_scale": 1.0, "desc": "预置女声 huayan-medium，通用播报"},
}

COSY_VOICES = {
    "duck-default": {
        "mode": "zero_shot",
        "prompt_text": "希望你以后能够做的比我还好呦。",
        "prompt_wav": "zero_shot_prompt.wav",
        "desc": "预置女声，通用播报",
    },
    "duck-deep": {
        "mode": "instruct2",
        "instruct": "用低沉沙哑的嗓音说这句话<|endofprompt|>",
        "prompt_wav": "zero_shot_prompt.wav",
        "desc": "预置女声，低沉沙哑",
    },
}

VOICES = PIPER_VOICES if ENGINE == "piper" else COSY_VOICES

_lock = threading.Lock()
_model = None
_state = {"ready": False, "loading": True, "error": None, "device": DEVICE,
          "loaded_at": None, "load_seconds": None, "sample_rate": None}


def _split_text(text, limit=MAX_CHARS):
    parts = re.findall(r"[^。！？!?；;\n]+[。！？!?；;\n]?", text)
    chunks, cur = [], ""
    for part in parts:
        piece = part.strip()
        if not piece:
            continue
        if len(piece) > limit:
            raise ValueError("单句超过 %d 字且无标点可切" % limit)
        if len(cur) + len(piece) > limit:
            chunks.append(cur)
            cur = piece
        else:
            cur += piece
    if cur.strip():
        chunks.append(cur)
    return chunks


def _load_model():
    global _model
    t0 = time.time()
    try:
        if ENGINE == "piper":
            from piper import PiperVoice
            LOG.info("loading Piper from %s", PIPER_MODEL)
            model = PiperVoice.load(str(PIPER_MODEL), config_path=str(PIPER_MODEL) + ".json")
            rate = model.config.sample_rate
        else:
            sys.path.insert(0, str(SRC))
            sys.path.insert(0, str(SRC / "third_party" / "Matcha-TTS"))
            import compat  # noqa: F401  macOS wav loader compat (torch import, cosyvoice2 only)
            from cosyvoice.cli.cosyvoice import CosyVoice2
            LOG.info("loading CosyVoice2 from %s on %s", MODEL_DIR, DEVICE)
            model = CosyVoice2(str(MODEL_DIR), load_jit=False, load_trt=False, fp16=False)
            for name, voice in COSY_VOICES.items():
                if voice["mode"] == "zero_shot":
                    model.add_zero_shot_spk(voice["prompt_text"],
                                            str(ASSET / voice["prompt_wav"]), name)
            rate = model.sample_rate
        _model = model
        _state.update(ready=True, loading=False, loaded_at=time.time(),
                      load_seconds=round(time.time() - t0, 2), sample_rate=rate)
        LOG.info("%s ready in %.1fs, sample_rate=%d", ENGINE, _state["load_seconds"], rate)
    except Exception as exc:
        _state.update(loading=False, error="%s: %s" % (type(exc).__name__, exc))
        LOG.exception("model load failed")


def _pcm16(tensor):
    return (tensor.detach().float().clamp(-1.0, 1.0)[0] * 32767.0).to("cpu").numpy().astype("<i2").tobytes()


def _synth(text, voice, speed):
    """Yield int16 PCM chunks for one <=200 char sentence."""
    if ENGINE == "piper":
        from piper import SynthesisConfig
        cfg = SynthesisConfig(length_scale=PIPER_VOICES[voice]["length_scale"] / max(speed, 1e-3))
        for chunk in _model.synthesize(text, syn_config=cfg):
            yield chunk.audio_int16_bytes
        return
    cfg = COSY_VOICES[voice]
    tts = _model
    if cfg["mode"] == "zero_shot":
        gen = tts.inference_zero_shot(text, "", str(ASSET / cfg["prompt_wav"]),
                                      zero_shot_spk_id=voice, stream=True, speed=speed)
    else:
        gen = tts.inference_instruct2(text, cfg["instruct"], str(ASSET / cfg["prompt_wav"]),
                                      zero_shot_spk_id="", stream=True, speed=speed)
    for out in gen:
        yield _pcm16(out["tts_speech"])


def _stream(text, voice, speed):
    rate = _state["sample_rate"]
    min_bytes = int(rate * 0.2) * 2
    t0 = time.time()
    first = None
    buf = bytearray()
    audio_bytes = 0
    for sentence in _split_text(text):
        for pcm in _synth(sentence, voice, speed):
            buf.extend(pcm)
            audio_bytes += len(pcm)
            if len(buf) >= min_bytes:
                if first is None:
                    first = time.time() - t0
                    LOG.info("ttfb=%.3fs chars=%d voice=%s", first, len(text), voice)
                yield bytes(buf)
                buf.clear()
    if buf:
        yield bytes(buf)
    dur = audio_bytes / 2 / rate
    LOG.info("done total=%.3fs audio=%.2fs rtf=%.3f chars=%d voice=%s",
             time.time() - t0, dur, (time.time() - t0) / max(dur, 1e-6), len(text), voice)


app = FastAPI(title="duck-tts")


@app.on_event("startup")
def _startup():
    threading.Thread(target=_load_model, name="model-load", daemon=True).start()


@app.get("/healthz")
def healthz():
    body = {"ok": bool(_state["ready"]), "engine": ENGINE,
            "model": "piper-zh_CN-huayan-medium" if ENGINE == "piper" else "cosyvoice2-0.5b",
            "resident": bool(_state["ready"]), "device": DEVICE,
            "sample_rate": _state["sample_rate"],
            "voices": list(VOICES) if _state["ready"] else [],
            "load_seconds": _state["load_seconds"]}
    if _state["error"]:
        body["degraded"] = "error"
        body["error"] = _state["error"]
    elif _state["loading"]:
        body["retry_after_ms"] = 3000
    # A load failure or an in-progress load must not look healthy to supervisors.
    return JSONResponse(body, status_code=200 if _state["ready"] else 503)


@app.get("/voices")
def voices():
    if not _state["ready"]:
        raise HTTPException(503, detail={"error": "model_not_ready", "retry_after_ms": 3000})
    return {"sample_rate": _state["sample_rate"],
            "voices": [{"id": k, "desc": v["desc"]} for k, v in VOICES.items()]}


@app.post("/tts")
def tts(payload: dict, whole: int = 0):
    if not _state["ready"]:
        raise HTTPException(503, detail={"error": "model_not_ready", "retry_after_ms": 3000})
    text = (payload.get("text") or "").strip()
    if not text:
        raise HTTPException(400, detail={"error": "empty_text"})
    if len(text) > MAX_TOTAL:
        raise HTTPException(413, detail={"error": "text_too_long", "limit": MAX_TOTAL})
    voice = payload.get("voice") or "duck-default"
    if voice not in VOICES:
        raise HTTPException(400, detail={"error": "unknown_voice", "voices": list(VOICES)})
    try:
        speed = float(payload.get("speed", 1.0))
    except (TypeError, ValueError):
        raise HTTPException(400, detail={"error": "bad_speed"})
    if not 0.5 <= speed <= 2.0:
        raise HTTPException(400, detail={"error": "bad_speed", "range": [0.5, 2.0]})
    fmt = payload.get("format", "pcm_s16le")
    if fmt not in ("pcm_s16le", "wav"):
        raise HTTPException(400, detail={"error": "bad_format"})
    rate = _state["sample_rate"]
    try:
        chunks = _split_text(text)
    except ValueError as exc:
        raise HTTPException(413, detail={"error": "sentence_too_long", "message": str(exc)})
    if whole or fmt == "wav":
        with _lock:
            data = b"".join(b"".join(_synth(s, voice, speed)) for s in chunks)
        buf = BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate); w.writeframes(data)
        return Response(buf.getvalue(), media_type="audio/wav",
                        headers={"X-Sample-Rate": str(rate)})

    def locked():
        with _lock:
            yield from _stream(text, voice, speed)
    return StreamingResponse(locked(), media_type="audio/L16",
                             headers={"X-Sample-Rate": str(rate), "X-Channels": "1"})


if __name__ == "__main__":
    uvicorn.run(app, host=HOST, port=PORT, log_level="info", workers=1)
