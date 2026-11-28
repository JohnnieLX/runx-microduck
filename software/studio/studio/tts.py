"""Doubao Seed TTS 2.0 and Agent Plan streaming PCM speech."""
import asyncio
import base64
import http.client
import io
import json
import os
import re
import select
import ssl
import subprocess
import tempfile
import threading
import time
import urllib.parse
import uuid
import wave
from pathlib import Path
from .ai_connections import AiError
from .ai_client import RequestControl

DEFAULT_SPEAKER = 'zh_female_vv_uranus_bigtts'
ENDPOINT = '/api/v3/plan/tts/unidirectional'
PROVIDERS = {
    'volcano_agent_plan': ENDPOINT,
    'volcano': '/api/v3/tts/unidirectional',
}
# 自建服务：说项目自己的 /tts 契约（POST {text,voice,format} → 22050 Hz 单声道 PCM），
# 用来把网页朗读也接到局域网/自建的语音合成上。
CUSTOM = 'custom'
CUSTOM_VOICE = 'default'
MAX_AUDIO = 8 * 1024 * 1024
PREVIEW_TEXT = '你好，我是小鸭子。语音回复已经准备好了。'


def _private_or_loopback(host):
    import ipaddress
    if host in ('localhost', '127.0.0.1', '::1'):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or address.is_private or address.is_link_local


def _custom_url_ok(url):
    """与 duck-echo 同一条规则：公网必须 https，明文 http 只限本机/内网。"""
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        return False
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        return False
    if parsed.scheme == 'http' and not _private_or_loopback(parsed.hostname):
        return False
    return True



CUSTOM_CHUNK = 1800


def _sample_rate(value):
    try:
        rate = int(str(value).strip())
    except (TypeError, ValueError):
        return 22050
    return rate if 8000 <= rate <= 48000 else 22050


def _get_custom(url, api_key, timeout):
    parsed = urllib.parse.urlsplit(url)
    factory = http.client.HTTPSConnection if parsed.scheme == 'https' else http.client.HTTPConnection
    connection = factory(parsed.hostname, parsed.port, timeout=timeout)
    try:
        path = parsed.path or '/'
        if parsed.query:
            path += '?' + parsed.query
        headers = {'Accept': 'application/json'}
        if api_key:
            headers['Authorization'] = 'Bearer ' + api_key
        connection.request('GET', path, headers=headers)
        response = connection.getresponse()
        return response.status, response.headers, response.read(65536)
    finally:
        connection.close()


def _voice_rows(body):
    try:
        data = json.loads(body)
    except ValueError:
        return []
    rows = data.get('voices') if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return []
    out = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        voice = row.get('id')
        if isinstance(voice, str) and voice.strip():
            desc = row.get('desc') if isinstance(row.get('desc'), str) else ''
            out.append({'id': voice.strip()[:80], 'desc': desc[:120]})
    return out[:64]


def _post_custom(url, payload, api_key, timeout):
    """POST 到自建 /tts，返回 (status, headers, body)。body 读取有上限。"""
    parsed = urllib.parse.urlsplit(url)
    factory = http.client.HTTPSConnection if parsed.scheme == 'https' else http.client.HTTPConnection
    connection = factory(parsed.hostname, parsed.port, timeout=timeout)
    try:
        path = parsed.path or '/'
        if parsed.query:
            path += '?' + parsed.query
        headers = {'Content-Type': 'application/json', 'Accept': 'audio/wav, audio/L16, */*'}
        if api_key:
            headers['Authorization'] = 'Bearer ' + api_key
        connection.request('POST', path, body=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
                           headers=headers)
        response = connection.getresponse()
        return response.status, response.headers, response.read(MAX_AUDIO + 1)
    finally:
        connection.close()


def _chunks(text, limit=CUSTOM_CHUNK):
    """自建 /tts 单段最多 2000 字，按句子切开，避免整段长文被拒。"""
    pieces, current = [], ''
    for char in text:
        current += char
        if len(current) >= limit and char in '。！？；\n':
            pieces.append(current); current = ''
    if current.strip():
        pieces.append(current)
    out = []
    for piece in pieces:
        while len(piece) > limit:
            out.append(piece[:limit]); piece = piece[limit:]
        if piece.strip():
            out.append(piece)
    return out or [text]

class TtsService:
    def __init__(self, state_dir):
        self.path = Path(state_dir) / 'tts-settings.json' if state_dir else None
        self.lock = threading.RLock()
        self.cancel = threading.Event()
        self.task = None
        self.on_start = None
        self.playback = threading.Event()
        self.started = threading.Event()
        self.control = RequestControl()
        self.player = None
        self.preview_busy = False
        self.status = {'state': 'idle', 'error': None, 'bytes': 0}

    def _read(self):
        if self.path is None:
            raise AiError('state','语音设置存储目录尚未配置',503)
        try:
            if not self.path.exists():
                return {'enabled': False, 'speaker': DEFAULT_SPEAKER, 'api_key': '',
                        'provider': 'volcano_agent_plan', 'base_url': ''}
            v = json.loads(self.path.read_text(encoding='utf-8'))
            if not isinstance(v,dict):raise ValueError()
            v.setdefault('provider', 'volcano_agent_plan')
            v.setdefault('base_url', '')
            allowed = {'enabled','speaker','api_key','provider','base_url'}
            if (set(v) != allowed or not isinstance(v['provider'], str)
                or (v['provider'] not in PROVIDERS and v['provider'] != CUSTOM) or type(v['enabled']) is not bool
                or not isinstance(v['api_key'], str) or len(v['api_key']) > 4096
                or not isinstance(v['base_url'], str) or len(v['base_url']) > 300
                or not isinstance(v['speaker'], str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,160}',v['speaker'])):
                raise ValueError()
            if v['provider'] == CUSTOM and not _custom_url_ok(v['base_url']):
                raise ValueError()
            return v
        except (OSError, ValueError, TypeError, KeyError):
            raise AiError('tts_config', '语音配置无法读取，请检查 tts-settings.json', 503) from None

    def view(self):
        with self.lock:
            v = self._read()
            return {'enabled':v['enabled'], 'speaker':v['speaker'], 'provider':v['provider'],
                    'base_url':v.get('base_url',''), 'key_configured':bool(v['api_key']),
                    'status':dict(self.status)}

    def save(self, values):
        required = {'enabled','speaker','api_key','clear_key'}
        allowed = required | {'provider','base_url'}
        if not isinstance(values,dict) or not required <= set(values) <= allowed:
            raise AiError('validation','语音设置参数不正确')
        if 'provider' in values and (not isinstance(values['provider'], str)
                                     or (values['provider'] not in PROVIDERS and values['provider'] != CUSTOM)):
            raise AiError('validation','请选择支持的语音服务')
        if 'base_url' in values and (not isinstance(values['base_url'], str) or len(values['base_url']) > 300):
            raise AiError('validation','自定义语音地址过长')
        if (type(values['enabled']) is not bool or type(values['clear_key']) is not bool
            or not isinstance(values['speaker'],str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,160}',values['speaker'])
            or not isinstance(values['api_key'],str) or len(values['api_key']) > 4096
            or any(ord(c)<33 or ord(c)>126 for c in values['api_key'])):
            raise AiError('validation','请检查音色 ID 和 API Key，Key 不能包含空白')
        with self.lock:
            old = self._read()
            v = {k:values[k] for k in ('enabled','speaker','api_key')}
            v['provider'] = values.get('provider', old['provider'])
            v['base_url'] = values.get('base_url', old.get('base_url','')).strip().rstrip('/')
            previous_key = old['api_key'] if v['provider'] == old['provider'] else ''
            v['api_key'] = '' if values['clear_key'] else values['api_key'] or previous_key
            if v['provider'] == CUSTOM:
                if not _custom_url_ok(v['base_url']):
                    raise AiError('validation','自定义语音地址须为 http(s)；公网用 https，明文 http 仅限本机或内网')
            else:
                v['base_url'] = ''
                if v['enabled'] and not v['api_key']:
                    raise AiError('tts_key','请先配置语音 API Key')
            self.path.parent.mkdir(parents=True,exist_ok=True)
            fd,name = tempfile.mkstemp(prefix='.tts-',dir=self.path.parent)
            try:
                with os.fdopen(fd,'w',encoding='utf-8') as f:
                    os.chmod(name,0o600);json.dump(v,f);f.flush();os.fsync(f.fileno())
                os.replace(name,self.path)
            finally:
                if os.path.exists(name):os.unlink(name)
        return self.view()

    async def start(self,text,automatic=False):
        if not isinstance(text,str) or not text.strip() or len(text)>12000:
            raise AiError('validation','朗读文字须为 1–12000 字')
        with self.lock:
            config = self._read()
            if automatic and not config['enabled']:
                return {'started':False,'reason':'disabled'}
            if not config['api_key'] and config['provider'] != CUSTOM:
                raise AiError('tts_key','请先保存所选语音服务的 API Key')
            if self.task and not self.task.done():
                raise AiError('tts_busy','正在播放，请先停止或等本段结束',409)
            self.cancel = threading.Event()
            self.control = RequestControl()
            self.playback = threading.Event()
            self.started = threading.Event()
            self.status = {'state':'connecting','error':None,'bytes':0}
            self.task = asyncio.create_task(asyncio.to_thread(self._stream,config,text,self.cancel))
        if automatic and self.on_start is not None:
            await self.on_start(self)
        return {'started':True}

    def stop_playback(self):
        with self.lock:
            self.cancel.set()
            if self.player and self.player.poll() is None:
                self.player.terminate()
            self.control.cancel()
            self.status['state']='stopping' if self.task and not self.task.done() else 'idle'

    def stop(self):
        self.stop_playback()
        return self.view()

    async def preview(self):
        with self.lock:
            config = self._read()
            if not config['api_key'] and config['provider'] != CUSTOM:
                raise AiError('tts_key', '请先保存所选语音服务的 API Key')
            if self.preview_busy:
                raise AiError('tts_busy', '正在生成浏览器试听，请稍后再试', 409)
            self.preview_busy = True
        return await asyncio.to_thread(self._preview, config)

    def _preview(self, config):
        """Generate a short WAV in memory; never open the device sound card."""
        if config['provider'] == CUSTOM:
            return self._preview_custom(config)
        conn = None
        try:
            conn = http.client.HTTPSConnection('openspeech.bytedance.com', timeout=10,
                                               context=ssl.create_default_context())
            payload = {'req_params': {'text': PREVIEW_TEXT, 'speaker': config['speaker'],
                                     'audio_params': {'format': 'pcm', 'sample_rate': 24000}}}
            conn.request('POST', PROVIDERS[config['provider']], body=json.dumps(payload).encode(), headers={
                'X-Api-Key': config['api_key'], 'X-Api-Resource-Id': 'seed-tts-2.0',
                'X-Api-Request-Id': str(uuid.uuid4()), 'Content-Type': 'application/json'})
            response = conn.getresponse()
            if response.status != 200:
                raise AiError('tts_http', f'语音服务返回 HTTP {response.status}，请检查 Key、套餐和额度')
            pcm = bytearray()
            done = False
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                raw = response.readline(2 * 1024 * 1024 + 1)
                if not raw:
                    break
                if len(raw) > 2 * 1024 * 1024:
                    raise AiError('tts_size', '试听音频过大')
                if not raw.strip():
                    continue
                data = json.loads(raw)
                code = data.get('code', 0)
                if type(code) is not int:
                    raise AiError('tts_protocol', '语音返回格式不正确')
                if code == 20000000:
                    done = True
                    break
                if code != 0:
                    raise AiError('tts_provider', f'语音服务错误码 {code}，请检查音色权限和套餐额度')
                if data.get('data'):
                    pcm.extend(base64.b64decode(data['data'], validate=True))
                if len(pcm) > 1024 * 1024:
                    raise AiError('tts_size', '试听音频过大')
            if not done or not pcm or len(pcm) % 2:
                raise AiError('tts_protocol', '语音流中断或没有有效音频，请重试')
            output = io.BytesIO()
            with wave.open(output, 'wb') as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(24000)
                wav.writeframes(pcm)
            return {'mime': 'audio/wav', 'data': base64.b64encode(output.getvalue()).decode('ascii')}
        except AiError:
            raise
        except Exception:
            raise AiError('tts_preview', '试听生成失败，请检查网络、Key 和音色权限') from None
        finally:
            try:
                if conn:
                    conn.close()
            finally:
                with self.lock:
                    self.preview_busy = False


    def voices(self):
        """自建服务的音色表；火山两家用前端内置目录，这里返回空。"""
        with self.lock:
            config = self._read()
        if config['provider'] != CUSTOM:
            return {'voices': [], 'provider': config['provider']}
        try:
            status, _, body = _get_custom(config['base_url'] + '/voices', config['api_key'], 6)
            if status != 200:
                return {'voices': [], 'provider': CUSTOM, 'error': f'HTTP {status}'}
            return {'voices': _voice_rows(body), 'provider': CUSTOM}
        except Exception:
            return {'voices': [], 'provider': CUSTOM, 'error': 'unreachable'}

    def _preview_custom(self, config):
        try:
            status, headers, body = _post_custom(config['base_url'] + '/tts?whole=1',
                                                 {'text': PREVIEW_TEXT, 'voice': config['speaker']},
                                                 config['api_key'], 15)
            if status != 200:
                raise AiError('tts_http', f'语音服务返回 HTTP {status}，请检查地址与 Key')
            if not body:
                raise AiError('tts_protocol', '语音服务没有返回音频')
            if len(body) > 2 * 1024 * 1024:
                raise AiError('tts_size', '试听音频过大')
            if (headers.get('Content-Type') or '').lower().startswith('audio/wav') or body[:4] == b'RIFF':
                data = body
            else:
                pcm = body if len(body) % 2 == 0 else body[:-1]
                output = io.BytesIO()
                with wave.open(output, 'wb') as wav:
                    wav.setnchannels(1); wav.setsampwidth(2)
                    wav.setframerate(_sample_rate(headers.get('X-Sample-Rate')))
                    wav.writeframes(pcm)
                data = output.getvalue()
            return {'mime': 'audio/wav', 'data': base64.b64encode(data).decode('ascii')}
        except AiError:
            raise
        except Exception:
            raise AiError('tts_preview', '试听生成失败，请检查地址、网络和声卡') from None
        finally:
            with self.lock:
                self.preview_busy = False

    def _stream_custom(self, config, text, cancel):
        player = None
        total = 0
        deadline = time.monotonic() + 120
        try:
            audio = bytearray(); rate = 22050
            for piece in _chunks(text):
                if cancel.is_set():
                    with self.lock:
                        self.status['state'] = 'idle'
                    return
                status, headers, body = _post_custom(config['base_url'] + '/tts',
                                                     {'text': piece, 'voice': config['speaker'],
                                                      'format': 'pcm_s16le'},
                                                     config['api_key'], 20)
                if status != 200:
                    raise AiError('tts_http', f'语音服务返回 HTTP {status}，请检查地址与 Key')
                if not body:
                    raise AiError('tts_protocol', '语音服务没有返回音频')
                audio.extend(body if len(body) % 2 == 0 else body[:-1])
                rate = _sample_rate(headers.get('X-Sample-Rate'))
                if len(audio) > MAX_AUDIO:
                    raise AiError('tts_size', '本段语音过长，请缩短回复')
            total = len(audio)
            if not total:
                raise AiError('tts_protocol', '语音流中断或没有音频，请重试')
            player = subprocess.Popen(['/usr/bin/aplay', '-q', '-D', 'plughw:CARD=aic3104,DEV=0',
                                       '-t', 'raw', '-f', 'S16_LE', '-r', str(rate), '-c', '1'],
                                      stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL)
            os.set_blocking(player.stdin.fileno(), False)
            with self.lock:
                self.player = player; self.status['state'] = 'playing'
            pos = 0
            while pos < total and not cancel.is_set():
                if time.monotonic() > deadline:
                    raise AiError('tts_timeout', '语音播放超时')
                if player.poll() is not None:
                    raise AiError('tts_audio', '鸭子扬声器播放失败，请检查声卡是否被占用')
                if select.select([], [player.stdin], [], .2)[1]:
                    try:
                        pos += os.write(player.stdin.fileno(), audio[pos:pos + 8192])
                        self.started.set(); self.playback.set()
                    except BlockingIOError:
                        pass
                with self.lock:
                    self.status['bytes'] = pos
            if not cancel.is_set():
                player.stdin.close()
                while player.poll() is None and not cancel.wait(.1):
                    if time.monotonic() > deadline:
                        raise AiError('tts_timeout', '语音播放超时')
                if not cancel.is_set() and player.returncode != 0:
                    raise AiError('tts_audio', '扬声器播放失败')
            with self.lock:
                self.status.update(state='idle' if cancel.is_set() else 'done', error=None, bytes=pos)
        except Exception as error:
            message = str(error) if isinstance(error, AiError) else '语音连接或播放失败，请检查地址、网络和声卡'
            with self.lock:
                self.status.update(state='idle' if cancel.is_set() else 'error',
                                   error=None if cancel.is_set() else message, bytes=total)
        finally:
            self.playback.clear()
            if player:
                if player.poll() is None:
                    player.terminate()
                try:
                    player.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    player.kill(); player.wait()
                if player.stdin and not player.stdin.closed:
                    player.stdin.close()
            with self.lock:
                self.player = None

    def _stream(self,config,text,cancel):
        if config['provider'] == CUSTOM:
            return self._stream_custom(config,text,cancel)
        conn = player = None
        total = 0
        deadline = time.monotonic()+120
        try:
            if cancel.is_set():
                with self.lock:self.status['state']='idle'
                return
            conn=http.client.HTTPSConnection('openspeech.bytedance.com',timeout=15,context=ssl.create_default_context())
            conn.connect()
            self.control.bind(conn.sock)
            payload={'req_params':{'text':text,'speaker':config['speaker'],
                                  'audio_params':{'format':'pcm','sample_rate':24000}}}
            conn.request('POST',PROVIDERS[config.get('provider', 'volcano_agent_plan')],body=json.dumps(payload).encode(),headers={
                'X-Api-Key':config['api_key'],'X-Api-Resource-Id':'seed-tts-2.0',
                'X-Api-Request-Id':str(uuid.uuid4()),
                'Content-Type':'application/json','X-Control-Require-Usage-Tokens-Return':'*'})
            response=conn.getresponse()
            if response.status!=200:
                raise AiError('tts_http',f'语音服务返回 HTTP {response.status}，请检查 Key、套餐和额度')
            done=False
            while not cancel.is_set():
                if time.monotonic()>deadline:raise AiError('tts_timeout','语音播放超时')
                raw=response.readline(4*1024*1024+1)
                if not raw:break
                if len(raw)>4*1024*1024:raise AiError('tts_protocol','语音数据帧过大')
                if not raw.strip():continue
                data=json.loads(raw)
                code=data.get('code',0)
                if type(code) is not int:raise AiError('tts_protocol','语音返回格式不正确')
                if code==20000000:done=True;break
                if code!=0:raise AiError('tts_provider',f'语音服务错误码 {code}，请检查音色权限和套餐额度')
                if not data.get('data'):continue
                audio=base64.b64decode(data['data'],validate=True)
                total+=len(audio)
                if total>MAX_AUDIO:raise AiError('tts_size','本段语音过长，请缩短回复')
                if not audio:continue
                if player is None:
                    if cancel.is_set():break
                    player=subprocess.Popen(['/usr/bin/aplay','-q','-D','plughw:CARD=aic3104,DEV=0',
                        '-t','raw','-f','S16_LE','-r','24000','-c','1'],stdin=subprocess.PIPE,
                        stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                    os.set_blocking(player.stdin.fileno(),False)
                    with self.lock:self.player=player;self.status['state']='playing'
                pos=0
                while pos<len(audio) and not cancel.is_set():
                    if time.monotonic()>deadline:raise AiError('tts_timeout','语音播放超时')
                    if player.poll() is not None:raise AiError('tts_audio','鸭子扬声器播放失败，请检查声卡是否被占用')
                    if select.select([], [player.stdin], [], .2)[1]:
                        try:
                            pos+=os.write(player.stdin.fileno(),audio[pos:pos+8192])
                            self.started.set();self.playback.set()
                        except BlockingIOError:pass
                with self.lock:self.status['bytes']=total
            if not cancel.is_set():
                if not done or not total:raise AiError('tts_protocol','语音流中断或没有音频，请重试')
                player.stdin.close()
                while player.poll() is None and not cancel.wait(.1):
                    if time.monotonic()>deadline:raise AiError('tts_timeout','语音播放超时')
                if not cancel.is_set() and player.returncode!=0:raise AiError('tts_audio','扬声器播放失败')
            with self.lock:self.status.update(state='idle' if cancel.is_set() else 'done',error=None,bytes=total)
        except Exception as error:
            # Never return provider bodies or exception strings containing credentials/text.
            message=str(error) if isinstance(error,AiError) else '语音连接或播放失败，请检查网络、Key 和声卡'
            with self.lock:self.status.update(state='idle' if cancel.is_set() else 'error',error=None if cancel.is_set() else message,bytes=total)
        finally:
            self.playback.clear()
            if player:
                if player.poll() is None:player.terminate()
                try:player.wait(timeout=2)
                except subprocess.TimeoutExpired:player.kill();player.wait()
                if player.stdin and not player.stdin.closed:player.stdin.close()
            self.control.unbind()
            if conn:conn.close()
            with self.lock:self.player=None
