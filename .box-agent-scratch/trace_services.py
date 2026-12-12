import sys, json
sys.path.insert(0, r"D:\auto_portal_auth")
import portal_cdp as pc
import auto_portal_auth as app

cfg = app.Config.load(r"D:\auto_portal_auth\config.yaml")
url = json.loads(open(r"D:\auto_portal_auth\data\last_portal.json", encoding="utf-8").read())["url"]

# 用 trace 跟踪函数内部变量
def tracer(frame, event, arg):
    if event == "line" and frame.f_code.co_name == "_get_services_via_http":
        loc = frame.f_locals
        keys = [k for k in ("u", "url", "enc", "resp", "text", "info", "blob", "services", "v")]
        brief = {}
        for k in keys:
            if k in loc:
                val = loc[k]
                if isinstance(val, str):
                    brief[k] = val[:60]
                elif isinstance(val, list):
                    brief[k] = f"list[{len(val)}]"
                elif isinstance(val, dict):
                    brief[k] = f"dict[{len(val)}]"
                else:
                    brief[k] = type(val).__name__
        print(f"  L{frame.f_lineno}: {brief}")
    return tracer

sys.settrace(tracer)
result = pc._get_services_via_http(cfg, url)
sys.settrace(None)
print("RESULT =", result)