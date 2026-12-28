# -*- coding: utf-8 -*-
"""用真实 Chrome（CDP）打开智慧学工平台，抓取「查寝打卡」的接口请求。

用法：
    python capture_xgdt.py

流程：
    1. 自动弹出独立 Chrome，打开 https://ehallxgdt.swu.edu.cn/
    2. 你在浏览器里登录（统一认证 / 普通登录 均可）
    3. 进入「查寝打卡」页面，点开打卡界面
    4. 脚本会把所有 XHR/fetch 请求（URL、方法、请求体、状态）记录到文件并打印
    5. 完成（超时默认 600 秒）
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

from websocket import create_connection

URL = 'https://ehallxgdt.swu.edu.cn/'
CANDIDATES = [
    r'C:\Program Files\Google\Chrome\Application\chrome.exe',
    r'C:\Program Files (x86)\Google\Chrome\Application\chrome.exe',
    r'C:\Program Files\Microsoft\Edge\Application\msedge.exe',
    r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
]

out_dir = os.path.dirname(os.path.abspath(__file__))
captured = []          # (ts, targetId, method, url, postData, resourceType, status)
lock = threading.Lock()
start_ts = time.time()
seen_targets = set()
ws_map = {}


def log(msg):
    print(msg, flush=True)


def get_json(port, path, retries=40):
    for _ in range(retries):
        try:
            with urllib.request.urlopen('http://127.0.0.1:%d%s' % (port, path), timeout=2) as r:
                return json.loads(r.read().decode('utf-8'))
        except Exception:
            time.sleep(0.5)
    return None


def find_browser():
    for p in CANDIDATES:
        if os.path.exists(p):
            return p
    return None


def target_worker(port, target):
    tid = target.get('id')
    url = target.get('webSocketDebuggerUrl')
    if not url:
        return
    try:
        ws = create_connection(url, timeout=1)
    except Exception:
        return
    ws_map[tid] = ws
    pending = {}

    def send(method, params=None, _id=[0]):
        _id[0] += 1
        pending[_id[0]] = method
        ws.send(json.dumps({'id': _id[0], 'method': method, 'params': params or {}}))

    try:
        send('Network.enable')
        send('Page.enable')
        send('Runtime.enable')
        while True:
            try:
                raw = ws.recv()
            except Exception:
                # 超时：继续
                continue
            if not raw:
                continue
            try:
                msg = json.loads(raw)
            except Exception:
                continue
            m = msg.get('method')
            if m == 'Network.requestWillBeSent':
                p = msg.get('params', {})
                req = p.get('request', {})
                rtype = p.get('type')
                if rtype in ('XHR', 'Fetch', 'Document') or True:
                    with lock:
                        captured.append((
                            time.strftime('%H:%M:%S'), tid, req.get('method'),
                            req.get('url', ''), req.get('postData', ''),
                            rtype, None,
                        ))
            elif m == 'Network.responseReceived':
                p = msg.get('params', {})
                resp = p.get('response', {})
                rid = p.get('requestId')
                with lock:
                    captured.append((
                        time.strftime('%H:%M:%S'), tid, 'RESP',
                        resp.get('url', ''), '', p.get('type'),
                        resp.get('status'),
                    ))
    except Exception:
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--timeout', type=int, default=600)
    ap.add_argument('--port', type=int, default=9335)
    args = ap.parse_args()

    exe = find_browser()
    if not exe:
        log('❌ 找不到 Chrome / Edge')
        return 1

    profile = os.path.join(tempfile.gettempdir(), 'swu-xgdt-profile')
    proc = subprocess.Popen([
        exe,
        '--remote-debugging-port=%d' % args.port,
        '--user-data-dir=' + profile,
        '--no-first-run',
        '--no-default-browser-check',
        '--disable-popup-blocking',
        URL,
    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    if not get_json(args.port, '/json/version'):
        log('❌ 无法连接 Chrome 调试端口')
        proc.terminate()
        return 1

    log('')
    log('=' * 62)
    log('  请在刚弹出的浏览器里操作：')
    log('    1. 登录智慧学工平台（统一认证/普通登录都可）')
    log('    2. 进入「查寝打卡」页面')
    log('    3. 打开打卡界面')
    log('  脚本会自动记录所有接口请求（最多 %d 秒）' % args.timeout)
    log('=' * 62)
    log('')

    deadline = time.time() + args.timeout
    last_note = 0
    last_report = 0
    page_urls = {}

    while time.time() < deadline:
        targets = get_json(args.port, '/json', retries=3) or []
        for t in targets:
            if t.get('type') != 'page':
                continue
            tid = t.get('id')
            if tid not in seen_targets and t.get('webSocketDebuggerUrl'):
                seen_targets.add(tid)
                threading.Thread(target=target_worker, args=(args.port, t), daemon=True).start()
            page_urls[tid] = t.get('url', '')

        now = time.time()
        if now - last_note > 15:
            log('  [%s] 当前页面: %s' % (
                time.strftime('%H:%M:%S'),
                ' | '.join(v[:70] for v in list(page_urls.values())[:3])))
            last_note = now

        # 每 8 秒打印新增的 API 请求
        if now - last_report > 8:
            last_report = now
            with lock:
                snapshot = list(captured)
            apis = [x for x in snapshot if any(k in x[3].lower() for k in ('api', 'check', 'cq', 'sign', 'login', 'stu', 'xg'))]
            if apis:
                log('  --- 已捕获 %d 条请求（节选）---' % len(apis))
                for x in apis[-10:]:
                    if x[2] == 'RESP':
                        log('    [%s] %s <- %s' % (x[0], x[6], x[3][:120]))
                    else:
                        log('    [%s] %s %s %s' % (x[0], x[2], x[5], x[3][:120]))
                        if x[4]:
                            log('         body: %s' % x[4][:200])
        time.sleep(2)

    # 保存结果
    out_path = os.path.join(out_dir, 'capture_%s.json' % time.strftime('%Y%m%d_%H%M%S'))
    with lock:
        data = list(captured)
    with open(out_path, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    log('')
    log('✅ 已保存 %d 条请求到 %s' % (len(data), out_path))
    log('   （浏览器窗口可以关掉了）')
    return 0


if __name__ == '__main__':
    sys.exit(main())
