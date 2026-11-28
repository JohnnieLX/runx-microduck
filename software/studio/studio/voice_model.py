"""鸭子语音回复模型的覆盖配置：Studio 写，duck-echo 读。

鸭子按 R3 的语音回复（duck-echo 的 dialogue 模式）原来只能读
/etc/default/duck-echo 里的 ECHO_LLM_*，而那个文件是 root 的，网页改不了。
这里把选择落到 Studio 自己的状态目录：两边都以 radxa 跑，不需要 root，
也不用给 microduck-helper 加新动词。

优先级由 duck-echo 决定：本文件 > /etc/default/duck-echo > 内置默认值。
"""
import ipaddress
import json
import os
import urllib.parse
import urllib.request
from pathlib import Path
import tempfile

from .ai_connections import AiError

CONFIG = Path('/var/lib/microduck-studio/voice-dialogue.json')
DEFAULTS = Path('/etc/default/duck-echo')
FIELDS = ('model', 'base_url', 'api_key', 'tts_voice',
          'tts_base_url', 'tts_api_key', 'asr_base_url', 'asr_api_key')
URL_FIELDS = ('base_url', 'tts_base_url', 'asr_base_url')
LIMITS = {'model': 120, 'base_url': 300, 'api_key': 300, 'tts_voice': 80,
          'tts_base_url': 300, 'tts_api_key': 300, 'asr_base_url': 300, 'asr_api_key': 300}


def _private_or_loopback(url):
    """与 duck-echo 同一条规则：明文 HTTP 只放行本机与内网。"""
    host = url.split('://', 1)[1].split('/', 1)[0].split(':', 1)[0].strip('[]')
    if host in ('localhost', '127.0.0.1', '::1'):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or address.is_private or address.is_link_local


def _clean(value, name):
    if not isinstance(value, str):
        raise AiError('validation', f'{name} 须为字符串')
    value = value.strip()
    if len(value) > LIMITS[name]:
        raise AiError('validation', f'{name} 太长（上限 {LIMITS[name]} 字符）')
    if any(ord(char) < 0x20 or ord(char) == 0x7f for char in value):
        raise AiError('validation', f'{name} 含控制字符')
    return value


def _settings(body):
    if not isinstance(body, dict):
        raise AiError('validation', '语音模型配置须为 JSON 对象')
    unknown = set(body) - set(FIELDS)
    if unknown:
        raise AiError('validation', '不认识的字段：' + ', '.join(sorted(unknown)))
    clean = {}
    for name in FIELDS:
        value = _clean(body.get(name, ''), name)
        if not value:
            continue
        if name in URL_FIELDS:
            # asr_base_url 允许写 local，切回板载 Vosk
            if name == 'asr_base_url' and value.lower() == 'local':
                clean[name] = 'local'
                continue
            if not value.lower().startswith(('http://', 'https://')):
                raise AiError('validation', f'{name} 须以 http:// 或 https:// 开头')
            if any(char.isspace() for char in value):
                raise AiError('validation', f'{name} 不能含空白')
            if value.lower().startswith('http://') and not _private_or_loopback(value):
                raise AiError('validation', f'{name} 用 http:// 时只能是本机或内网地址')
        if name == 'model' and len(value) < 2:
            raise AiError('validation', 'model 太短')
        clean[name] = value
    return clean


def _env_values():
    """读 root 的默认配置文件；读不到就当作没有——不因为权限问题让页面报错。"""
    values = {}
    try:
        for line in DEFAULTS.read_text(encoding='utf-8').splitlines():
            line = line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            key, _, value = line.partition('=')
            values[key.strip()] = value.strip().strip('"').strip("'")
    except OSError:
        return {}
    return values


def _env():
    values = _env_values()
    return {'model': values.get('ECHO_LLM_MODEL') or '',
            'base_url': values.get('ECHO_LLM_BASE_URL') or '',
            'tts_base_url': values.get('ECHO_TTS_BASE_URL') or '',
            'asr_base_url': values.get('ECHO_ASR_BASE_URL') or '',
            'has_key': bool(values.get('ECHO_LLM_API_KEY'))}


class VoiceModel:
    def __init__(self, state_dir=None):
        self.path = Path(state_dir) / 'voice-dialogue.json' if state_dir else CONFIG

    def read(self):
        try:
            raw = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}
        if not isinstance(raw, dict):
            return {}
        return {name: raw[name] for name in FIELDS if isinstance(raw.get(name), str) and raw[name].strip()}

    def view(self):
        current, env = self.read(), _env()
        studio = {name: current.get(name, '')
                  for name in ('model', 'base_url', 'tts_voice', 'tts_base_url', 'asr_base_url')}
        studio['has_key'] = bool(current.get('api_key'))
        studio['tts_has_key'] = bool(current.get('tts_api_key'))
        studio['asr_has_key'] = bool(current.get('asr_api_key'))
        # 生效值：Studio 填了的就用 Studio 的，否则落回系统配置
        effective = {'model': studio['model'] or env.get('model', ''),
                     'base_url': studio['base_url'] or env.get('base_url', ''),
                     'tts_base_url': studio['tts_base_url'] or env.get('tts_base_url', ''),
                     'asr_base_url': studio['asr_base_url'] or env.get('asr_base_url', ''),
                     'source': 'studio' if studio['model'] else 'system'}
        return {'studio': studio, 'system': env, 'effective': effective}

    def voices(self):
        """鸭子实际用的 /tts 服务支持哪些音色；取不到就返回空表，页面回落到手填。"""
        current = self.read()
        base = (current.get('tts_base_url') or '').strip().rstrip('/')
        key = current.get('tts_api_key') or ''
        # /etc/default/duck-echo 是 root 600，Studio（radxa）读不到，所以只用
        # Studio 自己的朗读配置兜底：两条链路现在指向同一个 /tts 服务。
        try:
            studio = json.loads((self.path.parent / 'tts-settings.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            studio = {}
        if isinstance(studio, dict) and studio.get('provider') == 'custom':
            base = base or (studio.get('base_url') or '').strip().rstrip('/')
            key = key or (studio.get('api_key') or '')
        if not base:
            return {'voices': [], 'base_url': '', 'error': 'unset'}
        if not base.lower().startswith(('http://', 'https://')):
            return {'voices': [], 'base_url': base, 'error': 'invalid'}
        if base.lower().startswith('http://') and not _private_or_loopback(base):
            return {'voices': [], 'base_url': base, 'error': 'insecure'}
        request = urllib.request.Request(base + '/voices', headers={'Accept': 'application/json'})
        if key:
            request.add_header('Authorization', 'Bearer ' + key)
        try:
            with urllib.request.urlopen(request, timeout=6) as response:
                raw = response.read(65536)
        except Exception:
            return {'voices': [], 'base_url': base, 'error': 'unreachable'}
        try:
            rows = json.loads(raw).get('voices')
        except (ValueError, AttributeError):
            rows = None
        voices = []
        for row in rows or []:
            if isinstance(row, dict) and isinstance(row.get('id'), str) and row['id'].strip():
                desc = row.get('desc') if isinstance(row.get('desc'), str) else ''
                voices.append({'id': row['id'].strip()[:80], 'desc': desc[:120]})
        return {'voices': voices[:64], 'base_url': base}

    def save(self, settings):
        clean = _settings(settings)
        if not clean.get('model'):
            raise AiError('validation', '必须填模型 ID')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle, temporary = tempfile.mkstemp(dir=str(self.path.parent), prefix='.voice-', suffix='.tmp')
        try:
            with os.fdopen(handle, 'w', encoding='utf-8') as stream:
                json.dump(clean, stream, ensure_ascii=False, sort_keys=True)
                stream.write('\n')
            os.chmod(temporary, 0o600)
            os.replace(temporary, self.path)
        except Exception:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise
        return self.view()

    def clear(self):
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass
        return self.view()
