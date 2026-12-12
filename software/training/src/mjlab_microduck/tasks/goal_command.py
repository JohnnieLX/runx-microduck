"""目标点跟随（GoalReaching）命令。

只改训练时的命令采样分布，不改任何契约
--------------------------------------
标准 velocity 任务的 ``twist`` 命令在每个 resample 时刻抽三条**独立**均匀
随机数 ``(vx, vy, wz)``，三者互不相关。真机遥控给的是「朝某个方向走」这种
连贯意图，独立均匀采样会产生大量物理上自相矛盾的组合（例如一边 0.4 m/s
前进、一边 1.0 rad/s 转向），策略只能学到一个处处妥协的保守步态。

本命令把 cmd 换成「由机体坐标系里一个目标点的极坐标推导出的速度」：

    dist, ang_b = 目标点在机体坐标系的极坐标        (ang_b > 0 = 目标在右侧)
    cmd[0] = clamp(goal_gain · dist, 0, vx_max) · max(0, cos ang_b)
    cmd[1] = 0
    cmd[2] = clamp(goal_yaw_gain · ang_b, ±wz_max)

三个槽位的**物理语义完全不变**（vx [m/s]、vy [m/s]、wz [rad/s]），因此：

* 61 维观测布局不动（AGENTS.md 的不变量）
* ``track_linear_velocity`` / ``track_angular_velocity`` 奖励照旧可用，
  wandb 的 ``Metrics/twist/error_vel_xy`` / ``error_vel_yaw`` 仍然有意义
* 不需要改 ``scripts/export.py``，也不需要改运行时观测契约
* 部署时上位机照旧发速度指令；「跟随」由上位机把目标点转成速度即可

到达判定：``dist < arrive_radius`` 时三条命令全部归零 → 策略停在原地。这
正是真机「走到目标就停下」的行为，也是部署时的 idle 状态，必须显式训练。

与 ``RelativeHeadingVelocityCommand`` 的区别：后者把 cmd[2] 重解释成「航向
误差（rad）」，奖励侧必须换成 ``heading_tracking_reward``，部署契约也随之
改变。本命令刻意不这么做，cmd[2] 始终是角速度指令。
"""

import math
import os
from dataclasses import dataclass

import torch

from mjlab.envs.manager_based_rl_env import ManagerBasedRlEnv
from mjlab_microduck.tasks.mdp import (
    VelocityCommandCommandOnly,
    VelocityCommandCommandOnlyCfg,
)


_DEBUG = os.environ.get("MICRODUCK_GOAL_DEBUG", "") not in ("", "0")


def _yaw_from_quat(q: torch.Tensor) -> torch.Tensor:
    """四元数 (w, x, y, z) → 偏航角（rad，世界系）。"""
    w, x, y, z = q[:, 0], q[:, 1], q[:, 2], q[:, 3]
    return torch.atan2(2.0 * (w * z + x * y), 1.0 - 2.0 * (y * y + z * z))


class GoalVelocityCommand(VelocityCommandCommandOnly):
    """cmd 由「机体系里的一个目标点」每步重算的 velocity 命令。"""

    def __init__(self, cfg: "GoalVelocityCommandCfg", env: ManagerBasedRlEnv):
        super().__init__(cfg, env)
        # 目标点，世界系 xy (m)
        self._goal_w = torch.zeros(self.num_envs, 2, device=self.device)
        # 该 env 是否已经抽到过有效目标点。正常路径由 reset() 和
        # _resample_command() 重采样；若框架某条路径只更新命令而没有重采样，
        # 这个 flag 会让 _update_command 补抽一次，避免沿用旧目标或零目标。
        self._goal_ready = torch.zeros(self.num_envs, dtype=torch.bool, device=self.device)
        # 速度上限沿用 cfg.ranges，保证与标准 velocity 任务完全一致
        vx = cfg.ranges.lin_vel_x
        wz = cfg.ranges.ang_vel_z
        self._vx_max = float(max(abs(vx[0]), abs(vx[1])))
        self._wz_max = float(max(abs(wz[0]), abs(wz[1])))
        self._k_v = float(cfg.goal_gain)
        self._k_yaw = float(cfg.goal_yaw_gain)
        self._arrive = float(cfg.arrive_radius)
        self._goal_range = (float(cfg.goal_range[0]), float(cfg.goal_range[1]))
        self._dbg_n = 0
        if _DEBUG:
            print(
                f"[goal] term built: {type(self).__name__} "
                f"num_envs={self.num_envs} cfg={type(cfg).__name__}",
                flush=True,
            )

    def _pose(self) -> tuple[torch.Tensor, torch.Tensor]:
        """从 qpos 读基座位姿，返回 (xy[m] (N,2), yaw[rad] (N,))。

        为什么不用 ``root_link_pos_w`` / ``root_link_quat_w``：
        reset 刚把新位姿写进 qpos 时，``xquat`` 还没重新算，读出来是上一
        episode 的旧值（stale）。``qpos`` 是 ``write_root_pose`` 立刻写的，
        任何时刻都是新的。``mdp.reset_with_forward_velocity`` 出于同样原因
        也从 qpos 读 yaw。这里两个函数共用同一来源，坐标系必然一致。
        """
        free = self.robot.data.indexing.free_joint_q_adr
        q = self.robot.data.data.qpos
        pos = q[:, free[0:3]][:, :2]
        yaw = _yaw_from_quat(q[:, free[3:7]])
        return pos, yaw

    def reset(self, env_ids: torch.Tensor | None) -> dict[str, float]:
        """Drop the previous episode's goal before the base class resamples.

        A goal is episode state: after a reset, an env must not keep walking to
        the target sampled for its previous episode (or start a new episode
        already inside the arrive radius of that stale target). Clear both the
        coordinates and the readiness flag, then let the base resample and
        sample a fresh target. The explicit fallback keeps that guarantee even
        if a future mjlab release stops resampling commands from ``reset``.
        """
        if env_ids is None:
            env_ids = torch.arange(self.num_envs, device=self.device)
        self._goal_w[env_ids] = 0.0
        self._goal_ready[env_ids] = False
        extras = super().reset(env_ids)
        missing = env_ids[~self._goal_ready[env_ids]]
        if missing.numel() > 0:
            self._sample(missing)
        return extras

    def _sample(self, env_ids: torch.Tensor) -> None:
        """给 env_ids 重新抽一个世界系目标点，极坐标（距离均匀、方位全向）。"""
        n = len(env_ids)
        if n == 0:
            return
        dist = torch.empty(n, device=self.device).uniform_(*self._goal_range)
        bearing = torch.empty(n, device=self.device).uniform_(-math.pi, math.pi)
        pos, yaw = self._pose()
        pos = pos[env_ids]
        yaw = yaw[env_ids]
        self._goal_w[env_ids, 0] = pos[:, 0] + dist * torch.cos(yaw + bearing)
        self._goal_w[env_ids, 1] = pos[:, 1] + dist * torch.sin(yaw + bearing)
        self._goal_ready[env_ids] = True

    def _resample_command(self, env_ids: torch.Tensor) -> None:
        # 基类的重采样仍然要调：它负责写 cmd 的 time_left，也负责抽
        # vel_command_b 的初值（本类在 _update_command 里每步覆写）。
        super()._resample_command(env_ids)
        self._sample(env_ids)
        if _DEBUG:
            print(f"[goal] resample {len(env_ids)} envs", flush=True)

    def _update_command(self) -> None:
        # 不调用 super()._update_command()：基类会用 world-frame 的 heading
        # 控制器把 cmd 重写成转向速率，还负责给 standing env 清零。这里 cmd
        # 每步由目标点重算，「站立」由到达判定自然产生。
        # 兜底：如果框架只更新命令而没有触发 reset/_resample_command，
        # _goal_ready 会保持 False，在这里补抽，避免命令一直为 0 或沿用旧目标。
        need = (~self._goal_ready).nonzero(as_tuple=False).flatten()
        if need.numel() > 0:
            self._sample(need)

        pos, yaw = self._pose()

        dx_w = self._goal_w[:, 0] - pos[:, 0]
        dy_w = self._goal_w[:, 1] - pos[:, 1]
        c, s = torch.cos(yaw), torch.sin(yaw)
        # 世界系 → 机体系
        dx_b = c * dx_w + s * dy_w
        dy_b = -s * dx_w + c * dy_w

        dist = torch.sqrt(dx_b.square() + dy_b.square() + 1e-8)
        ang_b = torch.atan2(dy_b, dx_b)

        # 朝向差越大，前进分量越小（先对准，再推进）——
        # max(0, cos) 保证目标在正后方时命令是「原地转身」而不是「倒着走」。
        v_fwd = (self._k_v * dist).clamp(0.0, self._vx_max)
        v_fwd = v_fwd * torch.cos(ang_b).clamp(min=0.0)
        wz = (self._k_yaw * ang_b).clamp(-self._wz_max, self._wz_max)

        reached = dist < self._arrive
        v_fwd = torch.where(reached, torch.zeros_like(v_fwd), v_fwd)
        wz = torch.where(reached, torch.zeros_like(wz), wz)

        self.vel_command_b[:, 0] = v_fwd
        self.vel_command_b[:, 1] = 0.0
        self.vel_command_b[:, 2] = wz
        # 必须同步 world-frame 命令：奖励与 twist 指标读 vel_command_w，而
        # 基类只在 _resample_command 里写过一次（随机值），不会每步跟上。
        # 生产代码改写 vel_command_b 的 turn-in-place 分支同样显式同步。
        self.vel_command_w[:, 0] = c * v_fwd
        self.vel_command_w[:, 1] = s * v_fwd
        self.vel_command_w[:, 2] = wz

        if _DEBUG and self._dbg_n < 3:
            self._dbg_n += 1
            # get_command("twist") 是奖励/指标真正读到的那个张量。若它和
            # self.vel_command_b 不是同一个对象（值也不同），说明基类在
            # mjlab 1.3.0 里另存了一份 command，本类的写入没被看到。
            gc = self._env.command_manager.get_command("twist")
            print(
                f"[goal] update#{self._dbg_n} same_obj={gc.data_ptr() == self.vel_command_b.data_ptr()} "
                f"dist[:4]={dist[:4].tolist()} "
                f"cmd_b[:4]={self.vel_command_b[:4].tolist()} "
                f"gc[:4]={gc[:4].tolist()} "
                f"vel_b[:4]={self.robot.data.root_link_lin_vel_b[:4].tolist()} "
                f"angvel_b[:4]={self.robot.data.root_link_ang_vel_b[:4].tolist()}",
                flush=True,
            )


@dataclass(kw_only=True)
class GoalVelocityCommandCfg(VelocityCommandCommandOnlyCfg):
    # 目标点距机器人的采样范围 (m)
    goal_range: tuple[float, float] = (0.3, 1.2)
    # 进入该半径视为到达，命令归零 (m)
    arrive_radius: float = 0.15
    # 距离 → 前进速度的比例增益 (1/s)：0.4 时 1 m 正好到 vx_max，近距离
    # 自然减速（1.0 会让 0.3 m 目标也跑满速，初期策略追不上就奖励饱和）
    goal_gain: float = 0.4
    # 航向误差 → 转向角速度的增益 (1/s)：2.0 时 0.5 rad 误差就饱和
    goal_yaw_gain: float = 2.0

    def build(self, env: ManagerBasedRlEnv) -> GoalVelocityCommand:
        return GoalVelocityCommand(self, env)
