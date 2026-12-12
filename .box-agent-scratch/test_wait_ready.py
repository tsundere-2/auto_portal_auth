"""验证 _wait_ready 会等待 net_access_type 被 JS 异步填充。

模拟锐捷真实行为：静态 HTML 里服务名是空的，1.5 秒后才由 JS 填入。
修复前：interactive 就返回 -> 服务名空 -> 提交失败
修复后：等到服务名有值才返回
"""
import sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
sys.path.insert(0, r"D:\auto_portal_auth")
import auto_portal_auth as app
import portal_cdp as pc

PAGE = """<!DOCTYPE html><html><head><meta charset="utf-8"><title>上网认证</title></head>
<body>
<form id="loginForm">
  <input type="text" id="username">
  <input type="password" id="pwd">
  <!-- 静态里是空值，模拟锐捷由 JS 填充 -->
  <input type="hidden" id="net_access_type" value="">
  <a id="loginLink" href="javascript:void(0)" onclick="doLogin()"><div style="width:100px;height:30px"></div></a>
</form>
<script>
window.__svcFilled = false;
setTimeout(function(){
  document.getElementById('net_access_type').value = 'shu';
  window.__svcFilled = true;
}, 1500);
function doLogin(){ document.title = 'CLICKED'; }
</script></body></html>"""


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        b = PAGE.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)


srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
url = f"http://127.0.0.1:{srv.server_address[1]}/eportal/index.jsp"

cfg = app.Config.load(r"D:\auto_portal_auth\config.yaml")
c = pc.CDPClicker(cfg)
c._launch(True)
p = c._page
p.navigate(url, timeout=10)

t0 = time.time()
c._wait_ready(p, 12)
elapsed = time.time() - t0
svc = p.evaluate("(document.getElementById('net_access_type')||{}).value||'(空)'", timeout=8)
filled = p.evaluate("window.__svcFilled", timeout=8)
print(f"_wait_ready 耗时 = {elapsed:.1f}s")
print(f"net_access_type  = {svc!r}")
print(f"JS 已填充标记     = {filled}")
print("判定:", "✅ 正确等待到服务名就绪" if svc == "shu" else "❌ 未等到服务名")
c.close()
srv.shutdown()