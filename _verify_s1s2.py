"""验证 S1（deadline 硬截止）与 S2（固定 IP 连接）的运行时行为。"""
import json, os, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

os.environ["FANCHOR_LLM_ALLOW_PRIVATE"] = "1"

SSE = (
    "data: "
    + json.dumps({"choices": [{"delta": {"content": '{"ok": true}'}}]})
    + "\n\ndata: [DONE]\n\n"
)

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        self.rfile.read(n) if n else None
        p = SSE.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(p)))
        self.end_headers()
        self.wfile.write(p)

srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()

import sys
sys.path.insert(0, r"D:\GitHub\fanchor")
from server import llm

cfg = llm.LlmSettings(base_url=f"http://127.0.0.1:{port}/v1", api_key="sk-x", model="m", timeout=10.0)
msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]

# S2：固定 IP 连接（guard_redirects=True 启用固定 IP 处理器）
out = llm._request(cfg, msgs, temperature=0.8, json_mode=True, guard_redirects=True)
print("S2 固定 IP 连接返回:", out)

# S1：deadline 已过 -> 抛 llm_timeout
past = time.monotonic() - 1.0
try:
    llm._request(cfg, msgs, temperature=0.8, json_mode=True, guard_redirects=True, deadline=past)
    print("S1 deadline 未触发(异常!)")
except llm.LlmError as e:
    print("S1 deadline 触发:", e.code, "status", e.status)

# S1：正常 deadline（充足）-> 正常返回
future = time.monotonic() + 30
out2 = llm._request(cfg, msgs, temperature=0.8, json_mode=True, guard_redirects=True, deadline=future)
print("S1 充足 deadline 返回:", out2)

srv.shutdown()
print("ALL OK")
