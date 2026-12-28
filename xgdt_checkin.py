# -*- coding: utf-8 -*-
"""西南大学 学工平台 查寝打卡（swmcqdkappswu）。

流程：
    1. 用账号密码走 uaaap/idm 统一认证，拿到 ehallxgdt 的 CAS ticket
    2. 启动有头 Chrome，打开 ticket URL → 自动登录学工平台
    3. 打开查寝打卡页面，在页面上下文里调用接口：
         - getKqInfo.do  → 今日任务/地点/是否已打卡
         - addKqInfo.do  → 提交打卡
    4. 复查确认打卡成功

为什么必须用浏览器：
    学工平台有瑞数 WAF（412），Python 直接请求会被拦；连 cookie + token 重放
    也返回 400。只有在真实浏览器里（页面上下文）请求才能通过。

返回码：0 未到时间 / 1 打卡成功 / 2 今日已打卡 / 3 登录失败 / 4 网络或浏览器错误 / 6 会话失效
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

import requests
from websocket import create_connection

from get_info import _solve_captcha
from des import strEnc

UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36')

SERVICE = 'https://ehallxgdt.swu.edu.cn/xsfwdt/sys/xggzptapp/index.do'
APP_BASE = 'https://ehallxgdt.swu.edu.cn/xsfwdt/sys/swmcqdkappswu'
JRQD_URL = APP_BASE + '/*default/index.do#/jrqd'
API_BASE = '/xsfwdt/sys/swmcqdkappswu'

CHROME_CANDIDATES = [
    r'C:\Program Files\Google\Chrome\Application\chrome.exe',
    r'C:\Program Files (x86)\Google\Chrome\Application\chrome.exe',
    '/usr/bin/google-chrome', '/usr/bin/google-chrome-stable',
    '/opt/google/chrome/google-chrome', '/opt/google/chrome/chrome',
    '/usr/bin/chromium', '/usr/bin/chromium-browser',
]


def find_chrome():
    env = os.environ.get('CHROME_PATH')
    if env and os.path.exists(env):
        return env
    for p in CHROME_CANDIDATES:
        if os.path.exists(p):
            return p
    return None


# ── 1) uaaap CAS 登录，拿 ehallxgdt 的 ticket ──────────────────────
def cas_ticket(username, password, timeout=20):
    """返回带 ticket 的回调 URL（打开即登录学工平台）。失败抛异常。"""
    s = requests.Session()
    s.headers.update({'User-Agent': UA})
    s.trust_env = False

    url = ('https://uaaap.swu.edu.cn/cas/login?service='
           + urllib.parse.quote(SERVICE, safe='') + '&federalEnable=true')
    r = s.get(url, allow_redirects=False, timeout=timeout)
    if r.status_code != 302:
        raise RuntimeError('uaaap 未返回 302: %s' % r.status_code)
    r2 = s.get(r.headers['Location'], allow_redirects=True, timeout=timeout)

    m_goto = re.search(r'name="goto"[^>]*value="([^"]+)"', r2.text)
    m_sunq = re.search(r'name="SunQueryParamsString"[^>]*value="([^"]+)"', r2.text)
    m_rnd = re.search(r'id="random"[^>]*value="([^"]+)"', r2.text)
    if not (m_goto and m_sunq and m_rnd):
        raise RuntimeError('未到达 idm 登录页（可能登录链又变了）')

    code = _solve_captcha(s, 'https://idm.swu.edu.cn', timeout)
    data = {
        'IDToken1': strEnc(username, m_rnd.group(1), '', ''),
        'IDToken2': strEnc(password, m_rnd.group(1), '', ''),
        'IDToken3': '',
        'goto': m_goto.group(1),
        'gotoOnFail': '',
        'SunQueryParamsString': m_sunq.group(1),
        'encoded': 'true',
        'validateCode': code,
        'gx_charset': 'UTF-8',
    }
    r3 = s.post('https://idm.swu.edu.cn/am/UI/Login', data=data,
                allow_redirects=False, timeout=timeout)
    if r3.status_code != 302:
        raise RuntimeError('账号密码登录失败（HTTP %s）' % r3.status_code)

    url = r3.headers.get('Location', '')
    for _ in range(12):
        if not url:
            break
        rr = s.get(url, allow_redirects=False, timeout=timeout)
        loc = rr.headers.get('Location', '')
        if 'ticket=' in loc:
            return loc
        if rr.status_code in (301, 302, 307, 308) and loc:
            url = loc if loc.startswith('http') else urllib.parse.urljoin(url, loc)
        else:
            break
    raise RuntimeError('登录成功但拿不到 ticket')


# ── 2) 浏览器（CDP） ────────────────────────────────────────────────
class Browser:
    def __init__(self, url, port=9345, headless=False, timeout=30):
        self.port = port
        self.headless = headless
        self.timeout = timeout
        self.profile = tempfile.mkdtemp(prefix='swu-xgdt-')
        self.proc = None
        self.ws = None
        self._mid = 0
        self._start(url)

    def _start(self, url):
        exe = find_chrome()
        if not exe:
            raise RuntimeError('找不到 Chrome / Chromium')
        args = [
            exe, '--no-first-run', '--no-default-browser-check',
            '--disable-popup-blocking', '--window-size=1280,900',
            '--remote-debugging-port=%d' % self.port,
            '--user-data-dir=' + self.profile, url,
        ]
        if self.headless:
            args.insert(1, '--headless=new')
        self.proc = subprocess.Popen(args, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL)
        targets = self._get_json('/json')
        if not targets:
            raise RuntimeError('Chrome 调试端口未就绪')
        page = next((t for t in targets if t.get('type') == 'page'), None)
        if not page:
            raise RuntimeError('没有页面目标')
        self.ws = create_connection(page['webSocketDebuggerUrl'], timeout=10)
        self.ws.settimeout(0.5)

    def _get_json(self, path, retries=60):
        for _ in range(retries):
            try:
                with urllib.request.urlopen(
                        'http://127.0.0.1:%d%s' % (self.port, path), timeout=2) as r:
                    return json.loads(r.read().decode('utf-8'))
            except Exception:
                time.sleep(0.5)
        return None

    def eval(self, expr, await_promise=True, timeout=30):
        self._mid += 1
        mid = self._mid
        self.ws.send(json.dumps({
            'id': mid, 'method': 'Runtime.evaluate',
            'params': {'expression': expr, 'returnByValue': True,
                       'awaitPromise': await_promise},
        }))
        t0 = time.time()
        while time.time() - t0 < timeout:
            try:
                m = json.loads(self.ws.recv())
            except Exception:
                continue
            if m.get('id') == mid:
                r = m.get('result', {})
                if 'exceptionDetails' in r:
                    raise RuntimeError('JS 异常: ' + str(r['exceptionDetails'].get('text')))
                return r.get('result', {}).get('value')
        raise TimeoutError('页面脚本超时')

    def navigate(self, url):
        self._mid += 1
        self.ws.send(json.dumps({'id': self._mid, 'method': 'Page.navigate',
                                 'params': {'url': url}}))

    def wait_title(self, title, timeout=30):
        t0 = time.time()
        while time.time() - t0 < timeout:
            try:
                if (self.eval('document.title') or '').strip() == title:
                    return True
            except Exception:
                pass
            time.sleep(0.5)
        return False

    def close(self):
        for x in (self.ws,):
            try:
                if x:
                    x.close()
            except Exception:
                pass
        try:
            if self.proc:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=5)
                except Exception:
                    self.proc.kill()
        except Exception:
            pass
        try:
            shutil.rmtree(self.profile, ignore_errors=True)
        except Exception:
            pass


# ── 3) 页面内接口调用 ──────────────────────────────────────────────
def _xhr(js_url, body, timeout=20):
    """在页面上下文里发 XHR（会带上 cookie，并通过 WAF 的 JS）。返回解析后的 JSON。"""
    expr = """new Promise(function(resolve){
      var x = new XMLHttpRequest();
      x.open('POST', %s);
      x.setRequestHeader('Content-Type','application/x-www-form-urlencoded;charset=UTF-8');
      x.timeout = 15000;
      x.onload = function(){ resolve('OK:' + x.status + ':' + x.responseText) };
      x.onerror = function(){ resolve('ERR') };
      x.ontimeout = function(){ resolve('TIMEOUT') };
      x.send('data=' + encodeURIComponent(%s));
    })""" % (json.dumps(js_url), json.dumps(body))
    raw = None
    # 通过 Browser 实例注入（在外层包装）
    return expr, raw


def get_kq_info(browser):
    expr, _ = _xhr(API_BASE + '/MobileJrqdController/getKqInfo.do', {})
    raw = browser.eval(expr, timeout=25)
    return _parse_xhr(raw)


def add_kq_info(browser, dddm, qddz, jdzb, wdzb):
    body = {'DDDM': dddm, 'QDDZ': qddz, 'JDZB': jdzb, 'WDZB': wdzb}
    expr, _ = _xhr(API_BASE + '/MobileJrqdController/addKqInfo.do', body)
    raw = browser.eval(expr, timeout=25)
    return _parse_xhr(raw)


def _parse_xhr(raw):
    if not isinstance(raw, str):
        return {'ok': False, 'msg': '无响应'}
    if raw == 'ERR':
        return {'ok': False, 'msg': '网络错误'}
    if raw == 'TIMEOUT':
        return {'ok': False, 'msg': '请求超时'}
    if raw.startswith('OK:'):
        try:
            status, text = raw[3:].split(':', 1)
            j = json.loads(text)
            return {'ok': j.get('code') in ('0', 0, '200', 200), 'msg': j.get('msg', ''),
                    'data': j.get('data'), 'http': status}
        except Exception as exc:
            return {'ok': False, 'msg': '响应解析失败: %s' % exc, 'raw': raw[:300]}
    return {'ok': False, 'msg': '未知响应', 'raw': raw[:200]}


# ── 4) 主流程 ───────────────────────────────────────────────────────
def check_in_xgdt(username, password, headless=False, timeout=30):
    """学工平台查寝打卡。返回 (code, message, data)。"""
    # 1) CAS ticket
    try:
        ticket_url = cas_ticket(username, password, timeout=timeout)
    except Exception as exc:
        return 3, '登录失败：%s' % exc, None

    browser = None
    try:
        # 2) 浏览器打开 ticket → 自动登录
        browser = Browser(ticket_url, port=_free_port(), headless=headless,
                          timeout=timeout)
        if not browser.wait_title('学工平台', timeout=30):
            try:
                cur = browser.eval('location.href') or ''
            except Exception:
                cur = ''
            return 6, '打开学工平台超时（当前页：%s）' % cur[:80], None

        # 3) 打开查寝打卡页
        browser.navigate(JRQD_URL)
        if not browser.wait_title('今日打卡', timeout=30):
            try:
                cur = browser.eval('location.href') or ''
            except Exception:
                cur = ''
            return 4, '打开查寝页失败（当前页：%s）' % cur[:80], None
        time.sleep(1.5)

        # 4) 查今日状态
        info = get_kq_info(browser)
        if not info.get('ok'):
            return 4, '查询查寝状态失败：%s' % info.get('msg'), None
        data = info.get('data') or {}
        qd_info = data.get('QD_INFO') or {}
        config = data.get('CONFIG_INFO') or {}
        dd_list = data.get('DD_LIST') or []

        if str(qd_info.get('HAS_QD', '')) == '1':
            return 2, '今日已打卡（%s，%s）' % (
                qd_info.get('DKSJ', ''), qd_info.get('QDDZ', '')), data
        if str(config.get('IN_TIME', '')) != '1':
            return 0, '当前不在打卡时间段（%s-%s）' % (
                config.get('DKKSSJ', '?'), config.get('DKJSSJ', '?')), data
        if not dd_list:
            return 4, '没有可用的打卡地点', data

        place = dd_list[0]
        dddm = place.get('DDDM', '')
        qddz = place.get('QDDD', '')
        jdzb = place.get('JDZB', '')
        wdzb = place.get('WDZB', '')
        if not (dddm and jdzb and wdzb):
            return 4, '打卡地点信息不完整', data

        # 5) 提交打卡
        res = add_kq_info(browser, dddm, qddz, jdzb, wdzb)
        if not res.get('ok'):
            return 4, '提交打卡失败：%s' % res.get('msg'), data

        # 6) 复查
        info2 = get_kq_info(browser)
        data2 = (info2.get('data') or {}) if info2.get('ok') else {}
        if str(((data2.get('QD_INFO') or {}).get('HAS_QD', ''))) == '1':
            return 1, '打卡成功（%s，%s）' % (
                (data2.get('QD_INFO') or {}).get('DKSJ', ''),
                (data2.get('QD_INFO') or {}).get('QDDZ', '')), data2
        return 4, '提交后未查到打卡记录，请手动确认', data2
    except Exception as exc:
        return 4, '浏览器流程异常：%s: %s' % (type(exc).__name__, exc), None
    finally:
        if browser:
            browser.close()


def _free_port(start=9345):
    """找一个可用的本地调试端口。"""
    import socket
    for port in range(start, start + 50):
        try:
            s = socket.socket()
            s.bind(('127.0.0.1', port))
            s.close()
            return port
        except OSError:
            continue
    return start


if __name__ == '__main__':
    user = os.getenv('SWU_USERNAME', '').strip()
    pwd = os.getenv('SWU_PASSWORD', '').strip()
    if not user or not pwd:
        print('缺少账号密码，请设置 SWU_USERNAME / SWU_PASSWORD')
        raise SystemExit(1)
    print('开始执行学工平台查寝打卡...')
    code, msg, _data = check_in_xgdt(user, pwd)
    print('返回码: %s' % code)
    print(msg)
    if code not in (0, 1, 2):
        raise SystemExit(1)
