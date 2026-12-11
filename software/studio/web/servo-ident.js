// 一键校准 ID：一次驱动一颗，人对着 3D 鸭子点部位，确认后记下「部位 ← 编号」。
//
// 交互原则（跟标定对话框一致）：一次只让人做一个决定——先「驱动它」，再「点鸭子」，最后「确认」。
// 后端 servo_ident.py 负责驱动、量位移、挡重复标注和编号冲突；这里只管流程和提示。
import { html, useState, useEffect, useCallback } from './vendor/preact-htm.module.js';

const JOINT_CN = {
  left_hip_yaw: '左髋偏航', left_hip_roll: '左髋横滚', left_hip_pitch: '左髋俯仰',
  left_knee: '左膝', left_ankle: '左踝',
  neck_pitch: '颈部俯仰', head_pitch: '头部俯仰', head_yaw: '头部偏航',
  head_roll: '头部横滚', mouth: '嘴巴',
  right_hip_yaw: '右髋偏航', right_hip_roll: '右髋横滚', right_hip_pitch: '右髋俯仰',
  right_knee: '右膝', right_ankle: '右踝',
};

export function IdentPanel({ sv, open, op, onArm }) {
  const ident = sv && sv.ident;
  const [picked, setPicked] = useState(null);
  const [sid, setSid] = useState('');
  const [replace, setReplace] = useState(false);
  const [busy, setBusy] = useState(false);
  const [batch, setBatch] = useState(null);

  const armed = !!(ident && ident.active && ident.phase === 'moved');

  // 轮到"点部位"时，把 3D 舞台的点选接过来；其余时候还给正常的选中逻辑
  useEffect(() => {
    if (!armed) { onArm(null); setPicked(null); return undefined; }
    onArm((name) => {
      setPicked(name);
      setSid(String((ident.last && ident.last.id) ?? ''));
      setReplace(false);
    });
    return () => onArm(null);
  }, [armed, ident && ident.current_id]);

  const run = useCallback(async (args) => {
    setBusy(true);
    const r = await op(args, 25000);
    setBusy(false);
    if (!r.ok && r.reason) setPicked(null);
    return r;
  }, [op]);

  if (!ident) {
    return html`<section class="board sv-card">
      <div class="sv-form"><span class="sv-label">一键校准 ID</span>
        <div class="sv-ctrl"><span class="sv-small">先「开始调舵机」接管总线</span></div></div>
    </section>`;
  }

  const done = ident.done || 0;
  const pct = Math.round(100 * done / 15);
  const mapped = Object.entries(ident.map || {});
  const preassignedCount = mapped.filter(([, v]) => v.id >= 101 && v.id <= 199).length;

  const runBatch = async () => {
    if (!preassignedCount) return;
    if (!window.confirm(`把 ${preassignedCount} 颗已标注的舵机从预分配号写成标准关节号？\n\n` +
      `会写舵机 EEPROM；一次一颗，失败即停。`)) return;
    setBusy(true); setBatch(null);
    const r = await op({ op: 'ident_write_ids' }, 120000);
    setBusy(false);
    setBatch(r.ok ? r.data : { error: r.reason || r.error || '没成功' });
  };

  return html`<section class="board sv-card sv-ident">
    <div class="sv-form">
      <span class="sv-label">一键校准 ID</span>

      ${!ident.active ? html`
        <div class="sv-ctrl">
          <button class="btn-dark" disabled=${!open || busy}
            onClick=${() => run({ op: 'ident_start' })}>进入校准流程</button>
          <span class="sv-small">已标注 ${done}/15${done ? '，继续会把没标过的接着驱动' : ''}</span>
        </div>
        <span></span>
        <p class="sv-small">一次只驱动一颗（±150 步来回），你看着鸭子点它所在的部位。
          确认时会把舵机 ID 直接改成该部位的标准号（写 EEPROM），同时记进 <code>servo-id-map.json</code>。</p>
      ` : html`
        <div class="sv-ctrl">
          <b class="num">第 ${ident.index}/${ident.total} 步</b>
          <span class="sv-id">${ident.current_id ?? '—'}</span>
          <span class="sv-small">${ident.phase === 'moved' ? '已经动过，等人点部位' : '还没驱动'}</span>
          <span class="sv-spacer"></span>
          <button class="btn-light" disabled=${busy}
            onClick=${() => run({ op: 'ident_stop' })}>结束</button>
        </div>

        ${ident.last && ident.last.id === ident.current_id ? html`
          <span></span>
          <div class="sv-ctrl"><span class="sv-small">
            上一次：#${ident.last.id} 从 ${ident.last.before} 动到 ${ident.last.after}（${ident.last.delta} 步）
          </span></div>` : null}

        ${ident.phase === 'ready' ? html`
          <span></span>
          <div class="sv-ctrl">
            <button class="btn-dark" disabled=${busy}
              onClick=${() => run({ op: 'ident_nudge' })}>
              ${busy ? '驱动中…' : `驱动它（#${ident.current_id}）`}</button>
            <button class="btn-light" disabled=${busy}
              onClick=${() => run({ op: 'ident_skip' })}>跳过这颗</button>
            <span class="sv-small">看它在哪动，再点下面的按钮</span>
          </div>` : null}

        ${armed ? html`
          <span></span>
          <div class="sv-ctrl">
            <span class="sv-small" style="color:#7a4b00">
              👉 刚才动的是哪一处？在左边鸭子上点一下（或从下面选）
            </span>
          </div>
          <span></span>
          <div class="sv-ctrl sv-chips">
            ${(ident.pending || []).map((j) => html`
              <button class=${'sv-chip' + (picked === j ? ' on' : '')}
                onClick=${() => { setPicked(j); setSid(String(ident.current_id)); setReplace(false); }}>
                ${JOINT_CN[j] || j}</button>`)}
          </div>` : null}

        ${armed && picked ? html`
          <span></span>
          <div class="sv-ctrl">
            <span>把 <b>${JOINT_CN[picked] || picked}</b> 标成
              <b class="num">#${(ident.joints || []).find((j) => j.name === picked)?.std ?? '?'}</b>
              ，并写入舵机 ID</span>
            <label class="sv-inline"><input type="checkbox" checked=${replace}
              onChange=${(e) => setReplace(e.target.checked)} /> 覆盖已有标注</label>
          </div>
          <span></span>
          <div class="sv-ctrl">
            <button class="btn-dark" disabled=${busy || sid === ''}
              onClick=${async () => {
                await run({ op: 'ident_confirm', joint: picked, id: +sid, replace });
                setPicked(null); setReplace(false);
              }}>确认并改号</button>
            <button class="btn-light" onClick=${() => setPicked(null)}>不是这一处</button>
          </div>` : null}

        <span></span>
        <div class="sv-ctrl"><span class="sv-small">进度 ${done}/15（${pct}%）</span></div>
      `}

      ${mapped.length ? html`
        <span></span>
        <div class="sv-ctrl sv-chips">
          ${mapped.map(([j, v]) => html`<span class="sv-chip">
            ${JOINT_CN[j] || j} ← <b class="num">${v.id}</b></span>`)}
        </div>
        <span></span>
        <div class="sv-ctrl">
          ${preassignedCount ? html`
            <button class="btn-dark" disabled=${busy || !open || preassignedCount === 0}
              onClick=${runBatch}>把已标注的 ${preassignedCount} 颗写成标准 ID</button>` : null}
          <button class="btn-light" disabled=${busy || !open}
            onClick=${() => run({ op: 'ident_undo' })}>撤销上一次标注</button>
        </div>
        ${batch ? html`<span></span><div class="sv-ctrl"><span class="sv-small">
          ${batch.error
            ? `批量写 ID 失败：${batch.error}`
            : `批量写 ID：成功 ${batch.done.length} 颗` +
              (batch.failed.length ? `；停在「${batch.failed[0].cn}」（#${batch.failed[0].id} → #${batch.failed[0].std}）：${batch.failed[0].reason}` : '')}
        </span></div>` : null}` : null}
    </div>
  </section>`;
}
