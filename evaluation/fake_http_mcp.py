"""Minimal fake streamable-HTTP MCP server for offline tests."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def tools_listing():
    # 'count' carries the nullable marker shape: anyOf of exactly
    # [X, {"type":"null"}] — discovery must collapse it to X
    return [{"name": "web_search", "description": "Search the web", "inputSchema": {
        "type": "object",
        "properties": {
            "query": {"type": "string"},
            "count": {"anyOf": [{"type": "integer"}, {"type": "null"}], "description": "how many"},
        },
        "required": ["query"]}}]


class Handler(BaseHTTPRequestHandler):
    log_lines = []
    secret_in_errors = ""

    def log_message(self, *args):
        pass

    def _sse(self, payload):
        body = ("event: message\ndata: " + json.dumps(payload) + "\n\n").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        self.wfile.flush()

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        try:
            req = json.loads(self.rfile.read(length))
        except ValueError:
            self.send_response(400)
            self.end_headers()
            return
        type(self).log_lines.append({
            "method": req.get("method"),
            "x-api-key": self.headers.get("x-api-key", ""),
        })
        method = req.get("method", "")
        rid = req.get("id")
        if method == "initialize":
            self._sse({"jsonrpc": "2.0", "id": rid, "result": {
                "protocolVersion": "2025-03-26",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "fake-http", "version": "0.1"}}})
        elif method == "tools/list":
            self._sse({"jsonrpc": "2.0", "id": rid, "result": {"tools": tools_listing()}})
        elif method == "tools/call":
            params = req.get("params", {})
            if params.get("name") == "web_search":
                if params.get("arguments", {}).get("query") == "fail-me":
                    detail = "upstream failure"
                    if type(self).secret_in_errors:
                        detail += " token was " + type(self).secret_in_errors
                    self._sse({"jsonrpc": "2.0", "id": rid, "result": {
                        "content": [{"type": "text", "text": detail}], "isError": True}})
                else:
                    q = params.get("arguments", {}).get("query", "")
                    self._sse({"jsonrpc": "2.0", "id": rid, "result": {
                        "content": [{"type": "text", "text":
                            "Results for '%s': amber at https://example.com/amber" % q}],
                        "isError": False}})
            else:
                self._sse({"jsonrpc": "2.0", "id": rid, "result": {
                    "content": [{"type": "text", "text": "unknown"}], "isError": True}})
        elif method.startswith("notifications/"):
            self.send_response(202)
            self.end_headers()
        else:
            self._sse({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "unknown"}})

    def do_GET(self):
        self.send_response(405)
        self.end_headers()

    def do_DELETE(self):
        self.send_response(200)
        self.end_headers()


def serve():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


if __name__ == "__main__":
    server = serve()
    print(server.server_address[1])
    threading.Event().wait()
