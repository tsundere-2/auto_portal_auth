import sys, json, traceback
sys.path.insert(0, r"D:\auto_portal_auth")
import portal_cdp as pc
import auto_portal_auth as app

cfg = app.Config.load(r"D:\auto_portal_auth\config.yaml")
url = json.loads(open(r"D:\auto_portal_auth\data\last_portal.json", encoding="utf-8").read())["url"]

# 逐段执行函数体的等价代码，每步打印
import requests
from urllib.parse import urlparse, urljoin
import re as _re

print("step1 urljoin")
u = urljoin(url, "InterFace.do?method=getServices")
print("  ", u)

print("step2 js_encode")
query = urlparse(url).query
print("  query 前30:", query[:30])
print("  _js_encode(query) 前40:", pc._js_encode(query)[:40])
enc = pc._js_encode(pc._js_encode(query))
print("  double enc 前40:", enc[:40])

print("step3 post")
sess = requests.Session()
sess.trust_env = False
resp = sess.post(u, data=("queryString=" + enc).encode("utf-8"),
                 headers={"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                          "Referer": url, "X-Requested-With": "XMLHttpRequest"},
                 timeout=(2, 4), allow_redirects=False)
print("  HTTP", resp.status_code, "len", len(resp.content))

print("step4 json")
text = (resp.content or b"").decode("utf-8", "replace")
info = json.loads(text)
print("  dict?", isinstance(info, dict), "keys", list(info.keys())[:3])

print("step5 blob")
blob = " ".join(str(v) for v in info.values() if isinstance(v, str))
print("  len", len(blob), "has net_access_type", "net_access_type" in blob)
i = blob.find("net_access_type")
print("  片段:", repr(blob[i:i+120]))

print("step6 regex")
ms = list(_re.finditer(r"""net_access_type[^>]*?value\s*=\s*["']([^"']+)["']""", blob))
print("  matches", [m.group(1) for m in ms])

print("\n=== 直接调用函数 ===")
print(pc._get_services_via_http(cfg, url))