// 设置页的「扬声器」：喇叭音量（0–100）、静音、试听（后端 volume.py）。调了马上生效，也存在鸭子上，开机后保持。
// 拖动滑块时用本地值，松手才发请求；静音记着静音前的音量，取消静音回到那个音量。
import { html, useState, useEffect, useRef } from './vendor/preact-htm.module.js';

const CSS = `
.spk { padding: 16px 20px; display: flex; flex-direction: column; gap: 12px; }
.spk h2 { margin: 0; font-size: 15px; font-weight: 600; }
.spk .row { display: flex; flex-wrap: wrap; align-items: center; gap: 10px 14px; }
.spk input[type=range] { flex: 1; min-width: 140px; max-width: 320px; height: 22px; accent-color: var(--blue); cursor: grab; }
.spk input[type=range]:disabled { accent-color: #AEAEB2; cursor: default; }
.spk .num { min-width: 3.2em; font-size: 15px; font-variant-numeric: tabular-nums; text-align: right; }
.spk .mute, .spk .btn { font: inherit; font-size: 14px; height: 34px; display: inline-flex; align-items: center; gap: 8px; }
.spk .btn { padding: 0 16px; border: 0; border-radius: 999px; background: #E5E5EA; cursor: pointer; }
.spk .btn:disabled { opacity: .45; cursor: default; }
.spk .note { margin: 0; font-size: 13px; line-height: 1.55; color: var(--text-2); }
.spk .msg { font-size: 13px; line-height: 1.55; }
.spk .msg.bad { color: var(--danger); }
.spk .msg.ok { color: var(--ok); }
`;
if (!document.getElementById('spk-css')) {
  const s = document.createElement('style');
  s.id = 'spk-css';
  s.textContent = CSS;
  document.head.appendChild(s);
}

export const DEFAULT_VOLUME = 100;

export function SpeakerSettings({ api }) {
  const [data, setData] = useState(null);      // 后端给的状态；读不到时是 {error}
  const [drag, setDrag] = useState(null);     // 拖动中的本地值，松手后清掉
  const [msg, setMsg] = useState(null);       // {kind, text}
  const [busy, setBusy] = useState(false);
  const alive = useRef(false), working = useRef(false);

  const load = async () => {
    const r = await api('/api/volume');
    if (!alive.current) return;
    if (r.ok) setData(r.data);
    else setData({ supported: false, why: r.error || '连不上鸭子，扬声器设置读不到' });
  };
  useEffect(() => {
    alive.current = true;
    load();
    return () => { alive.current = false; };
  }, []);

  const send = async (body, okText) => {
    if (working.current) return;
    working.current = true;
    setBusy(true);
    let r = {};
    try { r = await api('/api/volume', body, 15000); }
    catch { r = {}; }
    finally { working.current = false; }
    if (!alive.current) return;
    setBusy(false);
    setDrag(null);
    if (r.ok) { setData(r.data); setMsg({ kind: 'ok', text: okText }); }
    else setMsg({ kind: 'bad', text: r.error || '没改成：连不上鸭子' });
  };

  const shown = drag ?? data?.volume ?? DEFAULT_VOLUME;
  const muted = (data?.volume ?? 0) === 0 && drag === null;
  const disabled = busy || !data?.supported;
  const mutedText = '已静音，马上生效';

  if (!data || data.supported === false) {
    return html`<div class="board spk" aria-label="扬声器"><h2>扬声器</h2>
      <div class="note">${data?.why || '读取中…'}</div></div>`;
  }
  return html`<div class="board spk" aria-label="扬声器">
    <h2>扬声器</h2>
    <div class="row">
      <input type="range" min="0" max="100" step="1" aria-label="喇叭音量" data-speaker-volume
        value=${shown} disabled=${disabled}
        onInput=${(e) => setDrag(Number(e.currentTarget.value))}
        onChange=${(e) => { const v = Number(e.currentTarget.value); send({ volume: v }, v === 0 ? mutedText : `音量 ${v}，马上生效`); }} />
      <span class="num" data-speaker-value>${shown}${muted ? '（静音）' : ''}</span>
      <label class="mute">
        <input type="checkbox" data-speaker-mute checked=${muted} disabled=${disabled}
          onChange=${(e) => {
            if (e.currentTarget.checked) send({ volume: 0 }, mutedText);
            else { const v = data.last || DEFAULT_VOLUME; send({ volume: v }, `音量 ${v}，马上生效`); }
          }} /> 静音
      </label>
      <button class="btn" type="button" data-speaker-preview disabled=${busy} onClick=${() => send({ preview: true }, '叫了一声，听听音量合不合适')}>试听</button>
    </div>
    <p class="note">拖动滑块或勾「静音」，马上生效，鸭子的叫声和语音回复都跟着变。设置存在鸭子上，开机后保持；滑到最右边（100）就是默认的最大音量。
      取消静音会回到静音之前的音量。</p>
    ${data.config_error ? html`<p class="msg bad">${data.config_error}</p>` : null}
    ${msg ? html`<p class=${'msg ' + msg.kind} role="status">${msg.text}</p>` : null}
  </div>`;
}
