"""设置页的「扬声器」：喇叭音量（0–100）和静音，另有一个「试听」按钮。

- 调音量走主程序的 robot.setVolume（control.66 起有）：马上生效，管的是声卡上喇叭那一路，鸭子的叫声、语音回复都跟着变。
  传 0 主程序会直接关掉喇叭输出那一路（真正的静音，不是调到很小）。
- 存下来靠主程序配置里的 [audio] volume：主程序每次启动都会把喇叭调到这个值（不写就是不动音量，板子开机是最大）。
  写配置交给 root 小助手 play-set（和「玩法」页的开机打招呼同一段，test_volume.py 核对两边的键一样）。
  只有主程序自己报了能调音量才写：更早的配套驱动不认这个键，写了可能起不来。
- 静音时记住静音前的音量，取消静音回到那个音量。记在 Studio 的状态目录里（volume-setting.json），换电脑、换手机都一样。

页面上的音量就是存下来的那个值（没存过按 100 算）。主程序另外报的当前值放在 driver_volume 里，两边不一样
（有人在 Studio 之外调过、还没重启鸭子）时页面提示一句。
"""
import asyncio
import json
import os
import tempfile
import tomllib
from pathlib import Path

from .play import ROBOTD_TOML

SECTION = "audio"
KEY = "volume"
DEFAULT = 100
SETTINGS_FILE = "volume-setting.json"
PREVIEW_TAG = "coo"


def _valid(v):
    return type(v) is int and 0 <= v <= DEFAULT


def saved_volume(data):
    """主程序配置里存的音量；没写、或写的不是 0–100 的整数，回 None（按默认算）。"""
    table = data.get(SECTION) if isinstance(data, dict) else None
    if isinstance(table, dict) and _valid(table.get(KEY)):
        return table[KEY]
    return None


def load_last(state_dir):
    """静音前的音量（取消静音用）；没记过回 None。"""
    if not state_dir:
        return None
    try:
        with open(os.path.join(state_dir, SETTINGS_FILE), encoding="utf-8") as f:
            last = json.load(f).get("last")
    except (OSError, ValueError, AttributeError):
        return None
    return last if _valid(last) and last > 0 else None


def save_last(state_dir, volume):
    if not state_dir or volume <= 0:
        return
    os.makedirs(state_dir, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".volume-setting-", dir=state_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"last": volume}, f)
        os.replace(tmp, os.path.join(state_dir, SETTINGS_FILE))
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass


class Speaker:
    def __init__(self, rd, log, helper=None, root="/", state_dir=None):
        self.rd, self.log, self.root = rd, log, root
        self.state_dir = state_dir
        if helper is None:
            from . import helper as helper_module
            helper = helper_module
        self.helper = helper
        self._lock = asyncio.Lock()

    def _read(self):
        path = Path(self.root) / ROBOTD_TOML.lstrip("/")
        try:
            return tomllib.loads(path.read_text(encoding="utf-8")), None
        except FileNotFoundError:
            return {}, None
        except (OSError, ValueError) as e:
            return None, f"读不了主程序配置（{type(e).__name__}: {e}）"

    async def _driver(self, method="robot.volume", params=None):
        """问一次主程序；连不上回 None。"""
        addr = getattr(self.rd, "addr", None)
        if addr is None:
            return None
        try:
            from .rpc import call_once
            return await call_once(addr, method, params or {}, timeout=1.0, name="音量", log=None)
        except Exception:  # noqa: BLE001  连不上 / 没有这个指令，都算不支持
            return None

    @staticmethod
    def _applies(answer):
        return isinstance(answer, dict) and answer.get("applies") is True

    async def snapshot(self):
        data, error = self._read()
        saved = saved_volume(data or {}) if data is not None else None
        driver = await self._driver()
        supported = self._applies(driver)
        volume = saved if saved is not None else (driver.get("volume") if supported else DEFAULT)
        return {
            "supported": supported,
            "why": None if supported else "现在的配套驱动不能调音量：先在「设置 → 软件更新」装 control.66 或更新的配套驱动",
            "volume": volume,
            "muted": volume == 0,
            "saved": saved,
            "last": load_last(self.state_dir),
            "driver_volume": driver.get("volume") if supported else None,
            "config_error": error,
            "path": ROBOTD_TOML,
        }

    async def set(self, volume, by):
        """调音量并存下来。0 = 静音。回改完以后的状态。"""
        if not _valid(volume):
            raise VolumeError("音量是 0–100 的整数", status=400)
        async with self._lock:
            answer = await self._driver("robot.setVolume", {KEY: volume})
            if not self._applies(answer):
                raise VolumeError("现在的配套驱动不能调音量：先在「设置 → 软件更新」装 control.66 或更新的配套驱动")
            data, error = self._read()
            if data is None:
                raise VolumeError(f"音量已经调到 {volume}，但没存下来（下次开机恢复原样）：{error}")
            greet = data.get(SECTION).get("greet") if isinstance(data.get(SECTION), dict) else None
            values = {"greet": greet if isinstance(greet, bool) else True, KEY: volume}
            ok, result, detail = await asyncio.to_thread(self.helper.play_set, by, SECTION, values)
            if not ok:
                reason = (detail or {}).get("reason") if isinstance(detail, dict) else None
                if result == "bad_verb":
                    reason = "鸭子上的小助手太旧：先装完整的 Studio 更新"
                raise VolumeError(f"音量已经调到 {volume}，但没存下来（下次开机恢复原样）：{reason or result}")
        save_last(self.state_dir, volume)
        if self.log is not None:
            self.log.info(f"扬声器音量：{volume}{'（静音）' if volume == 0 else ''}（{by}）", cat="扬声器")
        return await self.snapshot()

    async def preview(self, by):
        """叫一声，听听现在的音量。主程序只是收下这件事，不保证一定响。"""
        answer = await self._driver("robot.sound", {"tag": PREVIEW_TAG})
        if not (isinstance(answer, dict) and answer.get("accepted") is True):
            raise VolumeError("主程序现在不叫：确认它已经起来，并且没有在更新")
        return {"accepted": True}


class VolumeError(ValueError):
    def __init__(self, message, *, status=409):
        super().__init__(message)
        self.status = status
