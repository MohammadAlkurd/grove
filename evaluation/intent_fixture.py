"""Script the classifier separately from the tool and answer streams."""
import json


def serve_intent(handler, body):
    response_format = body.get("response_format", {}).get("json_schema", {})
    if response_format.get("name") != "intent":
        return False
    server = handler.server
    if not hasattr(server, "intent_posts"):
        server.intent_posts = []
    server.intent_posts.append(body)
    if getattr(server, "intent_error", None):
        handler.send_error(server.intent_error)
        return True
    reply = dict.fromkeys(response_format["schema"]["properties"], "none")
    for name, field in response_format["schema"]["properties"].items():
        if field["type"] == "array":
            reply[name] = []
    reply.update(getattr(server, "intent", {}))
    handler.send_response(200)
    handler.send_header("Content-Type", "text/event-stream")
    handler.end_headers()
    delta = {"content": json.dumps(reply)}
    if getattr(server, "intent_thinking", ""):
        delta["reasoning_content"] = server.intent_thinking
    chunk = json.dumps({"choices": [{"delta": delta, "finish_reason": "stop"}]})
    handler.wfile.write(("data: " + chunk + "\n\n").encode())
    return True
