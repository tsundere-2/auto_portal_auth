"""CDP 版自动点击器：不依赖 msedgedriver，因此永远不会因 Edge 升级而失效。

为什么必须做这件事（实测）：
    Edge 自动更新到 157，而 Selenium 缓存驱动只有 155 ->
    "This version of Microsoft Edge WebDriver only supports 155"，
    浏览器兜底彻底不可用；而需要认证的网络里又下载不了新驱动（没网），
    形成死循环。CDP 是浏览器内置调试协议，不依赖驱动，Edge 升级多少次都照用。

复用 portal_autoclick 里已有的 _JS_COLLECT / _JS_CLICK / score_candidate，
保证"按钮打分"行为和 Selenium 版完全一致。
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional

import cdp_client

LOG = logging.getLogger("portal.cdp")

# 允许借用 portal_autoclick 的 JS 与打分（避免逻辑分叉）
try:
    import portal_autoclick as _ac
    _JS_COLLECT = getattr(_ac, "_JS_COLLECT", "")
    _JS_CLICK = getattr(_ac, "_JS_CLICK", "")
    _score = getattr(_ac, "score_candidate", None)
    _TERMS = getattr(_ac, "TERMS_KEYWORDS", [])
except Exception:                                  # pragma: no cover
    _JS_COLLECT = _JS_CLICK = ""
    _score = None
    _TERMS = []


def find_edge() -> str:
    """找 Edge 可执行文件。"""
    for p in (
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ):
        if Path(p).exists():
            return p
    return ""


def kill_edge_using_profile(profile_dir: str, log=None) -> int:
    """杀掉正在使用指定 user-data-dir 的 Edge 进程。

    为什么必须做（实测 12-10 事故）：
        Edge 对同一 user-data-dir 是**单实例**的。第一次用该 profile 启动后，
        若进程残留（例如守护进程被看门狗重启、但 Edge 没被清理），
        第二次启动时新进程会立刻把请求转交给已有实例然后退出 ——
        新分配的 --remote-debugging-port 永远不会监听，
        表现为 "CDP 调试端口未就绪"，认证彻底失败。

    注意：Windows 11 已移除 wmic，这里用 PowerShell/CIM 查询命令行。
    返回被结束的进程数。
    """
    import os as _os
    import subprocess as _sp
    if not profile_dir:
        return 0
    abs_profile = _os.path.abspath(profile_dir)
    # 安全护栏：绝不清理 Edge 默认用户配置目录（那是用户日常浏览器），
    # 否则会把用户正在用的窗口一起杀掉。
    low = abs_profile.lower().replace("\\", "/")
    for risky in ("appdata/local/microsoft/edge/user data",
                  "appdata/roaming/microsoft/edge"):
        if risky in low:
            if log:
                log.warning("拒绝清理日常 Edge 配置目录（请改用专用 profile）: %s",
                            abs_profile)
            return 0
    target = _os.path.normcase(abs_profile).rstrip("/\\")

    ps = (
        "Get-CimInstance Win32_Process -Filter \"Name='msedge.exe'\" | "
        "Where-Object { $_.CommandLine -and "
        "($_.CommandLine.ToLower().Contains('user-data-dir')) } | "
        "ForEach-Object { $_.ProcessId.ToString() + '|' + $_.CommandLine }"
    )
    try:
        out = _sp.check_output(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            encoding="mbcs", errors="replace", timeout=25,
            creationflags=getattr(_sp, "CREATE_NO_WINDOW", 0))
    except Exception as exc:
        if log:
            log.debug("枚举 Edge 进程失败: %s", exc)
        return 0

    killed = 0
    for line in out.splitlines():
        line = line.strip()
        if "|" not in line:
            continue
        pid_s, _, cmd = line.partition("|")
        if "user-data-dir" not in cmd.lower():
            continue
        if target.lower() not in _os.path.normcase(cmd.lower()):
            continue
        try:
            pid = int(pid_s.strip())
        except ValueError:
            continue
        try:
            _sp.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True,
                    timeout=10, creationflags=getattr(_sp, "CREATE_NO_WINDOW", 0))
            killed += 1
        except Exception:
            pass
    if killed and log:
        log.debug("已清理占用 profile 的 Edge 进程 %d 个", killed)
    return killed


class CDPClicker:
    """用 CDP 驱动 Edge 完成"填账号密码 + 勾条款 + 点连接"。"""

    name = "cdp"

    def __init__(self, cfg, logger: Optional[logging.Logger] = None):
        self.cfg = cfg
        self.log = logger or LOG
        self._proc: Optional[subprocess.Popen] = None
        self._browser: Optional[cdp_client.Browser] = None
        self._page: Optional[cdp_client.Page] = None
        self._profile: Optional[str] = None

    # ---- 生命周期 ---------------------------------------------------------
    @property
    def available(self) -> bool:
        return bool(find_edge())

    def unavailable_reason(self) -> str:
        return "" if self.available else "未找到 Microsoft Edge"

    def _launch(self, headless: bool) -> None:
        exe = find_edge()
        if not exe:
            raise RuntimeError("未找到 Edge")
        port = int(self.cfg.get("browser_automation.cdp_port", 0) or 0)
        if port <= 0:
            # 随机高位端口，避免和 qiandao 之类的工具撞车
            import socket as _s
            s = _s.socket()
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
            s.close()
        self._port = port

        profile = self.cfg.get("browser_automation.profile_dir", "") or ""
        if profile:
            self._profile = str(self.cfg.resolve_path(profile))
        else:
            self._profile = tempfile.mkdtemp(prefix="apa-cdp-")

        args = [
            exe,
            f"--remote-debugging-port={port}",
            f"--user-data-dir={self._profile}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-features=Translate,msEdgeIdentity,EdgeSync",
            "--disable-background-networking",
            "--disable-sync",
            "--no-service-autorun",
            "--disable-component-extensions-with-background-pages",
            "--disable-client-side-phishing-detection",
            "--metrics-recording-only",
        ]
        if headless:
            args.append("--headless=new")
        args.append("about:blank")

        # 关键：同一 user-data-dir 只允许一个 Edge 实例。
        # 若上次残留了占用该 profile 的 Edge，新进程会立刻退出、端口永不监听，
        # 必须先清理（实测 12-10 认证失败就是这么来的）。
        kill_edge_using_profile(self._profile, self.log)

        timeout = float(self.cfg.get("browser_automation.cdp_start_timeout", 20))
        self.log.debug("启动浏览器(CDP): edge headless=%s port=%s", headless, port)
        self._proc = subprocess.Popen(args, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL)
        if not cdp_client.wait_port(port, timeout=timeout):
            # 再清一次并换端口重试：可能是别的进程刚好抢了 profile
            self.log.debug("首次启动端口未就绪，清理后重试一次")
            try:
                self._proc.terminate()
                self._proc.wait(timeout=3)
            except Exception:
                pass
            kill_edge_using_profile(self._profile, self.log)
            import socket as _s
            sock = _s.socket()
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            sock.close()
            self._port = port
            args = [a if not a.startswith("--remote-debugging-port=")
                    else f"--remote-debugging-port={port}" for a in args]
            self._proc = subprocess.Popen(args, stdout=subprocess.DEVNULL,
                                          stderr=subprocess.DEVNULL)
            if not cdp_client.wait_port(port, timeout=timeout):
                raise RuntimeError("CDP 调试端口未就绪（已清理残留 Edge 并重试）")
        self._browser = cdp_client.Browser(port, timeout=15)
        self._page = self._browser.first_page()
        self.log.debug("CDP 已连接: %s", self._browser.browser_version)

    def close(self) -> None:
        try:
            if self._browser:
                self._browser.close()
        except Exception:
            pass
        try:
            if self._proc:
                self._proc.terminate()
                self._proc.wait(timeout=5)
        except Exception:
            try:
                self._proc.kill()
            except Exception:
                pass
        self._browser = self._page = self._proc = None

    # ---- 主流程 -----------------------------------------------------------
    def click(self, portal_url: str, verify: Optional[Callable[[], bool]] = None,
              headless: Optional[bool] = None, keep_open: bool = False) -> Dict[str, Any]:
        started = time.time()
        res: Dict[str, Any] = {"success": False, "clicked": False, "clicked_text": "",
                               "score": 0.0, "attempts": 0, "headless": True,
                               "error": "", "elapsed": 0.0}
        if headless is None:
            mode = str(self.cfg.get("browser_automation.headless", "auto")).lower()
            modes = [True, False] if mode == "auto" else [mode in ("true", "1", "yes")]
        else:
            modes = [bool(headless)]

        self._current_url = portal_url
        for hl in modes:
            res["headless"] = hl
            try:
                self.close()
                self._launch(hl)
                page = self._page
                page.navigate(portal_url, timeout=float(
                    self.cfg.get("browser_automation.page_load_timeout", 20)))
                self._wait_ready(page)
                # 关键：先确保服务名有值，否则提交必被网关拒绝
                self._ensure_service(page, portal_url)
                self._fill_credentials(page)

                ok = self._click_once(page, res)
                res["attempts"] += 1
                if ok:
                    # 等认证生效并校验
                    if self._wait_verified(page, verify):
                        res["success"] = True
                        res["elapsed"] = time.time() - started
                        return res
            except Exception as exc:
                res["error"] = f"{type(exc).__name__}: {exc}"
                # 常见：某些 Portal 页会让渲染进程无响应（evaluate 超时），
                # 此时立刻放弃本轮，交给上层回退 Selenium 或打开浏览器。
                self.log.debug("CDP 尝试失败(headless=%s): %s", hl, exc)
                if "超时" in str(exc):
                    res["hint"] = "页面渲染进程无响应，建议回退 Selenium"
                    break

        if not keep_open:
            self.close()
        res["elapsed"] = time.time() - started
        # 兜底：至少把认证页打开让用户能手动点
        return res

    def _wait_ready(self, page, timeout: float = 12.0) -> None:
        """等登录表单**真正可用**，而不只是 DOM 就绪。

        为什么不能只看 readyState（实测 12-12 失败根因）：
            锐捷页面的账号框/登录按钮是静态的，但隐藏域 net_access_type
            （服务名）是页面加载后由 JS 调 getServices 异步填进去的。
            只看 readyState=interactive 就动手，服务名还是空 ——
            提交时网关判"服务不能为空"，点了也没用，然后误判失败、重试、弹窗。

        另外要区分两种页面：
          * 登录页：有 #loginLink / #net_access_type，需要填表点击
          * 已在线页（标题常为"登录成功"）：没有这些元素，不该点击
        """
        deadline = time.time() + timeout
        last = ""
        while time.time() < deadline:
            try:
                info = page.evaluate("""
                (function(){
                  var lk=document.getElementById('loginLink');
                  var na=document.getElementById('net_access_type');
                  var u=document.getElementById('username');
                  return {
                    ready: document.readyState,
                    body: !!document.body,
                    login: !!lk,
                    user: !!u,
                    svc: na ? (na.value||'') : null,
                    title: document.title || ''
                  };
                })()
                """, timeout=6)
            except Exception:
                time.sleep(0.3)
                continue

            last = f"ready={info.get('ready')} login={info.get('login')} svc={info.get('svc')!r}"
            if not info.get("body"):
                time.sleep(0.3)
                continue
            # 已在线页：不再等
            if not info.get("login") and "成功" in str(info.get("title") or ""):
                self.log.debug("页面显示已在线（%s），跳过填表", info.get("title"))
                return
            # 登录页：要求账号框 + 登录按钮都在，且服务名已填（或元素根本不存在）
            if info.get("login") and info.get("user"):
                if info.get("svc"):
                    return
                # 服务名还是空：可能 getServices 还没回来，继续等
                time.sleep(0.4)
                continue
            time.sleep(0.3)
        self.log.debug("登录表单就绪等待结束（%s），继续尝试", last)

    def _ensure_service(self, page, portal_url: str) -> bool:
        """确保 net_access_type（服务名）有值，为空就主动从 getServices 取。

        锐捷提交时服务名为空会被网关直接拒绝（"ePortal上有多个服务,
        服务不能为空"），这是点击无效的常见原因。
        """
        try:
            has = page.evaluate(
                "(function(){var e=document.getElementById('net_access_type');"
                "return e ? (e.value||'') : null;})()", timeout=6)
        except Exception:
            return False
        if has is None:
            return False            # 页面上没有这个字段（不是登录页）
        if has:
            return True

        services = []
        try:
            trig = _get_services_via_http(self.cfg, portal_url)
            services = trig
        except Exception as exc:
            self.log.debug("获取服务列表失败: %s", exc)
        if not services:
            return False
        value = str(services[0].get("value") or "")
        if not value:
            return False
        try:
            page.evaluate("""
            (function(v){
              var e=document.getElementById('net_access_type');
              if(!e) return false;
              e.value=v;
              e.dispatchEvent(new Event('change',{bubbles:true}));
              return true;
            })(%s)
            """ % _json_str(value), timeout=6)
            self.log.info("已补齐服务名 net_access_type=%s（CDP）", value)
            return True
        except Exception as exc:
            self.log.debug("写入服务名失败: %s", exc)
            return False

    def _fill_credentials(self, page) -> int:
        """填账号密码（与 Selenium 版同语义：只填空的、可见的）。"""
        al = self.cfg.get("auth.auto_login") or {}
        user = str(al.get("username") or "")
        pwd = str(al.get("password") or "")
        if not (user and pwd):
            return 0
        js = """
        (function(u,p){
          var n=0;
          function vis(e){if(!e)return false;var r=e.getBoundingClientRect();
            var s=getComputedStyle(e);return r.width>0&&r.height>0&&s.visibility!=='hidden'&&s.display!=='none';}
          var pw=document.querySelector('input[type=password]');
          if(pw&&vis(pw)){pw.value=p;pw.dispatchEvent(new Event('input',{bubbles:true}));
            pw.dispatchEvent(new Event('change',{bubbles:true}));n++;}
          var cands=document.querySelectorAll('input[type=text],input:not([type])');
          for(var i=0;i<cands.length;i++){var e=cands[i];
            if(!vis(e))continue;
            var hint=((e.id||'')+(e.name||'')+(e.placeholder||'')).toLowerCase();
            if(/user|name|account|zhanghao|学号|账号|用户/.test(hint)||cands.length===1){
              e.value=u;e.dispatchEvent(new Event('input',{bubbles:true}));
              e.dispatchEvent(new Event('change',{bubbles:true}));n++;break;}
          }
          return n;
        })(%s,%s)
        """ % (_json_str(user), _json_str(pwd))
        try:
            n = page.evaluate(js) or 0
            if n:
                self.log.info("已填写登录账号「%s」和密码（CDP）", user)
            else:
                # 不是登录页（例如"登录成功"页），没有可填字段，属正常
                self.log.debug("CDP 未找到可填写的账号/密码框（可能已在网）")
            return int(n)
        except Exception as exc:
            # 页面结构差异会让内联 JS 抛异常；不能让它中断整个流程
            self.log.debug("CDP 填表失败: %s", exc)
            return 0

    def _click_once(self, page, res: Dict[str, Any]) -> bool:
        """复用 portal_autoclick 的采集 + 打分，选出最可信的按钮并点击。"""
        try:
            # _JS_COLLECT 的签名是 (function(extraSel){...})，必须传参调用，
            # 否则整个函数不会被求值（返回 undefined），候选永远是 0 个。
            extra = str((self.cfg.get("browser_automation.extra_selectors") or ""))
            cands = page.evaluate(_adapt_selenium_js(_JS_COLLECT, extra)) or []
        except Exception as exc:
            self.log.debug("CDP 采集按钮失败: %s", exc)
            return False
        if not isinstance(cands, list) or not cands:
            return False

        # 勾选条款
        self._tick_terms(page)
        # 兜底：有些页面点击前才填充服务名，这里再确认一次
        try:
            self._ensure_service(page, getattr(self, "_current_url", "") or "")
        except Exception:
            pass

        # score_candidate 期望 dict{文本: 权重}；配置里给的是 list，需要转成 dict，
        # 并与内置的 DEFAULT_BUTTON_TEXTS 合并（否则打分恒为 0）。
        texts = dict(getattr(_ac, "DEFAULT_BUTTON_TEXTS", {}) or {})
        configured = self.cfg.get("browser_automation.button_texts") or []
        if isinstance(configured, dict):
            texts.update({str(k): float(v) for k, v in configured.items()})
        else:
            for t in configured:
                texts.setdefault(str(t), 8.0)
        deny = list(getattr(_ac, "DEFAULT_DENY_TEXTS", []) or [])
        deny += [str(x) for x in (self.cfg.get("browser_automation.deny_texts") or [])]
        threshold = float(self.cfg.get("browser_automation.score_threshold", 6.0))

        best, best_score = None, 0.0
        if _score:
            for i, c in enumerate(cands):
                try:
                    s = _score(dict(c), texts, deny)
                except Exception:
                    continue
                if s > best_score:
                    best, best_score = (i, c), s
        if best is None or best_score < threshold:
            self.log.debug("CDP 未找到可信按钮（最高 %.1f < %.1f）", best_score, threshold)
            return False

        idx, cand = best
        res["clicked_text"] = (cand.get("text") or "").strip()[:60] or f"<{cand.get('tag')}>"
        res["score"] = best_score
        # _JS_COLLECT/_JS_CLICK 都是 "return (function(){...})" 形式，
        # 在 CDP 里要包成 IIFE 表达式才能直接求值。
        state = None
        try:
            state = page.evaluate(_adapt_selenium_js(_JS_CLICK, idx))
        except Exception as exc:
            self.log.debug("CDP 点击求值失败: %s", exc)
            return False
        if not state or state in ("missing", "failed"):
            self.log.debug("CDP 点击未生效: %s", state)
            return False
        res["clicked"] = True
        self.log.info("已点击认证按钮: 「%s」 (score=%.1f, CDP)", res["clicked_text"], best_score)
        time.sleep(float(self.cfg.get("browser_automation.click_delay", 0.8)))
        return True

    def _tick_terms(self, page) -> None:
        """勾选"同意条款"类复选框。

        注意：不能沿用"采集列表的下标"——那个列表里混了 a/div/form 等元素，
        下标对不上复选框集合。这里在页面里一次性做"查+判+点"，
        避免任何跨调用下标错位。
        """
        if self.cfg.get("browser_automation.skip_terms_checkbox", False):
            return
        kw = list(_TERMS) + [str(x) for x in
                             (self.cfg.get("browser_automation.checkbox_texts") or [])]
        if not kw:
            return
        try:
            n = page.evaluate("""
            (function(kw){
              var els=document.querySelectorAll('input[type=checkbox],[role=checkbox]');
              var n=0;
              for(var i=0;i<els.length;i++){
                var e=els[i];
                if(e.checked) continue;
                var t=((e.parentElement?e.parentElement.innerText:'')||'').toLowerCase();
                var hit=false;
                for(var k=0;k<kw.length;k++){ if(kw[k]&&t.indexOf(String(kw[k]).toLowerCase())>=0){hit=true;break;} }
                if(!hit) continue;
                try{ e.scrollIntoView({block:'center'}); }catch(_){}
                try{ e.click(); }catch(_){}
                if(!e.checked){ try{ e.checked=true;
                  e.dispatchEvent(new Event('change',{bubbles:true})); }catch(_){} }
                n++;
              }
              return n;
            })(%s)
            """ % _json_str(kw))
            if n:
                self.log.info("已勾选 %d 个条款复选框（CDP）", int(n))
        except Exception as exc:
            self.log.debug("CDP 勾选条款失败: %s", exc)

    def _wait_verified(self, page, verify: Optional[Callable[[], bool]],
                       timeout: Optional[float] = None) -> bool:
        """等认证生效。

        轮询间隔取 0.6 秒而不是 1 秒：网关判据（getOnlineUserInfo）通常
        几十毫秒就能返回，点击后往往 1~2 秒内就能确认，
        没必要按秒慢慢等（实测 12-11 之前固定等 15 秒才判失败）。
        """
        if timeout is None:
            timeout = float(self.cfg.get(
                "browser_automation.verify_timeout", 20.0))
        deadline = time.time() + timeout
        while time.time() < deadline:
            if verify:
                try:
                    if verify():
                        return True
                except Exception:
                    pass
            time.sleep(0.6)
        return False


def _adapt_selenium_js(js: str, *args) -> str:
    """把 Selenium 风格的 JS 改成 CDP 可直接求值的表达式。

    portal_autoclick 里的 _JS_COLLECT / _JS_CLICK 都是这种写法：

        return (function (extraSel) { ... })(arguments[0]);

    `arguments` 只存在于 Selenium execute_script 的参数注入机制里，
    在 CDP 的 Runtime.evaluate 中是未定义的。这里把结尾的
    `(arguments[0])` / `(arguments[0],arguments[1])` 换成实参字面量。
    """
    text = js.strip()
    if text.startswith("return "):
        text = text[len("return "):]
    text = text.rstrip()
    if text.endswith(";"):
        text = text[:-1]
    # 替换结尾的实参列表
    import re as _re
    m = _re.search(r"\(\s*arguments\[0\].*\)\s*$", text)
    literal = "(" + ",".join(_json_str(a) for a in args) + ")"
    if m:
        text = text[:m.start()] + literal
    elif "arguments[" in text:
        # 兜底：把 arguments[0] 直接替换掉
        for i, a in enumerate(args):
            text = text.replace(f"arguments[{i}]", _json_str(a))
    return text


def _get_services_via_http(cfg, portal_url: str) -> list:
    """直接调 InterFace.do?method=getServices 拿服务列表。

    CDP 里页面 JS 还没跑完时 net_access_type 是空的，这里用 HTTP 补一次，
    不依赖页面脚本（IP 直连，也不需要 DNS）。
    """
    try:
        import requests
        from urllib.parse import urlparse, urljoin
    except Exception:
        return []
    url = urljoin(portal_url, "InterFace.do?method=getServices")
    query = urlparse(portal_url).query
    enc = _js_encode(_js_encode(query))
    sess = requests.Session()
    sess.trust_env = False
    try:
        resp = sess.post(url, data=("queryString=" + enc).encode("utf-8"),
                         headers={
                             "Content-Type":
                                 "application/x-www-form-urlencoded; charset=UTF-8",
                             "Referer": portal_url,
                             "X-Requested-With": "XMLHttpRequest",
                         }, timeout=(2, 4), allow_redirects=False)
        text = (resp.content or b"").decode("utf-8", "replace")
        info = json.loads(text)
    except Exception as exc:
        LOG.debug("getServices 请求/解析失败: %s (HTTP %s)", exc,
                  getattr(locals().get("resp"), "status_code", "?"))
        return []
    if not isinstance(info, dict):
        return []
    blob = " ".join(str(v) for v in info.values() if isinstance(v, str))
    services, seen = [], set()
    import re as _re
    for m in _re.finditer(r"""net_access_type[^>]*?value\s*=\s*["']([^"']+)["']""", blob):
        v = m.group(1).strip()
        if v and v not in seen:
            seen.add(v)
            services.append({"value": v})
    for m in _re.finditer(r"""selectService\(\s*["']([^"']+)["']""", blob):
        v = m.group(1).strip()
        if v and v not in seen:
            seen.add(v)
            services.append({"value": v})
    return services


def _js_encode(text: str) -> str:
    """与 auto_portal_auth._js_encode 同语义（避免循环导入）。"""
    try:
        from auto_portal_auth import _js_encode as _enc
        return _enc(text)
    except Exception:
        from urllib.parse import quote
        return quote(str(text), safe="")


def _json_str(v: str) -> str:
    import json
    return json.dumps(v, ensure_ascii=False)
