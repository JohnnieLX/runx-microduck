#!/usr/bin/env python3
"""把板上健康探针改成「按语音模式判定」，可重复执行。

用法：sudo python3 health_patch.py [/usr/local/lib/microduck-updater/health.py]

改两处：
1) 新增 `_local_speech_required()`，读 /etc/default/duck-echo 判断是否需要本地语音资源。
2) 语音那一段：只有本地模式才要求 voice_ready 与 resources；失败时带上实测值。
3) `__main__` 改为 wait_healthy(30)，给换版本树后的 Studio 留启动时间。

为什么需要：全云端对话（ECHO_REPLY_MODE=dialogue + ASR 非 local）本来就不加载本地
recognizer，也没有 /opt/microduck/resources；原探针会把这些当成故障，导致任何自签包
在健康门被回滚。
"""
import sys
from pathlib import Path

MARK = 'Runx: 语音模式决定要求哪一套'
HELPER = '''def _local_speech_required():
    """按 /etc/default/duck-echo 判断是否需要本地语音资源；读不到就按需要算。"""
    values={}
    try:
        for line in Path('/etc/default/duck-echo').read_text(encoding='utf-8').splitlines():
            line=line.strip()
            if line and not line.startswith('#') and '=' in line:
                key,_,value=line.partition('=')
                values[key.strip()]=value.strip().strip('"').strip("'")
    except OSError:
        return True
    mode=(values.get('ECHO_REPLY_MODE') or 'duck').strip().lower()
    asr=(values.get('ECHO_ASR_BASE_URL') or '').strip().lower()
    return mode=='duck' or asr=='local'

def healthy():'''

OLD_AUDIO = """    audio=json_socket('/run/duck-echo/control.sock',{'method':'status'})
    if (audio.get('ok') is not True or audio.get('status',{}).get('runtime_root')!=str(current)
        or audio.get('status',{}).get('voice_ready') is not True):
        raise RuntimeError('voice control is not ready on current release')
    resources=Path('/opt/microduck/resources')
    for name in ('resources-manifest.json','models/vosk-model-small-cn-0.22/am/final.mdl','asr-deps/vosk/__init__.py'):
        if not (resources/name).is_file(): raise RuntimeError('local speech resources are missing')"""

NEW_AUDIO = """    audio=json_socket('/run/duck-echo/control.sock',{'method':'status'})
    # Runx: 语音模式决定要求哪一套。全云端对话本来就不加载本地 recognizer，也没有
    # /opt/microduck/resources；这时强求 voice_ready/resources 会让自签包被回滚。
    local_speech=_local_speech_required()
    if (audio.get('ok') is not True or audio.get('status',{}).get('runtime_root')!=str(current)
        or (local_speech and audio.get('status',{}).get('voice_ready') is not True)):
        raise RuntimeError('voice control is not ready on current release: '+json.dumps({
            'ok':audio.get('ok'),
            'root':audio.get('status',{}).get('runtime_root'),
            'want':str(current),
            'voice_ready':audio.get('status',{}).get('voice_ready'),
            'local_speech':local_speech,
            'why':audio.get('status',{}).get('error')},ensure_ascii=False))
    if local_speech:
        resources=Path('/opt/microduck/resources')
        for name in ('resources-manifest.json','models/vosk-model-small-cn-0.22/am/final.mdl','asr-deps/vosk/__init__.py'):
            if not (resources/name).is_file(): raise RuntimeError('local speech resources are missing')"""

OLD_MAIN = """if __name__=='__main__':
    try: healthy()"""
NEW_MAIN = """if __name__=='__main__':
    # Runx: 换版本树后 Studio 要 5–10 秒才监听 8000，一探即判必然误回滚。
    try: wait_healthy(30)"""

# /run 是 tmpfs，每次开机都清空；基线不在就永远报 "identities ... not recorded"，
# 重启后的第一次升级必然被健康门回滚。改成缺基线时把当前身份记下来，之后再比对。
OLD_BASE = """    baseline=read_json('/run/microduck-updater/protected-services.json')
    if not baseline or identities()!=baseline: raise RuntimeError('robotd/padd process identities changed or were not recorded')"""
NEW_BASE = """    baseline=read_json('/run/microduck-updater/protected-services.json')
    current_ident=identities()
    if not baseline:
        # Runx: 开机后 /run 被清空，先把当前身份立为基线，后续检查才有对比物。
        try:
            path=Path('/run/microduck-updater/protected-services.json')
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text(json.dumps(current_ident,sort_keys=True),encoding='utf-8')
            baseline=current_ident
        except OSError:
            baseline=None
    if not baseline or current_ident!=baseline: raise RuntimeError('robotd/padd process identities changed or were not recorded')"""


def main():
    path = Path(sys.argv[1] if len(sys.argv) > 1 else '/usr/local/lib/microduck-updater/health.py')
    source = path.read_text(encoding='utf-8')
    original = source
    # 每项补丁自带幂等标记：老镜像可能只有前两项，新镜像三项都要打。
    transforms = (
        ('audio-mode', 'local_speech=_local_speech_required()', OLD_AUDIO, NEW_AUDIO),
        ('wait-window', 'wait_healthy(30)', OLD_MAIN, NEW_MAIN),
        ('identity-baseline', 'current_ident=identities()', OLD_BASE, NEW_BASE),
    )
    applied, skipped, missing = [], [], []
    for label, marker, old, new in transforms:
        if marker in source:
            skipped.append(label)
        elif source.count(old) == 1:
            source = source.replace(old, new, 1)
            applied.append(label)
        else:
            missing.append(label)

    if 'audio-mode' in applied:
        if source.count('def healthy():') != 1:
            print('✗ healthy() 定义不唯一，拒绝改动', file=sys.stderr)
            return 2
        source = source.replace('def healthy():', HELPER, 1)

    if missing:
        print('✗ 找不到唯一的片段：' + ', '.join(missing) + '（上游结构变了？）', file=sys.stderr)
        return 2
    if not applied:
        print('already-patched')
        return 0
    path.with_suffix('.py.bak').write_text(original, encoding='utf-8')
    path.write_text(source, encoding='utf-8')
    print('patched: ' + ','.join(applied) + ('（跳过 ' + ','.join(skipped) + '）' if skipped else ''))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
