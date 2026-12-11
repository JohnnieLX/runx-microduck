# -*- coding: utf-8 -*-
# ---------------------------------------------------------------------------
# studio-feature-kit · servo-ident 功能包内的适配副本（不是权威源码）
#   来源：通用工具/studio/studio/servo_ident.py
#   源 sha256：d8517a7d27d3f95c96fb04ae40781e9179f9b550800a951732c04045144e171d
#   适配：上游 studio 2026.11.30 的 ServoSession 没有 all_ids（那是我们 fork 加的），
#         _found_ids() 改用 getattr(self.s, "all_ids", IDS) 兜底。其余逻辑未改。
#   改动本文件后，同步更新 feature.json 的 version 与本头注释。
# ---------------------------------------------------------------------------
"""舵机 ID 一键校准：一次只驱动一颗，人对着鸭子点部位，确认后记下「部位 ↔ 编号」。

为什么不是全自动：舵机的码盘不知道自己装在鸭子的哪条腿上，
"这是哪个关节"只能由人给（在 3D 鸭子上点一下）。系统能做的是：
- 保证同一时刻只有一颗在动（其余全部卸力）；
- 把"动没动、动了多少"量出来，避免人看走眼；
- 把「部位 ↔ 编号」落盘，顺带挡住重复标注和编号冲突。

结果写 `state_dir/servo-id-map.json`，和标定文件、方向表同一个目录。
"""
import json
import os
import time

from .servo import IDS, Refused

# 顺序必须跟 servo.IDS 一致（也是 duck3d.js 里 JOINT_NAMES 的顺序）
JOINT_NAMES = [
    "left_hip_yaw", "left_hip_roll", "left_hip_pitch", "left_knee", "left_ankle",
    "neck_pitch", "head_pitch", "head_yaw", "head_roll", "mouth",
    "right_hip_yaw", "right_hip_roll", "right_hip_pitch", "right_knee", "right_ankle",
]
JOINT_CN = {
    "left_hip_yaw": "左髋偏航", "left_hip_roll": "左髋横滚", "left_hip_pitch": "左髋俯仰",
    "left_knee": "左膝", "left_ankle": "左踝",
    "neck_pitch": "颈部俯仰", "head_pitch": "头部俯仰", "head_yaw": "头部偏航",
    "head_roll": "头部横滚", "mouth": "嘴巴",
    "right_hip_yaw": "右髋偏航", "right_hip_roll": "右髋横滚", "right_hip_pitch": "右髋俯仰",
    "right_knee": "右膝", "right_ankle": "右踝",
}
assert len(JOINT_NAMES) == len(IDS)

NUDGE_STEPS = 150          # ±150 步 ≈ 13°，看得清又不至于撞到东西
MOVE_THRESHOLD = 8         # 小于这个步数算「没动」（码盘抖动约 ±1–3 步）
NUDGE_WAIT_S = 1.0

MAP_FILE = "servo-id-map.json"


class IdentWizard:
    def __init__(self, session, state_dir):
        self.s = session
        self.path = os.path.join(state_dir, MAP_FILE)
        self.active = False
        self.phase = "idle"        # idle / ready / moved / done
        self.candidates = []
        self.i = 0
        self.last = None           # 上一次驱动的证据
        self.error = None
        self.open_map()

    # ---------------------------------------------------------------- 磁盘
    def open_map(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                d = json.load(f)
        except (OSError, ValueError):
            d = {}
        items = d.get("items") if isinstance(d, dict) else None
        self.map = {}
        if isinstance(items, dict):
            for k, v in items.items():
                if k in JOINT_NAMES and isinstance(v, dict) and isinstance(v.get("id"), int):
                    self.map[k] = {"id": v["id"], "at": v.get("at"), "delta": v.get("delta")}
        return self.map

    def save_map(self):
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        data = {"v": 1, "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "items": self.map}
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)          # 原子写：标到一半断电不会留下半截映射

    # ---------------------------------------------------------------- 状态
    @property
    def current_id(self):
        if 0 <= self.i < len(self.candidates):
            return self.candidates[self.i]
        return None

    def _advance(self):
        self.i += 1
        self.last = None
        self.phase = "ready" if self.current_id is not None else "done"

    def _found_ids(self):
        """总线上现在有应答的 ID：15 个标准号 + 预分配号。"""
        rows = self.s.rows
        # 上游没有 all_ids（我们 fork 有：15 个标准号 + 101–199 预分配号）；没有就退回标准号
        all_ids = getattr(self.s, "all_ids", IDS)
        return [i for i in all_ids if (rows.get(i) or {}).get("at")]

    # ---------------------------------------------------------------- 流程
    def start(self, ids=None):
        if self.s.ops is None:
            raise Refused("舵机总线没打开：先点「开始调舵机」")
        found = self._found_ids()
        if not found:
            raise Refused("总线上没有应答的舵机：先接好线、给电")
        used = {v["id"] for v in self.map.values()}
        if ids:
            cands = [int(i) for i in ids if int(i) in found]
        else:
            cands = [i for i in found if i not in used]      # 已经标过的不再重复驱动
        if not cands:
            raise Refused("没有待校准的舵机：都已经标注过了？要重标就先「撤销上一次」")
        self.candidates = sorted(cands)
        self.i, self.last, self.error, self.active = 0, None, None, True
        self.phase = "ready"
        self.s.log.info(f"一键校准 ID：开始，待校准 {len(self.candidates)} 颗 {self.candidates}",
                        cat="校准")
        return self.snapshot()

    def nudge(self):
        """驱动当前这一颗（小幅来回），量出实际位移。"""
        if not self.active:
            raise Refused("没在流程里：先点「一键校准 ID」")
        sid = self.current_id
        if sid is None:
            raise Refused("已经全部走完了")
        ops = self.s.ops
        if self.s.latched:
            # 这个动作本来就是要让舵机动；跟页面上点「全部扭矩开」是同一件事，显式记一条日志
            self.s.latched = False
            self.s.log.info("一键校准：解除卸力锁定（要驱动舵机做识别）", cat="安全")
        try:
            p0 = ops.read_pos(sid)
            ops.torque_on_aligned([sid])
            sign = 1 if self.s.directions.get(sid, -1) < 0 else -1
            target = max(0, min(4095, p0 + sign * NUDGE_STEPS))
            ops.goal(sid, target)
            time.sleep(NUDGE_WAIT_S)
            p1 = ops.read_pos(sid)
            ops.goal(sid, p0)                     # 回原位，别让鸭子歪着
            time.sleep(0.2)
        finally:
            try:
                ops.torque_off([sid])
            except Exception:                     # noqa: BLE001 —— 关扭矩失败不该吞掉上面的异常
                pass
        delta = abs(p1 - p0)
        self.last = {"id": sid, "before": p0, "after": p1, "delta": delta,
                     "at": time.strftime("%H:%M:%S")}
        if delta < MOVE_THRESHOLD:
            self.phase = "ready"
            raise Refused(f"#{sid} 没动（位移 {delta} 步）：检查线有没有松、有没有供电，"
                          f"或者它卡住了；也可以点「跳过这颗」")
        self.phase = "moved"
        self.s.log.info(f"一键校准：#{sid} 动了 {delta} 步（{p0} → {p1}），等操作员点部位",
                        cat="校准")
        return self.snapshot()

    def confirm(self, joint, servo_id=None, replace=False):
        """操作员点了鸭子上的部位并确认编号：写进映射表。"""
        if not self.active:
            raise Refused("没在流程里")
        if self.phase != "moved":
            raise Refused("这一颗还没驱动过：先点「驱动它」，看它动完再标注")
        sid = int(servo_id if servo_id is not None else self.last["id"])
        if joint not in JOINT_NAMES:
            raise Refused(f"不认识的部位：{joint}")
        if sid != self.last["id"]:
            raise Refused(f"编号对不上：刚才驱动的是 #{self.last['id']}，你要标的是 #{sid}；"
                          f"要换号请先「驱动它」到那一颗")
        other = self.map.get(joint)
        if other and other["id"] != sid and not replace:
            raise Refused(f"「{JOINT_CN[joint]}」已经标注过（#{other['id']}）："
                          f"如果这次才是对的，勾上「覆盖已有标注」再来")
        clash = next((j for j, v in self.map.items() if v["id"] == sid and j != joint), None)
        if clash:
            raise Refused(f"编号冲突：#{sid} 已经标给了「{JOINT_CN[clash]}」。"
                          f"同一颗舵机不能同时是两个部位")

        std = IDS[JOINT_NAMES.index(joint)]
        old_sid = sid
        if 101 <= sid <= 199 and sid != std:
            ops = getattr(self.s, "ops", None)
            if ops is None or not hasattr(ops, "relabel"):
                raise Refused("要先装「装配后重标」的后端（servo_ops.relabel）才能直接写 ID")
            ops.relabel(sid, std)        # 目标占用 / 写失败 / 回读不符都会抛 Refused
            sid = std
        elif sid != std:
            raise Refused(f"这颗是标准号 {sid}，不是「{JOINT_CN[joint]}」应装的 {std}；先改号再来标注")

        self.map[joint] = {"id": sid, "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                           "delta": self.last["delta"]}
        self.save_map()
        note = f"（#{old_sid} → #{sid}，已写舵机 ID）" if old_sid != sid else ""
        self.s.log.info(f"一键校准：{JOINT_CN[joint]} ← #{sid}{note}", cat="校准")
        self._advance()
        return self.snapshot()

    def write_mapped_ids(self):
        """把已经标注过的 1xx 按映射一次性写成标准关节号（一次一颗，失败即停）。"""
        if self.active:
            raise Refused("正在校准流程里：先点「结束」再批量写 ID")
        ops = getattr(self.s, "ops", None)
        if ops is None or not hasattr(ops, "relabel"):
            raise Refused("舵机总线没打开，或没装「装配后重标」的后端")
        done, failed = [], []
        for joint, v in list(self.map.items()):
            sid = v.get("id")
            if not isinstance(sid, int) or not (101 <= sid <= 199):
                continue
            std = IDS[JOINT_NAMES.index(joint)]
            try:
                ops.relabel(sid, std)
            except Exception as e:  # noqa: BLE001 —— 把第一颗失败原因原样给页面
                failed.append({"joint": joint, "cn": JOINT_CN[joint], "id": sid,
                               "std": std, "reason": str(e)})
                break                      # 失败即停：后面继续写可能连累更多颗
            v["id"] = std
            v["at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            self.save_map()
            done.append({"joint": joint, "cn": JOINT_CN[joint], "src": sid, "dst": std})
        return {"done": done, "failed": failed}

    def skip(self):
        if not self.active:
            raise Refused("没在流程里")
        sid = self.current_id
        self.s.log.warn(f"一键校准：跳过 #{sid}", cat="校准")
        self._advance()
        return self.snapshot()

    def undo(self):
        """撤掉最后一条标注。"""
        if not self.map:
            raise Refused("还没有标注可撤")
        joint = max(self.map, key=lambda j: self.map[j].get("at") or "")
        sid = self.map.pop(joint)["id"]
        self.save_map()
        self.s.log.info(f"一键校准：撤销「{JOINT_CN[joint]}」← #{sid}", cat="校准")
        if self.active:
            self._advance()
        return self.snapshot()

    def reset(self):
        """总线重开 / 关掉：流程状态清空，映射表留着（它跟总线无关）。"""
        self.active, self.phase, self.last, self.error = False, "idle", None, None
        self.candidates, self.i = [], 0
        return self.snapshot()

    def stop(self):
        self.active = False
        self.phase = "idle"
        self.last = None
        self.s.log.info("一键校准：结束", cat="校准")
        return self.snapshot()

    # ---------------------------------------------------------------- 给页面
    def snapshot(self):
        done = [j for j in JOINT_NAMES if j in self.map]
        return {
            "active": self.active,
            "phase": self.phase,
            "index": self.i + 1 if self.active and self.current_id is not None else 0,
            "total": len(self.candidates),
            "current_id": self.current_id,
            "last": self.last,
            "error": self.error,
            "map": self.map,
            "done": len(done),
            "pending": [j for j in JOINT_NAMES if j not in self.map],
            "joints": [{"name": j, "cn": JOINT_CN[j], "std": IDS[k], "id": self.map.get(j, {}).get("id")}
                       for k, j in enumerate(JOINT_NAMES)],
        }
