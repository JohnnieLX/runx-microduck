# duck-brain / duck-tts

`duck-brain` is the macOS-side speech synthesis service used by Studio. The
process name and launchd label are `duck-tts`; this directory keeps the code and
its deployment notes together.

The service exposes a small local HTTP API on `127.0.0.1` and supports two
engines:

| Engine | Model | Typical use |
| --- | --- | --- |
| `piper` (default) | `zh_CN-huayan-medium` | low-latency announcements |
| `cosyvoice2` | `CosyVoice2-0.5B` | higher-quality voice experiments |

## Directory layout

No absolute path is compiled into the code. The defaults below are relative to
this directory and can all be overridden by environment variables:

```text
duck-brain/
├── app.py                         # HTTP service
├── compat.py                      # CosyVoice2/macOS wav-loader compatibility
├── com.duck.tts.plist.template    # launchd template (placeholders only)
├── install-macos.sh               # renders the template for this checkout
├── models/                        # not tracked; see "Models"
│   ├── piper/zh_CN-huayan-medium.onnx
│   ├── piper/zh_CN-huayan-medium.onnx.json
│   └── CosyVoice2-0.5B/
├── repo/cosyvoice-src/            # not tracked; CosyVoice checkout
├── logs/                          # not tracked; launchd logs
└── .venv/                         # not tracked; local interpreter
```

## Dependencies

Python 3.10+ is required. Create a virtual environment next to `app.py`:

```sh
python3 -m venv .venv
.venv/bin/pip install -U pip
```

Piper engine:

```sh
.venv/bin/pip install -r requirements-piper.txt
```

CosyVoice2 engine:

```sh
.venv/bin/pip install -r requirements-cosyvoice.txt
```

CosyVoice2 also needs its own source tree and the Matcha-TTS submodule. Follow
the upstream instructions for `FunAudioLLM/CosyVoice` and place the checkout at
`repo/cosyvoice-src` (or point `DUCK_COSYVOICE_SRC` at it). The `compat.py`
module must import after that tree is on `sys.path`; it replaces the wav loader
removed from recent `torchaudio` releases with a `soundfile` implementation.

Dependency roles:

| Package | Needed by | Why |
| --- | --- | --- |
| `fastapi`, `uvicorn` | both | HTTP app and server |
| `piper-tts` | piper | ONNX voice inference |
| `soundfile`, `numpy` | both | wav I/O and PCM conversion |
| `torch`, `torchaudio` | cosyvoice2 | model runtime |
| CosyVoice source + Matcha-TTS | cosyvoice2 | model classes and tokenizer |

## Models

Model files are **not** committed to this repository.

* Piper voice: download `zh_CN-huayan-medium.onnx` and its `.onnx.json` from
  the `rhasspy/piper-voices` model collection
  (<https://huggingface.co/rhasspy/piper-voices>) and keep them together. Point
  `DUCK_PIPER_MODEL` at the `.onnx` file; the service loads the adjacent
  `.onnx.json` automatically.
* CosyVoice2: download `CosyVoice2-0.5B` from
  <https://huggingface.co/FunAudioLLM/CosyVoice2-0.5B> and point
  `DUCK_TTS_MODEL` at the downloaded directory. The voice prompts
  (`zero_shot_prompt.wav`, etc.) are expected under
  `DUCK_COSYVOICE_ASSET`, which defaults to
  `<cosyvoice-src>/asset`.

## Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `DUCK_TTS_ENGINE` | `piper` | `piper` or `cosyvoice2` |
| `DUCK_TTS_HOME` | directory containing `app.py` | service root |
| `DUCK_BRAIN_HOME` | parent of the service root | model/repo parent |
| `DUCK_COSYVOICE_SRC` | `$DUCK_BRAIN_HOME/repo/cosyvoice-src` | CosyVoice checkout |
| `DUCK_COSYVOICE_ASSET` | `$DUCK_COSYVOICE_SRC/asset` | prompt/asset directory |
| `DUCK_PIPER_MODEL` | `$DUCK_BRAIN_HOME/models/piper/zh_CN-huayan-medium.onnx` | Piper model |
| `DUCK_TTS_MODEL` | `$DUCK_BRAIN_HOME/models/CosyVoice2-0.5B` | CosyVoice2 model directory |
| `DUCK_TTS_DEVICE` | `cpu` | Torch device for CosyVoice2 |
| `DUCK_TTS_HOST` | `127.0.0.1` | bind address |
| `DUCK_TTS_PORT` | `1181` | listen port |

The installer additionally reads `DUCK_PYTHON`, `DUCK_LOG_DIR` and
`DUCK_LAUNCH_AGENT`; see `install-macos.sh`.

## Running

```sh
.venv/bin/python app.py
```

or install it as a user launch agent:

```sh
./install-macos.sh            # render ~/Library/LaunchAgents/com.duck.tts.plist
./install-macos.sh --load     # render and start it
```

The rendered plist contains the absolute paths of this checkout and your
interpreter, which is why the repository stores only the template.

## HTTP API

| Endpoint | Behaviour |
| --- | --- |
| `GET /healthz` | `200` with `ok: true` only after the model is resident; `503` while loading or after a load error. The body keeps the same fields, plus `retry_after_ms` while loading or `error` on failure. |
| `GET /voices` | `503 model_not_ready` until loaded, then the available voice ids. |
| `POST /tts` | JSON body `{text, voice?, speed?, format?}`; returns `audio/L16` PCM or `audio/wav`. |

`/healthz` is deliberately not 200 while the model is absent: a supervisor
that only checks the status code must see the service as unavailable.

## Verification

The health-status test needs only FastAPI and runs without model files:

```sh
.venv/bin/python -m unittest discover -s tests -v
```

Manual check after starting with a real model:

```sh
curl -i http://127.0.0.1:1181/healthz
# 503 while loading, then:
# HTTP/1.1 200 OK ... {"ok":true,...}
```
