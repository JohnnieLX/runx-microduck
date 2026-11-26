"""Read-only camera service health/configuration and short-lived ToF subscriptions.

Neither configuration nor mediad's hello proves that a camera is present. The
browser verifies video separately. Neither read uses a robotd control connection.
"""
import asyncio
import base64
import json
from pathlib import Path
import struct
import time
import tomllib
import zlib

from .rpc import (RpcError, Timeout as RpcTimeout, Unreachable, encode, open_conn,
                  parse_addr, read_message)

TOF_TIMEOUT_S = 1.0
TOF_LINE_LIMIT = 64 * 1024
CAMERA_TIMEOUT_S = 0.8
CAMERA_LINE_LIMIT = 64 * 1024
MAX_MEDIA_LINE = 1024 * 1024
MAX_MEDIA_SIDE = 1920
MAX_MEDIA_PIXELS = 1920 * 1080
MAX_MEDIA_PAYLOAD = MAX_MEDIA_PIXELS * 2
MAX_MEDIA_PNG = 768 * 1024
DEFAULT_CAMERA_ADDR = "unix:/run/mediad/media.sock"


def _view(state, connected=False, sensor=None, reason=None, hz=None):
    return {"state": state, "connected": connected, "sensor": sensor, "reason": reason,
            "rows": 8, "cols": 8, "hz": hz, "seq": None, "age_ms": None,
            "distance_mm": [], "status": [], "valid_count": 0,
            "nearest_mm": None, "farthest_mm": None, "zones": [], "simulated": sensor in ("sim", "fake")}


def _integer(value, low, high):
    return type(value) is int and low <= value <= high


def _geometry(data):
    return all(type(data.get(key)) is int and data[key] == 8 for key in ("rows", "cols"))


def _metadata(data):
    if not isinstance(data, dict) or data.get("accepted") is not True:
        raise ValueError("ToF 订阅没有被接受")
    if not _geometry(data) or not _integer(data.get("hz"), 1, 255):
        raise ValueError("ToF 服务返回的尺寸或频率不正确")
    for key, limit in (("sensor", 100), ("unavailable", 2048)):
        value = data.get(key)
        if value is not None and (not isinstance(value, str) or not value or len(value) > limit):
            raise ValueError(f"ToF 服务返回的 {key} 不正确")
    return data


def _frame_view(data, metadata):
    if not isinstance(data, dict) or not _geometry(data):
        raise ValueError("ToF 帧尺寸必须为 8×8")
    if not _integer(data.get("seq"), 0, 2**64 - 1):
        raise ValueError("ToF 帧序号不正确")
    for key in ("at_us", "t_ns"):
        if key in data and not _integer(data[key], 0, 2**64 - 1):
            raise ValueError("ToF 帧时间不正确")
    distances, statuses = data.get("distance_mm"), data.get("status")
    for values, low, high in ((distances, -32768, 32767), (statuses, 0, 255)):
        if not isinstance(values, list) or len(values) != 64 or not all(_integer(v, low, high) for v in values):
            raise ValueError("ToF 帧需要 64 个有界整数距离和状态")
    received = time.monotonic()
    zones, valid = [], []
    for mm, status in zip(distances, statuses):
        kind = "no_target" if status == 255 else "unusable"
        if status in (5, 9) and mm > 0:
            kind = "range"
            valid.append(mm)
        zones.append({"kind": kind, "mm": mm if kind == "range" else None, "status": status})
    result = _view("ready", True, metadata.get("sensor"), hz=metadata["hz"])
    # at_us belongs to the daemon's lifetime; t_ns may come from a different
    # computer in development. A new subscription only receives future frames.
    result.update(seq=data["seq"], age_ms=max(0, int((time.monotonic() - received) * 1000)),
                  distance_mm=distances, status=statuses, zones=zones, valid_count=len(valid),
                  nearest_mm=min(valid) if valid else None, farthest_mm=max(valid) if valid else None)
    return result


def _reject_constant(value):
    raise ValueError(f"ToF JSON 含有非有限数值 {value}")


async def _message(reader, service="ToF", line_limit=TOF_LINE_LIMIT):
    try:
        raw = await reader.readline()
    except (ValueError, asyncio.LimitOverrunError):
        raise ValueError(f"{service} 消息超过 64 KiB") from None
    if not raw:
        raise ConnectionError(f"{service} 服务连接已断开")
    if len(raw) > line_limit:
        raise ValueError(f"{service} 消息超过 64 KiB")
    if not raw.endswith(b"\n"):
        raise ValueError(f"{service} 消息没有完整结束")
    try:
        message = json.loads(raw, parse_constant=_reject_constant)
    except (ValueError, UnicodeError, RecursionError):
        raise ValueError(f"{service} 服务返回了无效 JSON") from None
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        raise ValueError(f"{service} 服务返回的消息格式不正确")
    return message


def _convert_uyvy(payload, width, height, rotate):
    """Convert, orient and nearest-neighbor scale directly into bounded RGB output."""
    rotated_width, rotated_height = ((height, width) if rotate in (90, 270) else (width, height))
    scale = min(1.0, 640 / rotated_width, 480 / rotated_height)
    out_width = min(640, max(1, int(rotated_width * scale)))
    out_height = min(480, max(1, int(rotated_height * scale)))
    rgb = bytearray(out_width * out_height * 3)
    offset = 0
    for y in range(out_height):
        rotated_y = y * rotated_height // out_height
        for x in range(out_width):
            rotated_x = x * rotated_width // out_width
            if rotate == 90:
                source_x, source_y = rotated_y, height - 1 - rotated_x
            elif rotate == 180:
                source_x, source_y = width - 1 - rotated_x, height - 1 - rotated_y
            elif rotate == 270:
                source_x, source_y = width - 1 - rotated_y, rotated_x
            else:
                source_x, source_y = rotated_x, rotated_y
            pair = (source_y * width + (source_x & ~1)) * 2
            y_value = payload[pair + 1 + 2 * (source_x & 1)] - 16
            u_value = payload[pair] - 128
            v_value = payload[pair + 2] - 128
            rgb[offset] = min(255, max(0, (298 * y_value + 409 * v_value + 128) >> 8))
            rgb[offset + 1] = min(255, max(0, (298 * y_value - 100 * u_value
                                               - 208 * v_value + 128) >> 8))
            rgb[offset + 2] = min(255, max(0, (298 * y_value + 516 * u_value + 128) >> 8))
            offset += 3
    return rgb, out_width, out_height


def _png_chunk(kind, data):
    return (struct.pack(">I", len(data)) + kind + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))


def _encode_png(rgb, width, height):
    stride = width * 3
    scanlines = bytearray((stride + 1) * height)
    for y in range(height):
        start = y * (stride + 1)
        scanlines[start + 1:start + 1 + stride] = rgb[y * stride:(y + 1) * stride]
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    png = (b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", header)
           + _png_chunk(b"IDAT", zlib.compress(bytes(scanlines), 6)) + _png_chunk(b"IEND", b""))
    if len(png) > MAX_MEDIA_PNG:
        raise ValueError("media.frame PNG exceeds the image limit")
    return base64.b64encode(png).decode("ascii")


class MediaFrameClient:
    """Fetch one raw UYVY frame and return a bounded PNG, without video history."""

    def __init__(self, addr=DEFAULT_CAMERA_ADDR, timeout=5.0, clock=None):
        # 板端 mediad 实测交付一帧需 1.6–2.9 秒，0.8 秒默认值会几乎必然超时。
        self.addr = addr
        self.timeout = timeout
        self.clock = clock or time.time

    async def frame(self):
        writer = None
        try:
            async with asyncio.timeout(self.timeout):
                reader, writer = await open_conn(self.addr)
                writer.write(encode(1, "media.frame", {}))
                await writer.drain()
                message = await read_message(reader, self.timeout)
                if (not isinstance(message, dict) or message.get("jsonrpc") != "2.0"
                        or type(message.get("id")) is not int or message["id"] != 1
                        or "method" in message):
                    raise ValueError("invalid media.frame response")
                if "error" in message:
                    error = message["error"] if isinstance(message["error"], dict) else {}
                    raise RpcError("media.frame", error.get("code"), error.get("message", ""),
                                   error.get("data"))
                result = message.get("result")
                if not isinstance(result, dict) or result.get("format") != "UYVY":
                    raise ValueError("invalid media.frame response")
                width, height = result["width"], result["height"]
                rotate, payload_size = result["rotate"], result["bytes"]
                captured_us = result["captured_at_unix_us"]
                sequence = result.get("sequence")
                integer_values = (width, height, rotate, payload_size, captured_us)
                if any(type(value) is not int for value in integer_values):
                    raise ValueError("invalid media.frame response")
                if (not 0 < width <= MAX_MEDIA_SIDE or not 0 < height <= MAX_MEDIA_SIDE
                        or width % 2 or width * height > MAX_MEDIA_PIXELS
                        or rotate not in (0, 90, 180, 270) or captured_us < 0
                        or payload_size != width * height * 2 or payload_size > MAX_MEDIA_PAYLOAD
                        or (sequence is not None and (type(sequence) is not int or sequence < 0))):
                    raise ValueError("invalid media.frame response")
                payload = await reader.readexactly(payload_size)
            rgb, out_width, out_height = _convert_uyvy(payload, width, height, rotate)
            encoded = _encode_png(rgb, out_width, out_height)
            if len(encoded) > MAX_MEDIA_LINE:
                raise ValueError("media.frame base64 exceeds the image limit")
            captured_ms = captured_us // 1000
            now_ms = int(self.clock() * 1000)
            if captured_ms > now_ms:
                raise ValueError("media.frame timestamp is in the future")
            return {"width": out_width, "height": out_height, "rotate": 0,
                    "sequence": sequence, "captured_at_ms": captured_ms,
                    "age_ms": now_ms - captured_ms, "mime": "image/png", "data_base64": encoded}
        except TimeoutError:
            raise RpcTimeout(f"media.frame {self.timeout:g} 秒没回话") from None
        except asyncio.IncompleteReadError as error:
            raise Unreachable("media.frame 二进制帧被截断") from error
        except (ConnectionError, OSError) as error:
            raise Unreachable(f"media.frame 连接断了：{type(error).__name__}") from error
        except (KeyError, TypeError) as error:
            raise ValueError("invalid media.frame response") from error
        finally:
            if writer is not None:
                writer.close()
                try:
                    await asyncio.wait_for(writer.wait_closed(), 0.1)
                except (TimeoutError, ConnectionError, OSError):
                    writer.transport.abort()


class Sensors:
    def __init__(self, log=None, root="/", tof_addr="unix:/run/tofd/tof.sock", camera_signaling_port=8443,
                 camera_addr="unix:/run/mediad/media.sock"):
        self.log = log
        self.root = Path(root)
        if tof_addr != "none":
            parse_addr(tof_addr)
        self.tof_addr = tof_addr
        self.camera_signaling_port = camera_signaling_port
        if camera_addr != "none":
            parse_addr(camera_addr)
        self.camera_addr = camera_addr
        self._tof_task = None
        self._tof_waiters = {}

    async def camera(self):
        result = await asyncio.to_thread(self._camera_config)
        state, reason = await self._camera_service()
        result.update(service_state=state, service_reason=reason)
        return result

    async def _camera_service(self):
        if self.camera_addr == "none":
            return "unknown", "未配置摄像头服务探测"
        writer = None
        try:
            # One fresh read-only hello; do not request a capture or start video.
            async with asyncio.timeout(CAMERA_TIMEOUT_S):
                kind, *address = parse_addr(self.camera_addr)
                if kind == "unix":
                    open_unix = getattr(asyncio, "open_unix_connection", None)
                    if not callable(open_unix):
                        return "unknown", "本机不支持 Unix socket，开发时请配置 tcp: 地址"
                    reader, writer = await open_unix(address[0], limit=CAMERA_LINE_LIMIT)
                else:
                    reader, writer = await asyncio.open_connection(*address, limit=CAMERA_LINE_LIMIT)
                writer.write(encode(1, "hello", {}))
                await writer.drain()
                response = await _message(reader, "摄像头", CAMERA_LINE_LIMIT)
                if type(response.get("id")) is not int or response["id"] != 1 or "method" in response:
                    raise ValueError("摄像头服务 hello 回复格式不正确")
                if "error" in response:
                    error = response["error"]
                    message = error.get("message") if isinstance(error, dict) else "hello 失败"
                    raise ValueError(f"摄像头服务拒绝 hello：{str(message)[:2048]}")
                result = response.get("result")
                api_version = result.get("api_version") if isinstance(result, dict) else None
                if type(api_version) is not int or api_version <= 0:
                    raise ValueError("摄像头服务 hello 没有有效的 API 版本")
                return "online", None
        except NotImplementedError:
            return "unknown", "本机不支持 Unix socket，开发时请配置 tcp: 地址"
        except TimeoutError:
            return "offline", "摄像头服务没有及时回应"
        except (ConnectionError, OSError):
            return "offline", "摄像头服务未在线或连接已断开"
        except ValueError as exc:
            return "offline", f"摄像头服务回复无效：{exc}"
        finally:
            if writer is not None:
                writer.close()
                try:
                    await asyncio.wait_for(writer.wait_closed(), 0.1)
                except (TimeoutError, ConnectionError, OSError):
                    writer.transport.abort()

    def _camera_config(self):
        result = {"source": "unknown", "source_label": "来源未知（等待视频确认）",
                  "source_basis": "config", "source_verified": False,
                  "signaling_port": self.camera_signaling_port, "error": None}
        try:
            config = tomllib.loads((self.root / "etc/robot/robotd.toml").read_text(encoding="utf-8"))
        except FileNotFoundError:
            result["error"] = "未找到摄像头来源配置，仍可尝试连接视频"
            return result
        except (OSError, UnicodeError, ValueError):
            result["error"] = "摄像头来源配置无法读取，仍可尝试连接视频"
            return result
        media = config.get("media")
        if not isinstance(media, dict):
            result["error"] = "未配置摄像头来源，等待视频元数据确认"
            return result
        source = media.get("source")
        if source in ("camera", "test"):
            result["source"] = source
            result["source_label"] = ("摄像头（配置，尚未验证）" if source == "camera"
                                      else "测试画面（配置）")
        elif "camera" in media:
            result["error"] = "配置仅含旧版 media.camera，当前运行端会忽略它；等待视频元数据确认"
        else:
            result["error"] = "摄像头来源配置未知，等待视频元数据确认"
        return result

    async def tof(self):
        if self.tof_addr == "none":
            return _view("unavailable", reason="未配置 ToF 服务")
        task = self._tof_task
        if task is None or task.done():
            task = self._tof_task = asyncio.create_task(self._read_tof())
        self._tof_waiters[task] = self._tof_waiters.get(task, 0) + 1
        try:
            return await asyncio.shield(task)
        finally:
            self._tof_waiters[task] -= 1
            if not self._tof_waiters[task]:
                del self._tof_waiters[task]
                if not task.done():
                    # A new viewer must start its own read while this canceled
                    # connection is still finishing wait_closed().
                    if self._tof_task is task:
                        self._tof_task = None
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

    async def _read_tof(self):
        writer = None
        connected = False
        metadata = None
        try:
            async with asyncio.timeout(TOF_TIMEOUT_S):
                kind, *address = parse_addr(self.tof_addr)
                if kind == "unix":
                    open_unix = getattr(asyncio, "open_unix_connection", None)
                    if not callable(open_unix):
                        return _view("unavailable", reason="本机不支持 Unix socket，开发时请配置 tcp: 地址")
                    reader, writer = await open_unix(address[0], limit=TOF_LINE_LIMIT)
                else:
                    reader, writer = await asyncio.open_connection(*address, limit=TOF_LINE_LIMIT)
                connected = True
                # tofd has no hello handler: its only depth request is tof.stream.
                writer.write(encode(1, "tof.stream", {}))
                await writer.drain()
                response = await _message(reader)
                if type(response.get("id")) is not int or response["id"] != 1:
                    raise ValueError("ToF 订阅回复序号不正确")
                if "error" in response:
                    error = response["error"]
                    message = error.get("message") if isinstance(error, dict) else "订阅失败"
                    raise ValueError(f"ToF 服务拒绝订阅：{str(message)[:2048]}")
                metadata = _metadata(response.get("result"))
                notification = await _message(reader)
                if notification.get("method") != "tof.frame" or "id" in notification:
                    raise ValueError("ToF 订阅必须返回 tof.frame 通知")
                return _frame_view(notification.get("params"), metadata)
        except TimeoutError:
            if metadata is not None:
                reason = metadata.get("unavailable")
                return _view("unavailable" if reason else "waiting", True, metadata.get("sensor"),
                             reason or "正在等待 ToF 第一帧", metadata["hz"])
            return _view("error" if connected else "unavailable", connected,
                         reason="ToF 服务没有及时回应" if connected else "连接 ToF 服务超时")
        except (ConnectionError, OSError) as exc:
            return _view("error" if connected else "unavailable", False,
                         sensor=metadata.get("sensor") if metadata else None,
                         reason="ToF 服务连接已断开" if connected else f"ToF 服务未在线：{exc}",
                         hz=metadata.get("hz") if metadata else None)
        except ValueError as exc:
            return _view("error", connected, sensor=metadata.get("sensor") if metadata else None,
                         reason=f"ToF 数据无效：{exc}", hz=metadata.get("hz") if metadata else None)
        finally:
            if writer is not None:
                writer.close()
                try:
                    await asyncio.wait_for(writer.wait_closed(), 0.1)
                except (TimeoutError, ConnectionError, OSError):
                    writer.transport.abort()
