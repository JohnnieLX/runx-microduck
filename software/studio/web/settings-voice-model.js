import { html, useEffect, useState } from './vendor/preact-htm.module.js';

// 鸭子按 R3 的语音回复模型。写的是 Studio 状态目录里的覆盖文件，
// duck-echo 每轮对话前检查指纹并热切换，不需要重启服务、也不需要 root。
export function VoiceModelSettings({ api }) {
  const [data, setData] = useState(null);
  const [model, setModel] = useState(''), [baseUrl, setBaseUrl] = useState('');
  const [key, setKey] = useState(''), [voice, setVoice] = useState('');
  const [ttsUrl, setTtsUrl] = useState(''), [ttsKey, setTtsKey] = useState('');
  const [asrUrl, setAsrUrl] = useState(''), [asrKey, setAsrKey] = useState('');
  const [voices, setVoices] = useState([]);
  const [busy, setBusy] = useState(false), [error, setError] = useState(''), [notice, setNotice] = useState('');

  const apply = (voiceData) => {
    setData(voiceData);
    setModel(voiceData.studio.model || '');
    setBaseUrl(voiceData.studio.base_url || '');
    setVoice(voiceData.studio.tts_voice || '');
    setTtsUrl(voiceData.studio.tts_base_url || '');
    setAsrUrl(voiceData.studio.asr_base_url || '');
  };

  useEffect(() => {
    let live = true;
    (async () => {
      try {
        const response = await api('/api/ai', { op: 'voice_get' }, 8000);
        if (!live) return;
        if (response.ok) apply(response.voice);
        else setError(response.error || '语音模型设置读取失败');
        try {
          const list = await api('/api/ai', { op: 'voice_voices' }, 12000);
          if (live && list.ok) setVoices(list.voicelist?.voices || []);
        } catch { /* 取不到就回落到手填 */ }
      } catch {
        if (live) setError('语音模型设置连接失败');
      }
    })();
    return () => { live = false; };
  }, []);

  const send = async (body, done) => {
    setBusy(true); setError(''); setNotice('');
    try {
      const response = await api('/api/ai', body, 10000);
      if (!response.ok) { setError(response.error || '语音模型操作失败'); return; }
      if (response.voice) apply(response.voice);
      done();
    } catch {
      setError('网页连接中断，请重试');
    } finally {
      setBusy(false);
    }
  };

  const save = () => send(
    { op: 'voice_save', settings: { model, base_url: baseUrl, api_key: key, tts_voice: voice,
                                    tts_base_url: ttsUrl, tts_api_key: ttsKey,
                                    asr_base_url: asrUrl, asr_api_key: asrKey } },
    () => { setKey(''); setTtsKey(''); setAsrKey(''); setNotice('已保存，下一轮语音对话生效（不用重启）'); });

  const clear = () => send({ op: 'voice_clear' }, () => {
    setModel(''); setBaseUrl(''); setVoice(''); setKey('');
    setTtsUrl(''); setAsrUrl(''); setTtsKey(''); setAsrKey('');
    setNotice('已清除自定义模型，回落到系统配置');
  });

  const system = data?.system || {};
  const effective = data?.effective || {};

  return html`<section class="ai-voice-model" style="border-top:1px solid var(--line,#ddd);margin-top:18px;padding-top:12px">
    <strong>鸭子语音回复模型</strong>
    <p>按 R3 说话时用哪个模型回答。留空则沿用系统配置${system.model ? `（${system.model}）` : ''}；
       保存后下一轮对话自动生效，不需要重启语音服务。</p>
    <div class="ai-fields">
      <label class="ai-wide">模型 ID
        <input aria-label="语音回复模型 ID" maxlength="120" value=${model} spellcheck="false"
               placeholder=${system.model || '例如 qwen3-vl:4b-instruct'}
               onInput=${e => setModel(e.currentTarget.value)} /></label>
      <label>接口地址（可选）
        <input aria-label="语音回复接口地址" maxlength="300" value=${baseUrl} spellcheck="false"
               placeholder=${system.base_url || '留空沿用系统配置'}
               onInput=${e => setBaseUrl(e.currentTarget.value)} /></label>
      <label>TTS 音色（可选）
        ${voices.length ? html`<select aria-label="语音回复音色" value=${voice}
                 onChange=${e => setVoice(e.currentTarget.value)}>
          <option value="">留空沿用系统配置</option>
          ${voice && !voices.some(v => v.id === voice) ? html`<option value=${voice}>${voice}（不在列表）</option>` : null}
          ${voices.map(v => html`<option key=${v.id} value=${v.id}>${v.id}${v.desc ? ' · ' + v.desc : ''}</option>`)}
        </select>` : html`<input aria-label="语音回复音色" maxlength="80" value=${voice} spellcheck="false"
               placeholder="留空沿用系统配置"
               onInput=${e => setVoice(e.currentTarget.value)} />`}</label>
      <label class="ai-wide">API Key（可选）
        <input aria-label="语音回复 API Key" type="password" maxlength="300" value=${key}
               autocomplete="off" spellcheck="false"
               placeholder=${data?.studio?.has_key ? '已保存，留空则不修改' : (system.has_key ? '留空沿用系统配置的 Key' : '这个接口需要 Key 时填写')}
               onInput=${e => setKey(e.currentTarget.value)} /></label>
    </div>
    <details style="margin:6px 0 4px">
      <summary style="cursor:pointer;font-size:13px">高级：自定义语音接口（可选）</summary>
      <p style="font-size:12px">三项默认都用系统配置的语音服务。接自建服务时分别填：识别（ASR）、合成（TTS）。
         地址可以直接写完整接口（如 <code>https://x/v1/chat/completions</code>），不用自己拼路径；
         局域网 <code>http://192.168.x.x</code> 也允许，公网必须 https。</p>
      <div class="ai-fields">
        <label>ASR 地址
          <input aria-label="ASR 接口地址" maxlength="300" value=${asrUrl} spellcheck="false"
                 placeholder=${system.asr_base_url || '留空沿用系统配置'}
                 onInput=${e => setAsrUrl(e.currentTarget.value)} /></label>
        <label>ASR Key
          <input aria-label="ASR API Key" type="password" maxlength="300" value=${asrKey}
                 autocomplete="off" placeholder=${data?.studio?.asr_has_key ? '已保存，留空则不修改' : '留空沿用系统配置'}
                 onInput=${e => setAsrKey(e.currentTarget.value)} /></label>
        <label>TTS 地址
          <input aria-label="TTS 接口地址" maxlength="300" value=${ttsUrl} spellcheck="false"
                 placeholder=${system.tts_base_url || '留空沿用系统配置'}
                 onInput=${e => setTtsUrl(e.currentTarget.value)} /></label>
        <label>TTS Key
          <input aria-label="TTS API Key" type="password" maxlength="300" value=${ttsKey}
                 autocomplete="off" placeholder=${data?.studio?.tts_has_key ? '已保存，留空则不修改' : '留空沿用系统配置'}
                 onInput=${e => setTtsKey(e.currentTarget.value)} /></label>
      </div>
    </details>
    <div class="ai-actions">
      <button class="btn primary" type="button" data-voice="save" disabled=${busy || !model.trim()} onClick=${save}>保存</button>
      <button class="btn" type="button" data-voice="clear" disabled=${busy || !data?.studio?.model} onClick=${clear}>清除自定义</button>
    </div>
    ${effective.model ? html`<p class="ai-result" role="status">当前生效：${effective.model}
      （${effective.source === 'studio' ? 'Studio 自定义' : '系统配置'}）</p>` : null}
    ${busy ? html`<p role="status">正在处理…</p>` : null}
    ${notice ? html`<p class="ai-result" role="status">${notice}</p>` : null}
    ${error ? html`<p role="alert">${error}</p>` : null}
  </section>`;
}
