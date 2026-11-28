#!/usr/bin/env python3
"""最小 updaterd IPC 客户端，避免在 shell 里拼 JSON。

  engine_call.py update.check component=software
  engine_call.py update.apply component=software version=2026.1128.1

输出引擎原始回包；JSON-RPC 出错时退出码 1。
"""
import json
import socket
import sys

SOCK = '/run/microduck-updater/engine.sock'


def main():
    if len(sys.argv) < 2:
        print('用法: engine_call.py <method> [key=value ...]', file=sys.stderr)
        return 2
    method = sys.argv[1]
    params = {}
    for item in sys.argv[2:]:
        key, _, value = item.partition('=')
        # 值看起来像 JSON 对象/数组就解析，便于传 target={"exact":"1.2.3"} 这类嵌套参数
        if value[:1] in ('{', '['):
            try:
                params[key] = json.loads(value)
                continue
            except ValueError:
                pass
        params[key] = value
    timeout = 300 if method in ('update.apply', 'update.rollback') else 30
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(timeout)
        conn.connect(SOCK)
        conn.sendall(json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': method,
                                 'params': params}).encode() + b'\n')
        reader = conn.makefile('rb')
        while True:
            raw = reader.readline()
            if not raw:
                return 1
            try:
                message = json.loads(raw)
            except ValueError:
                continue
            if message.get('id') == 1:
                print(json.dumps(message, ensure_ascii=False))
                return 1 if 'error' in message else 0
            if 'method' in message:
                params = message.get('params') or {}
                print('[%s] %s' % (message['method'], json.dumps(params, ensure_ascii=False)[:200]),
                      file=sys.stderr, flush=True)


if __name__ == '__main__':
    raise SystemExit(main())
