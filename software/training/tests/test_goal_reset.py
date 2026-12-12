"""Reset contract for the goal-reaching command.

The training stack needs mjlab/torch, which are not installed in the lightweight
test environment. This test loads the real ``goal_command.py`` with minimal
framework stubs and exercises only the reset bookkeeping: the previous goal must
be dropped and a fresh target must be sampled for every reset env.
"""
import importlib.util
import sys
import types
import unittest
from pathlib import Path

import numpy as np

PATH = Path(__file__).resolve().parents[1] / "src/mjlab_microduck/tasks/goal_command.py"


class FakeArray(np.ndarray):
    def numel(self):
        return self.size


def array(values):
    return np.asarray(values).view(FakeArray)


def load_goal_module(base_reset):
    class BaseCommand:
        def reset(self, env_ids):
            return base_reset(self, env_ids)

        def _resample_command(self, env_ids):
            pass

    class BaseCfg:
        pass

    stubs = {
        "torch": types.SimpleNamespace(Tensor=object, arange=np.arange),
        "mjlab": types.ModuleType("mjlab"),
        "mjlab.envs": types.ModuleType("mjlab.envs"),
        "mjlab.envs.manager_based_rl_env": types.SimpleNamespace(
            ManagerBasedRlEnv=object),
        "mjlab_microduck": types.ModuleType("mjlab_microduck"),
        "mjlab_microduck.tasks": types.ModuleType("mjlab_microduck.tasks"),
        "mjlab_microduck.tasks.mdp": types.SimpleNamespace(
            VelocityCommandCommandOnly=BaseCommand,
            VelocityCommandCommandOnlyCfg=BaseCfg),
    }
    saved = {name: sys.modules.get(name) for name in stubs}
    sys.modules.update(stubs)
    try:
        name = "goal_command_reset_under_test"
        spec = importlib.util.spec_from_file_location(name, PATH)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        return module
    finally:
        for key, value in saved.items():
            if value is None:
                sys.modules.pop(key, None)
            else:
                sys.modules[key] = value


def command(module):
    cmd = module.GoalVelocityCommand.__new__(module.GoalVelocityCommand)
    cmd.num_envs = 2
    cmd.device = "cpu"
    cmd._goal_w = array(np.zeros((2, 2)))
    cmd._goal_ready = array([True, True])  # stale goals from the previous episode
    cmd.samples = []

    def sample(env_ids):
        cmd.samples.append(list(env_ids))
        cmd._goal_w[env_ids] = 7.0
        cmd._goal_ready[env_ids] = True

    cmd._sample = sample
    return cmd


class GoalReset(unittest.TestCase):
    def test_reset_clears_old_goal_and_resamples(self):
        def base_reset(self, env_ids):
            self._resample_command(env_ids)
            return {"reset": float(len(env_ids))}

        module = load_goal_module(base_reset)
        cmd = command(module)
        extras = cmd.reset(array([0, 1]))
        self.assertEqual(extras, {"reset": 2.0})
        self.assertEqual(cmd.samples, [[0, 1]])
        self.assertTrue(np.all(cmd._goal_w == 7.0))
        self.assertTrue(np.all(cmd._goal_ready))

    def test_reset_keeps_sampling_even_if_framework_stops_resampling(self):
        module = load_goal_module(lambda self, env_ids: {})
        cmd = command(module)
        cmd.reset(array([0, 1]))
        self.assertEqual(cmd.samples, [[0, 1]])
        self.assertTrue(np.all(cmd._goal_ready))

    def test_reset_only_touches_reset_envs(self):
        module = load_goal_module(lambda self, env_ids: {})
        cmd = command(module)
        cmd._goal_w[:] = 3.0
        cmd.reset(array([1]))
        self.assertEqual(cmd.samples, [[1]])
        self.assertEqual(cmd._goal_w[0].tolist(), [3.0, 3.0])
        self.assertTrue(cmd._goal_ready[1])


if __name__ == "__main__":
    unittest.main()
