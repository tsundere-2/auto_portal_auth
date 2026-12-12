"""诊断：CDP 填表+点击后，锐捷认证页到底给了什么反馈。"""
import sys, time, tempfile, logging, json
from pathlib import Path

sys.path.insert(0, r"D:\auto_portal_auth")
logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")

import auto_portal_auth as app
import portal_cdp as pc

cfg = app.Config.load(r"D:\auto_portal_auth\config.yaml")
cache = json.loads(Path(r"D:\auto_portal_auth\data\last_portal.json").read_text(encoding="utf-8"))
url = cache["url"]
print("认证页:", url.split("?")[0])
print("缓存IP:", cache.get("ip"))

c = pc.CDPClicker(cfg)
c._launch(True)
p = c._page
p.navigate(url, timeout=12)
c._wait_ready(p, 15)

print("\n=== 1. 页面结构 ===")
for k, js in [
    ("username 存在", "!!document.getElementById('username')"),
    ("pwd 存在", "!!document.getElementById('pwd')"),
    ("net_access_type 存在", "!!document.getElementById('net_access_type')"),
    ("net_access_type 值", "(document.getElementById('net_access_type')||{}).value||'(空)'"),
    ("loginLink 存在", "!!document.getElementById('loginLink')"),
    ("验证码区域", "!!document.getElementById('validCodeUrl')||!!document.querySelector(\"img[id*=valid],img[src*=validcode]\")"),
]:
    try:
        print(f"  {k:22s} = {p.evaluate(js, timeout=8)}")
    except Exception as e:
        print(f"  {k:22s} = <读取失败 {e}>")

print("\n=== 2. 填表 ===")
n = c._fill_credentials(p)
print("  填充字段数:", n)
try:
    print("  username 实际值 =", p.evaluate("document.getElementById('username').value", timeout=8))
    print("  pwd 长度       =", p.evaluate("(document.getElementById('pwd').value||'').length", timeout=8))
except Exception as e:
    print("  读取失败:", e)

print("\n=== 3. 勾选条款 ===")
c._tick_terms(p)
try:
    print("  已勾选复选框数 =", p.evaluate(
        "Array.from(document.querySelectorAll('input[type=checkbox]')).filter(e=>e.checked).length",
        timeout=8))
except Exception as e:
    print("  读取失败:", e)

print("\n=== 4. 点击前的候选按钮 ===")
try:
    cands = p.evaluate(pc._adapt_selenium_js(pc._JS_COLLECT, ""), timeout=10) or []
    for x in cands[:8]:
        print(f"   {x.get('tag'):8s} score候选 text={(x.get('text') or '')[:20]!r:24s} id={x.get('id')}")
except Exception as e:
    print("  采集失败:", e)

print("\n=== 5. 点击 ===")
res = {}
ok = c._click_once(p, res)
print("  点击返回:", ok, " 文案:", res.get("clicked_text"), " 分数:", res.get("score"))

print("\n=== 6. 点击后页面反馈（关键）===")
for i in range(6):
    time.sleep(2)
    try:
        tip = p.evaluate("""
        (function(){
          var ids=['errorInfo_center','error_span_content','errorMsg','error_msg','message'];
          for(var i=0;i<ids.length;i++){var e=document.getElementById(ids[i]);
            if(e){var t=(e.innerText||'').trim(); if(t) return ids[i]+': '+t.slice(0,100);}}
          var body=(document.body.innerText||'');
          var kw=['密码错误','用户名','服务','验证码','已在线','认证成功','失败','错误'];
          for(var k=0;k<kw.length;k++){var idx=body.indexOf(kw[k]);
            if(idx>=0) return 'body含「'+kw[k]+'」: '+body.slice(Math.max(0,idx-30),idx+60).replace(/\\s+/g,' ');}
          return '(无提示)';
        })()
        """, timeout=8)
        title = p.evaluate("document.title", timeout=5)
        print(f"  [{i*2+2}s] title={title!r} 提示={tip}")
    except Exception as e:
        print(f"  [{i*2+2}s] 读取失败: {e}")

print("\n=== 7. 网关视角 ===")
try:
    print("  ruijie_online_confirmed =", c and app.AuthTrigger(cfg, app.NetworkChecker(cfg)).ruijie_online_confirmed(url))
except Exception as e:
    print("  失败:", e)

c.close()
