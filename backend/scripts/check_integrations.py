import json
import os
import urllib.request

base = os.environ["OPENAI_BASE_URL"].rstrip("/")
req = urllib.request.Request(
    base + "/models",
    headers={"Authorization": "Bearer " + os.environ["OPENAI_API_KEY"]},
)
try:
    data = json.load(urllib.request.urlopen(req, timeout=10))
    print("LLM /models OK:", [m["id"] for m in data.get("data", [])][:5])
except Exception as exc:
    print("LLM /models FAILED:", exc)

body = json.dumps(
    {
        "model": os.environ.get("OPENAI_MODEL", ""),
        "messages": [{"role": "user", "content": "回复ok"}],
        "max_tokens": 512,
    }
).encode()
req = urllib.request.Request(
    base + "/chat/completions",
    data=body,
    headers={
        "Authorization": "Bearer " + os.environ["OPENAI_API_KEY"],
        "Content-Type": "application/json",
    },
)
try:
    r = json.load(urllib.request.urlopen(req, timeout=60))
    msg = r["choices"][0]["message"]
    content = msg.get("content") or msg.get("reasoning_content") or ""
    print("LLM chat OK:", repr(content[:50]))
except Exception as exc:
    print("LLM chat FAILED:", exc)

body = json.dumps(
    {
        "app_id": os.environ["FEISHU_APP_ID"],
        "app_secret": os.environ["FEISHU_APP_SECRET"],
    }
).encode()
req = urllib.request.Request(
    "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
    data=body,
    headers={"Content-Type": "application/json"},
)
try:
    r = json.load(urllib.request.urlopen(req, timeout=10))
    print("Feishu auth code:", r.get("code"), "-", r.get("msg"))
except Exception as exc:
    print("Feishu auth FAILED:", exc)
