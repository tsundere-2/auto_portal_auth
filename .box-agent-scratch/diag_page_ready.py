"""用无 cookie 的干净 profile 打开认证页，观察 net_access_type / loginLink 何时就绪。"""
import sys, time, tempfile
sys.path.insert(0, r"D:\auto_portal_auth")
import auto_portal_auth as app
import portal_cdp as pc
import json
from pathlib import Path

cfg = app.Config.load(r"D:\auto_portal_auth\config.yaml")
cache = json.loads(Path(r"D:\auto_portal_auth\data\last_portal.json").read_text(encoding="utf-8"))
url = cache["url"]

# 用空目录做 profile，确保没有登录 cookie
prof = tempfile.mkdtemp(prefix="fresh-")
cfg2 = app.Config(data={
    "app": {"stats_file": "s.json", "state_file": "st.json", "portal_cache_file": "p.json"},
    "stats": {"enabled": False},
    "auth": {"auto_login": {"enabled": True, "username": "25124308", "password": "x"}},
    "browser_automation": {"enabled": True, "engine": "cdp", "headless": True,
                           "profile_dir": prof, "score_threshold": 6.0},
}, path=Path(tempfile.mkdtemp()) / "c.yaml")

c = pc.CDPClicker(cfg2)
c._launch(True)
p = c._page
print("导航到认证页...")
p.navigate(url, timeout=12)

JS = """
(function(){
  var u=document.getElementById('username');
  var pw=document.getElementById('pwd');
  var na=document.getElementById('net_access_type');
  var lk=document.getElementById('loginLink');
  var chk=document.querySelector('input[type=checkbox]');
  return {
    ready: document.readyState,
    title: document.title,
    hasUser: !!u, hasPwd: !!pw,
    svc: na ? (na.value||'') : null,
    hasLogin: !!lk,
    svcOptions: document.querySelectorAll('#serviceContent div, #serviceContent a').length,
    checkbox: !!chk
  };
})()
"""

print(f"{'秒':>4} | readyState | svc值 | loginLink | 账号框 | 服务项数 | title")
print("-" * 78)
for i in range(20):
    try:
        d = p.evaluate(JS, timeout=6)
        print(f"{i:>4} | {str(d.get('ready')):10s} | {str(d.get('svc')):6s} | "
              f"{str(d.get('hasLogin')):9s} | {str(d.get('hasUser')):6s} | "
              f"{d.get('svcOptions'):>8} | {str(d.get('title'))[:22]}")
    except Exception as e:
        print(f"{i:>4} | 读取失败: {e}")
    if i == 8:
        print("  ... 8 秒时主动填入服务名试试 ...")
    time.sleep(1)

print("\n=== 最终状态 ===")
try:
    print("svc =", p.evaluate("(document.getElementById('net_access_type')||{}).value||'(空)'", timeout=8))
except Exception as e:
    print("读取失败:", e)

c.close()