"""Private one-request JSON control socket; no PCM, text or robot RPC surface."""
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import threading

MAX_REQUEST = 8192
DEFAULT_SOCKET = '/run/duck-echo/control.sock'
# 喇叭音量走 AIC3104 的 PCM 混音器；radxa 在 audio 组，普通用户即可改。
CARD = 'aic3104'
MIXER = 'PCM'
AMIXER = '/usr/bin/amixer'


def read_volume():
    """当前播放音量百分比；读不到返回 None。"""
    try:
        out = subprocess.run([AMIXER, '-c', CARD, 'sget', MIXER], capture_output=True,
                             text=True, timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    found = re.search(r'\[(\d+)%\]', out)
    return int(found.group(1)) if found else None


def apply_volume(percent):
    """设置播放音量（0–100），返回是否成功。alsa-restore 会随系统保存。"""
    percent = max(0, min(100, int(percent)))
    try:
        done = subprocess.run([AMIXER, '-c', CARD, 'sset', MIXER, '%d%%' % percent],
                              capture_output=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0
RUNTIME_ROOT = str(Path(__file__).resolve().parent.parent)


def decode_request(raw):
    if len(raw) > MAX_REQUEST or not raw.endswith(b'\n') or raw.count(b'\n') != 1:
        raise ValueError('expected one JSON line of at most 8192 bytes')
    try:
        return json.loads(raw.decode('utf-8'))
    except (UnicodeError, ValueError, RecursionError) as error:
        raise ValueError('invalid JSON request') from error


class AudioControl:
    def __init__(self, audio, feel):
        self.audio, self.feel = audio, feel
        self.lock = threading.RLock()
        self.volume = read_volume()

    def status(self):
        voice = getattr(self.audio,'voice',None)
        voice_ready = bool(voice is not None and voice.ready.is_set() and voice.recognizer is not None)
        interaction = getattr(self.audio, 'music', None)
        error = getattr(interaction, 'error', None)
        if self.audio.failed:
            error = 'microphone capture unavailable; enable listening to retry'
        last = None
        if voice is not None and hasattr(voice, 'last_view'):
            try:
                last = voice.last_view()
                # 太久以前的指令不再往外说：手机页看到的是「刚刚听到了什么」，不是历史
                if isinstance(last, dict) and last.get('age', 0) > 30:
                    last = None
            except Exception:
                last = None
        return {'listening': bool(self.audio.active), 'music': bool(self.audio.music_mode),
                'volume': self.volume,
                'runtime_root':RUNTIME_ROOT,'voice_ready':voice_ready,
                'rhythm': self.feel.snapshot(), 'error': str(error)[:240] if error else None,
                'last': last}

    def request(self, request):
        with self.lock:
            if not isinstance(request, dict):
                return {'ok': False, 'error': 'request must be an object'}
            method = request.get('method')
            if method == 'status' and set(request) == {'method'}:
                return {'ok': True, 'status': self.status()}
            if (method != 'set' or not {'listening', 'music', 'volume'} & set(request)
                    or not set(request) <= {'method', 'listening', 'music', 'volume'}):
                return {'ok': False, 'error': 'allowed methods are status and set with listening/music/volume'}
            for key, value in request.items():
                if key == 'method':
                    continue
                if key == 'volume':
                    if type(value) is not int or not 0 <= value <= 100:
                        return {'ok': False, 'error': 'volume must be an integer 0..100'}
                elif type(value) is not bool:
                    return {'ok': False, 'error': 'allowed methods are status and set with listening/music/volume'}
            if 'volume' in request:
                if apply_volume(request['volume']):
                    self.volume = request['volume']
                else:
                    return {'ok': False, 'error': 'cannot set speaker volume'}
                if set(request) == {'method', 'volume'}:
                    return {'ok': True, 'status': self.status()}
            if request.get('listening') is False and request.get('music') is True:
                return {'ok': False, 'error': 'music requires listening'}
            if request.get('listening') is False:
                self.audio.stop(play=False, announce=True)
            else:
                if (request.get('listening') is True or request.get('music') is True) and not self.audio.active:
                    self.audio.start()
                if 'music' in request:
                    self.audio.set_music(request['music'])
            return {'ok': True, 'status': self.status()}


class AudioControlServer:
    def __init__(self, control, path=DEFAULT_SOCKET):
        self.control, self.path = control, Path(path)
        self.stopped = threading.Event()
        self.socket = None
        self.thread = None

    def start(self):
        # systemd creates the private runtime directory; never create arbitrary
        # parents or unlink a regular file at a mistaken configured path.
        if self.path.exists():
            if not stat.S_ISSOCK(self.path.lstat().st_mode):
                raise RuntimeError('control socket path is not a socket')
            self.path.unlink()
        server = socket.socket(socket.AF_UNIX)
        try:
            server.bind(str(self.path))
            os.chmod(self.path, 0o600)
            server.listen(4)
            server.settimeout(.2)
        except BaseException:
            server.close()
            raise
        self.socket = server
        self.thread = threading.Thread(target=self._run, name='audio-control', daemon=True)
        self.thread.start()

    def _run(self):
        while not self.stopped.is_set():
            try:
                client, _ = self.socket.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            with client:
                client.settimeout(.5)
                try:
                    raw = bytearray()
                    while b'\n' not in raw and len(raw) <= MAX_REQUEST:
                        block = client.recv(min(1024, MAX_REQUEST+1-len(raw)))
                        if not block:
                            break
                        raw.extend(block)
                    response = self.control.request(decode_request(bytes(raw)))
                except (OSError, ValueError) as error:
                    response = {'ok': False, 'error': str(error)[:240]}
                try:
                    client.sendall((json.dumps(response, ensure_ascii=False, allow_nan=False)+'\n').encode())
                except OSError:
                    pass

    def close(self):
        self.stopped.set()
        if self.socket is not None:
            self.socket.close()
        if self.thread is not None:
            self.thread.join(timeout=1)
            self.path.unlink(missing_ok=True)
