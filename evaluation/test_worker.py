import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from desktop import worker
from desktop.worker import Failure, Provider, chunk_of, cloud_model_id, collect_call, error_detail, request_body

CF = {"api": "openai", "cloud": "cloudflare", "port": 0, "token": "secret", "account_id": "a" * 32}


def turn(api, **extra):
    return {"provider": {"api": api, "port": 11434}, "model": "demo", "native_tools": True,
            "tools": [{"name": "read_document", "description": "Read pages", "input_schema": {
                "type": "object", "properties": {"first_page": {"type": "integer"}}, "required": ["first_page"]}}],
            "messages": [{"role": "user", "content": "q"},
                         {"role": "assistant", "content": "", "tool_calls": [
                             {"id": "call_0", "name": "read_document", "arguments": {"first_page": 1}}]},
                         {"role": "tool", "tool_call_id": "call_0", "name": "read_document", "content": "page"}]} | extra


def serve(status, body, seen):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            seen.append((self.path, dict(self.headers), json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body.encode())
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    return server


class WorkerTest(unittest.TestCase):
    def test_urls(self):
        url = lambda spec, path="/v1/models": Provider(spec).url(path)
        self.assertEqual(url({"api": "openai", "cloud": "gemini", "port": 0, "token": "k"}),
                         "https://generativelanguage.googleapis.com/v1beta/openai/models")
        self.assertEqual(url({"api": "openai", "cloud": "openrouter", "port": 0, "token": "k"}, "/v1/chat/completions"),
                         "https://openrouter.ai/api/v1/chat/completions")
        self.assertEqual(url({"api": "openai", "port": 1234}), "http://127.0.0.1:1234/v1/models")
        self.assertEqual(url({"api": "openai", "host": "192.168.1.20", "port": 1234}), "http://192.168.1.20:1234/v1/models")
        self.assertEqual(url(CF, "/v1/chat/completions"),
                         f"https://api.cloudflare.com/client/v4/accounts/{'a' * 32}/ai/v1/chat/completions")
        for bad in ({"api": "openai", "host": "evil.com/x?", "port": 1}, {"api": "openai", "cloud": "gemini", "port": 0},
                    {"api": "openai", "cloud": "gemini", "port": 1, "token": "k"},
                    {"api": "ollama", "cloud": "gemini", "port": 0, "token": "k"}, CF | {"account_id": "g" * 32}):
            self.assertRaises(Failure, url, bad)

    def test_catalog_capabilities(self):
        catalog = {"data": [
            {"id": "vendor/new:free", "supported_parameters": ["tools"], "architecture": {"input_modalities": ["text", "image"]}},
            {"id": "vendor/text:free", "supported_parameters": [], "architecture": {"input_modalities": ["text"]}},
            {"id": "vendor/plain:free"}, {"id": "vendor/paid"}]}
        for spec in ({"api": "openai", "port": 1}, {"api": "openai", "cloud": "openrouter", "port": 0, "token": "k"}):
            models = Provider(spec).parse_models(catalog, "data", "id")
            self.assertEqual([(m["tools"], m["vision"]) for m in models[:3]], [(True, True), (False, False), (None, None)])
        cf = Provider(CF).parse_models({"result": [
            {"name": "@cf/gemma", "properties": [{"property_id": p, "value": "true"}
                                                 for p in ("function_calling", "reasoning", "vision")]},
            {"name": "@cf/llama", "properties": [{"property_id": "function_calling", "value": "true"}]}]}, "result", "name")
        self.assertEqual([(m["tools"], m["vision"], m["options"]) for m in cf], [(True, True, [False, True]), (True, False, [])])
        self.assertEqual(cloud_model_id("gemini", "models/gemini-2.5-flash"), "gemini-2.5-flash")
        for cloud, model in (("openai", "text-embedding-3-large"), ("openai", "gpt-3.5-turbo-instruct"),
                             ("openrouter", "vendor/model")):
            self.assertIsNone(cloud_model_id(cloud, model))

    def test_error_detail(self):
        for body, detail in ((r'{"errors":[{"message":"  first error\nnext line  "}]}', ": first error next line"),
                             ('{"errors":[{"message":"AiError: AiError: used up. (01234567-89ab-cdef-0123-456789abcdef)"}]}',
                              ": used up."),
                             ('{"error":"model does not support tools"}', ": model does not support tools"),
                             ('{"error":{"message":"Provider returned error","metadata":{"raw":"rate-limited"}}}',
                              ": rate-limited"),
                             ('{"error":{"message":"limited. Add a key: https://example.com/x"}}', ": limited. Add a key"),
                             ('{"detail":[{"loc":["body","tools"],"msg":"x"}]}', ": Unsupported parameter: tools"),
                             ("not json", "")):
            self.assertEqual(error_detail(body), detail)

    def test_request_formats(self):
        body = request_body(turn("openai"), Provider({"api": "openai", "port": 1}))
        self.assertEqual(body["tools"][0]["function"]["parameters"]["required"], ["first_page"])
        self.assertNotIn("tool_choice", body)
        self.assertEqual(body["messages"][1]["tool_calls"][0]["function"]["arguments"], '{"first_page":1}')
        self.assertEqual(body["messages"][2]["tool_call_id"], "call_0")
        body = request_body(turn("ollama"), Provider({"api": "ollama", "port": 1}))
        self.assertEqual(body["messages"][1]["tool_calls"][0]["function"]["arguments"], {"first_page": 1})
        self.assertEqual(body["messages"][2]["tool_name"], "read_document")
        self.assertNotIn("tools", request_body(turn("openai", native_tools=False), Provider({"api": "openai", "port": 1})))
        think = lambda spec, value: request_body(turn("openai", think=value), Provider(spec))
        self.assertEqual(think(CF, False)["chat_template_kwargs"]["enable_thinking"], False)
        self.assertEqual(think(CF, "low")["chat_template_kwargs"]["enable_thinking"], True)
        self.assertNotIn("reasoning_effort", think(CF, "low"))
        router = {"api": "openai", "cloud": "openrouter", "port": 0, "token": "k"}
        self.assertEqual(think(router, False)["reasoning_effort"], "none")
        self.assertNotIn("reasoning_effort", think(router, True))
        claude = request_body({"model": "c", "messages": [{"role": "system", "content": "the prompt"},
                                                          {"role": "user", "content": "look", "images": ["aW1n"]}]},
                              Provider({"api": "anthropic", "cloud": "anthropic", "port": 0, "token": "k"}))
        self.assertEqual((claude["system"], claude["max_tokens"], len(claude["messages"])), ("the prompt", 4096, 1))
        self.assertEqual(claude["messages"][0]["content"][1]["source"], {"type": "base64", "media_type": "image/png", "data": "aW1n"})

    def test_stream_chunks(self):
        call = {}
        for index, name, args in ((2, "latex_create_pdf", ""), (2, None, '{"source": "x"}'), (3, "other", "{}")):
            collect_call({"tool_calls": [{"index": index, "function": {"name": name, "arguments": args}}]}, call)
        self.assertEqual((call["name"], call["arguments"]), ("latex_create_pdf", '{"source": "x"}'))
        router, reported = Provider({"api": "openai", "cloud": "openrouter", "port": 0, "token": "k"}), []
        chunk_of(router, 'data: {"model":"routed","choices":[{"delta":{"content":"Hi"}}]}', reported)
        self.assertTrue(chunk_of(router, 'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}', reported)["done"])
        self.assertEqual(reported, ["routed"])
        claude = Provider({"api": "anthropic", "cloud": "anthropic", "port": 0, "token": "k"})
        event = lambda payload: chunk_of(claude, "data: " + json.dumps(payload), [])
        self.assertEqual(event({"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "hm"}}),
                         {"message": {"reasoning_content": "hm"}})
        end = event({"type": "message_delta", "delta": {"stop_reason": "max_tokens"}, "usage": {"output_tokens": 5}})
        self.assertEqual((end["done"], end["done_reason"], end["eval_count"]), (True, "length", 5))
        self.assertEqual(event({"type": "error", "error": {"message": "Overloaded"}}), {"error": "Overloaded"})
        self.assertEqual(event({"type": "ping"}), {})

    def test_cloud_calls_send_keys_and_report_errors(self):
        seen, events = [], []
        stream = 'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"Hi"}}\n\ndata: {"type":"message_stop"}\n\n'
        server = serve(200, stream, seen)
        base = f"http://127.0.0.1:{server.server_address[1]}/v1"
        claude = {"provider": {"api": "anthropic", "cloud": "anthropic", "port": 0, "token": "sk"}, "model": "c",
                  "messages": [{"role": "user", "content": "hi"}]}
        with mock.patch.dict(os.environ, {"GROVE_TEST_ANTHROPIC_BASE": base}):
            self.assertEqual(worker.run(claude, events.append), "")
        server.shutdown()
        server.server_close()
        self.assertEqual((seen[0][0], seen[0][1]["x-api-key"], seen[0][2]["system"]), ("/v1/messages", "sk", ""))
        self.assertEqual([e["text"] for e in events], ["Hi", ""])
        server = serve(429, '{"errors":[{"message":"daily free allocation used"}]}', seen)
        openai = {"provider": {"api": "openai", "cloud": "openai", "port": 0, "token": "secret"}, "model": "gpt-4o",
                  "messages": []}
        with mock.patch.dict(os.environ, {"GROVE_TEST_OPENAI_BASE": f"http://127.0.0.1:{server.server_address[1]}/v1"}):
            error = worker.run(openai, events.append)
        server.shutdown()
        server.server_close()
        self.assertEqual(seen[1][1]["Authorization"], "Bearer secret")
        self.assertIn("HTTP 429", error)
        self.assertIn("daily free allocation", error)
        self.assertNotIn("secret", error)


if __name__ == "__main__":
    unittest.main()
