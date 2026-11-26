"""Advisory-only shadow exploration. This module has no motion execution path."""
import asyncio
import json
import math
import time

from .ai_client import RequestControl

CHOICES = frozenset({"stop", "forward_short", "turn_left", "turn_right"})


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate field")
        result[key] = value
    return result


def _invalid_constant(value):
    raise ValueError("invalid JSON constant")


def _age(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if math.isfinite(value) and value >= 0 else None


class ShadowExplorer:
    """Run bounded, sequential sensor/VLM cycles and return suggestions only."""

    def __init__(self, sensors, frames, vlm, config, *, clock=None, sleep=None,
                 min_interval=5.0, tof_max_age_ms=500, frame_max_age_ms=5000,
                 obstacle_mm=500, vlm_timeout=3.0):
        self.sensors = sensors
        self.frames = frames
        self.vlm = vlm
        self.config = config
        self.clock = clock or time.monotonic
        self.sleep = sleep or asyncio.sleep
        self.min_interval = min_interval
        self.tof_max_age_ms = tof_max_age_ms
        self.frame_max_age_ms = frame_max_age_ms
        self.obstacle_mm = obstacle_mm
        self.vlm_timeout = vlm_timeout
        self._lock = asyncio.Lock()
        self._last_started = None

    async def decide(self):
        async with self._lock:
            if self._last_started is not None:
                delay = max(0.0, self.min_interval - (self.clock() - self._last_started))
                if delay:
                    await self.sleep(delay)
            self._last_started = self.clock()
            return await self._decide_once()

    async def _decide_once(self):
        record = {"tof_age_ms": None, "frame_age_ms": None, "vlm_latency_ms": 0.0,
                  "raw_choice": None, "final_choice": "stop", "reasons": [],
                  "executed": False}
        reasons = record["reasons"]
        try:
            tof = await self.sensors.tof()
        except Exception:
            reasons.append("tof_error")
            return record
        tof_age = _age(tof.get("age_ms")) if isinstance(tof, dict) else None
        record["tof_age_ms"] = tof_age
        nearest = tof.get("nearest_mm") if isinstance(tof, dict) else None
        valid_tof = (isinstance(tof, dict) and tof.get("state") == "ready"
                     and tof.get("connected") is True and tof_age is not None
                     and type(tof.get("valid_count")) is int and tof["valid_count"] > 0
                     and not isinstance(nearest, bool) and isinstance(nearest, (int, float))
                     and math.isfinite(nearest) and nearest > 0)
        if not valid_tof:
            reasons.append("invalid_tof")
        elif tof_age >= self.tof_max_age_ms:
            reasons.append("stale_tof")
        elif nearest < self.obstacle_mm:
            reasons.append("near_obstacle")

        try:
            frame = await self.frames.frame()
        except Exception:
            reasons.append("frame_error")
            return record
        frame_age = _age(frame.get("age_ms")) if isinstance(frame, dict) else None
        record["frame_age_ms"] = frame_age
        if (not isinstance(frame, dict) or frame.get("mime") not in ("image/jpeg", "image/png")
                or not isinstance(frame.get("data_base64"), str)
                or not frame["data_base64"] or frame_age is None):
            reasons.append("invalid_frame")
        elif frame_age >= self.frame_max_age_ms:
            reasons.append("stale_frame")
        if reasons:
            return record

        prompt = (
            "Choose exactly one shadow exploration action from stop, forward_short, "
            "turn_left, turn_right. Reply only with JSON {\"choice\":\"...\"}. "
            f"ToF nearest obstacle is {nearest} mm. This is advisory only; do not request motion."
        )
        messages = [{"role": "user", "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {
                "url": f"data:{frame['mime']};base64,{frame['data_base64']}"}},
        ]}]
        control = RequestControl()
        started = self.clock()
        request = asyncio.create_task(asyncio.to_thread(
            self.vlm.complete, self.config, messages, max_tokens=32, cancel=control))
        try:
            reply = await asyncio.wait_for(asyncio.shield(request), self.vlm_timeout)
        except (TimeoutError, asyncio.CancelledError) as error:
            control.cancel()
            try:
                await request
            except BaseException:
                pass
            if isinstance(error, asyncio.CancelledError):
                raise
            record["vlm_latency_ms"] = round(max(0.0, (self.clock() - started) * 1000), 3)
            reasons.append("vlm_timeout")
            return record
        except Exception:
            record["vlm_latency_ms"] = round(max(0.0, (self.clock() - started) * 1000), 3)
            reasons.append("vlm_error")
            return record

        latency = round(max(0.0, (self.clock() - started) * 1000), 3)
        record["vlm_latency_ms"] = latency
        record["tof_age_ms"] = round(tof_age + latency, 3)
        record["frame_age_ms"] = round(frame_age + latency, 3)
        if record["tof_age_ms"] >= self.tof_max_age_ms:
            reasons.append("stale_tof")
        if record["frame_age_ms"] >= self.frame_max_age_ms:
            reasons.append("stale_frame")

        try:
            if not isinstance(reply, str) or len(reply) > 256:
                raise ValueError("invalid VLM response size")
            parsed = json.loads(reply, object_pairs_hook=_unique_object,
                                parse_constant=_invalid_constant)
            if not isinstance(parsed, dict) or set(parsed) != {"choice"}:
                raise ValueError("invalid VLM response schema")
            choice = parsed["choice"]
            if not isinstance(choice, str):
                raise ValueError("VLM choice must be text")
            record["raw_choice"] = choice
        except (ValueError, TypeError, json.JSONDecodeError):
            reasons.append("invalid_vlm_response")
            return record
        if choice not in CHOICES:
            reasons.append("invalid_choice")
        elif not reasons:
            record["final_choice"] = choice
        return record
