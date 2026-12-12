"""验证 _ensure_service 能否在页面上补齐 net_access_type。"""
import sys, json, tempfile, time
from pathlib import Path

sys.path.insert(0, r"D:\auto_portal_auth")
import auto_portal_auth as app
import portal_cdp as pc

cfg = app.Config.load(r"D:\auto_portal_auth\config.yaml")
url = json.loads(Path(r"D:\auto_portal_auth\data\last_portal.json").read_text(encoding="utf-8"))["url"]

prof = tempfile.mkdtemp(prefix="svc-")
c = pc.CDPClicker(cfg)
c._profile = prof
c._launch(True)
p = c._page
p.navigate(url, timeout=12)

print("等待就绪...")
c._wait_ready(p, 15)

try:
    before = p.evaluate(
        "(function(){var e=document.getElementById('net_access_type');"
        "return e ? (e.value||'(空)') : '(无此元素)';})()", timeout=8)
except Exception as e:
    before = f"<读取失败 {e}>"
print("补齐前 net_access_type =", before)

ok = c._ensure_service(p, url)
print("_ensure_service 返回:", ok)

try:
    after = p.evaluate(
        "(function(){var e=document.getElementById('net_access_type');"
        "return e ? (e.value||'(空)') : '(无此元素)';})()", timeout=8)
except Exception as e:
    after = f"<读取失败 {e}>"
print("补齐后 net_access_type =", after)

c.close()