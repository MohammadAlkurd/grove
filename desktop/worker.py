"""One model call: stream a turn as events {text, thinking, done}, where the done
event adds usage and any native tool call; or list a provider's models.
Standard library only, so the same code runs on desktop and Android."""
import http.client
import json
import os
import re
import sys
import time
from urllib.parse import urlsplit

NON_CHAT = ("embed", "tts", "whisper", "image", "audio", "moderation", "dall-e", "transcribe", "realtime")
TOOL_FIELDS = ("tools", "tool_choice", "parallel_tool_calls", "functions", "function_call")
PIXEL = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJ"
         "RU5ErkJggg==")


class Failure(Exception):
    pass


def cloud_model_id(cloud, model_id):
    model_id = model_id.strip().removeprefix("models/")
    lower = model_id.lower()
    completion_only = cloud == "openai" and (lower.endswith("-instruct") or lower.startswith(("davinci", "babbage")))
    paid = cloud == "openrouter" and not (model_id.endswith(":free") or model_id == "openrouter/free")
    if model_id and not any(word in lower for word in NON_CHAT) and not completion_only and not paid:
        return model_id
    return None


def first_list(*values):
    """The first value that is a list, even an empty one, else None."""
    return next((v for v in values if isinstance(v, list)), None)


def cf_property(data, name):
    return any(p.get("property_id") == name and p.get("value") == "true" for p in data.get("properties") or [])


def error_detail(body):
    """The provider's own short error message, without ids, urls or submitted values."""
    try:
        value = json.loads(body)
    except ValueError:
        return ""
    if not isinstance(value, dict):
        return ""
    error = value.get("error")
    error = error if isinstance(error, dict) else {"message": error} if isinstance(error, str) else {}
    meta = error.get("metadata") or {}
    errors = value.get("errors") if isinstance(value.get("errors"), list) else []
    message = next((m for m in (
        errors and isinstance(errors[0], dict) and errors[0].get("message"),
        meta.get("raw"), (meta.get("provider_error") or {}).get("message"),
        error.get("message"), value.get("message")) if isinstance(m, str)), "")
    text = " ".join(message.split())
    while text.startswith("AiError: "):
        text = text[9:]
    text = re.sub(r"\s*\([0-9a-fA-F-]{36}\)$", "", text)
    text = " ".join(w for w in text.split() if not w.startswith(("http://", "https://"))).rstrip(":") or text
    fields = [error.get("param")] + [loc[loc[:1] == ["body"]] for loc in
                                     (d.get("loc") for d in value.get("detail") or [] if isinstance(d, dict))
                                     if isinstance(loc, list) and len(loc) > (loc[:1] == ["body"])]
    field = next((f for f in fields if f in TOOL_FIELDS), None)
    if field:
        text = f"{field}: {text}" if text and field not in text else text or f"Unsupported parameter: {field}"
    if len(text) > 180:
        text = text[:176].rsplit(" ", 1)[0].rstrip() + "…"
    return f": {text}" if text else ""


class Provider:
    def __init__(self, spec, hold=None):
        self.hold = hold  # receives each open socket, so another thread can stop the call
        self.api, self.cloud = spec["api"], spec.get("cloud")
        self.token, self.account = (spec.get("token") or "").strip(), spec.get("account_id") or ""
        self.host, self.port = (spec.get("host") or "").strip(), spec["port"]

    def base(self):
        if self.cloud is None:
            host = self.host or "127.0.0.1"
            if not re.fullmatch(r"[A-Za-z0-9.-]+", host):
                raise Failure("Enter the server address as a host name or IP address")
            return f"http://{host}:{self.port}"
        if self.api != ("anthropic" if self.cloud == "anthropic" else "openai") or self.port != 0:
            raise Failure("Cloud providers must use their own API shape on port 0")
        if not self.token:
            raise Failure("Connect a session key for this cloud provider")
        if self.cloud == "cloudflare":
            if not re.fullmatch(r"[0-9a-fA-F]{32}", self.account):
                raise Failure("Enter a 32-digit hexadecimal Cloudflare Account ID")
            return f"https://api.cloudflare.com/client/v4/accounts/{self.account}/ai"
        return {"gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
                "openrouter": "https://openrouter.ai/api/v1",
                "openai": os.environ.get("GROVE_TEST_OPENAI_BASE", "https://api.openai.com/v1"),
                "anthropic": os.environ.get("GROVE_TEST_ANTHROPIC_BASE", "https://api.anthropic.com/v1")}[self.cloud]

    def url(self, path):
        base = self.base()
        if self.cloud in (None, "cloudflare"):
            return base + path
        if not path.startswith("/v1"):
            raise Failure("Invalid cloud provider path")
        return base + path[3:]

    def request(self, method, path, body=None, timeout=5, read_timeout=None):
        """Open a request without proxies or redirects; returns (status, reason, response)."""
        url = urlsplit(self.url(path))
        kind = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
        headers = {"Content-Type": "application/json", "Connection": "close"}
        if self.cloud == "anthropic":
            headers |= {"x-api-key": self.token, "anthropic-version": "2023-06-01"}
        elif self.cloud:
            headers["Authorization"] = f"Bearer {self.token}"
        try:
            connection = kind(url.hostname, url.port, timeout=timeout)
            connection.connect()
            if self.hold:  # before sending, so a stop during connect sends nothing
                self.hold(connection.sock)
            connection.request(method, url.path + (f"?{url.query}" if url.query else ""),
                               body=None if body is None else json.dumps(body).encode(), headers=headers)
            if read_timeout:
                connection.sock.settimeout(read_timeout)
            response = connection.getresponse()
        except (OSError, http.client.HTTPException) as error:
            raise Failure("Cloud provider request failed" if self.cloud else str(error)) from None
        return response

    def get_json(self, method, path, body=None, timeout=5):
        response = self.request(method, path, body, timeout)
        if response.status >= 300:
            raise Failure(f"{'Cloud provider returned HTTP' if self.cloud else 'HTTP status:'} "
                          f"{response.status} {response.reason}")
        try:
            with response:
                return json.loads(response.read())
        except (OSError, ValueError, http.client.HTTPException):
            raise Failure("Unexpected model catalog format") from None

    def models(self):
        if self.cloud == "cloudflare":
            path, key, name = "/models/search?task=Text%20Generation&per_page=100", "result", "name"
        elif self.api == "ollama":
            path, key, name = "/api/tags", "models", "name"
        else:
            path, key, name = "/v1/models", "data", "id"
        return self.parse_models(self.get_json("GET", path), key, name)

    def parse_models(self, data, key, name):
        entries = data.get(key) if isinstance(data, dict) else None
        if not isinstance(entries, list):
            raise Failure("Unexpected model catalog format")
        models = []
        for entry in entries:
            raw = (entry.get(name) or "").strip() if isinstance(entry.get(name), str) else ""
            model_id = raw and (cloud_model_id(self.cloud, raw) if self.cloud else raw)
            if model_id:
                models.append(self.describe(model_id, entry))
        return models

    def describe(self, model_id, data):
        caps = data.get("capabilities") if isinstance(data.get("capabilities"), list) else None
        remote = self.cloud is None and (bool(data.get("remote_host")) or bool(data.get("remote_model")) or (
            self.api == "ollama" and model_id.endswith((":cloud", "-cloud"))))
        unavailable = ("Remote model - local only" if remote else
                       "Not a chat model" if self.api == "ollama" and caps is not None and "completion" not in caps
                       else "")
        if self.cloud == "cloudflare":
            options = [False, True] if cf_property(data, "reasoning") else []
        elif self.cloud:
            options = ["low", "medium", "high"]  # catalogs rarely say; a wrong one gets the provider's error
        else:
            values = (first_list((data.get("thinking") or {}).get("values")) if self.api == "ollama" else
                      first_list(data.get("supported_reasoning_efforts"), data.get("reasoning_efforts"))) or []
            options = [v for v in values if (self.api == "ollama" and isinstance(v, bool))
                       or (isinstance(v, str) and 0 < len(v) <= 32)]
            if not options and self.api == "openai":
                options = [False, True]  # bare compatible servers gate thinking through the chat template
        vision = tools = None
        if self.api == "openai" and self.cloud in (None, "openrouter"):
            modalities = first_list((data.get("architecture") or {}).get("input_modalities"), data.get("input_modalities"))
            params = first_list(data.get("supported_parameters"))
            vision = "image" in modalities if modalities is not None else None if caps is None else "vision" in caps
            tools = "tools" in params if params is not None else None if caps is None else "tools" in caps
        elif self.cloud == "cloudflare":
            vision, tools = cf_property(data, "vision"), cf_property(data, "function_calling")
        elif self.cloud is None and caps is not None:
            vision, tools = "vision" in caps, ("tools" in caps if self.api == "ollama" else None)
        return {"id": model_id, "options": options, "vision": vision, "tools": tools, "unavailable": unavailable}

    def details(self, model_id):
        if self.cloud:
            self.base()
            model_id = cloud_model_id(self.cloud, model_id)
            if not model_id:
                raise Failure("Selected cloud model is not allowed")
            return {"id": model_id, "options": [], "vision": None, "tools": None, "unavailable": ""}
        if self.api == "ollama":
            model = self.describe(model_id, self.get_json("POST", "/api/show", {"model": model_id}, timeout=8))
        else:
            model = next((m for m in self.models() if m["id"] == model_id), None)
            if model is None:
                raise Failure("Selected model is no longer listed")
        if model["unavailable"]:
            raise Failure(model["unavailable"])
        return model

    def lookup(self, model_id):
        """Capability-rich lookup for the model picker; generation uses the cheaper details."""
        if self.cloud:
            model = next((m for m in self.models() if m["id"] == model_id), None)
            if model is None:
                raise Failure("Selected model is no longer listed")
            return model
        model = self.details(model_id)
        if self.api == "openai" and model["vision"] is None:
            model["vision"] = self.probe_vision(model["id"])
        return model

    def probe_vision(self, model_id):
        body = {"model": model_id, "max_tokens": 1, "messages": [{"role": "user", "content": [
            {"type": "text", "text": "hi"}, {"type": "image_url", "image_url": {"url": PIXEL}}]}]}
        try:
            with self.request("POST", "/v1/chat/completions", body, timeout=8) as response:
                return response.status < 300
        except Failure:
            return False


def wire_message(message, api):
    role, content = message["role"], message.get("content", "")
    if role == "tool":
        key = ("tool_name", message.get("name", "")) if api == "ollama" else ("tool_call_id", message.get("tool_call_id", ""))
        return {"role": "tool", "content": content, key[0]: key[1]}
    calls = message.get("tool_calls") or []
    if calls:
        if api == "ollama":
            wired = [{"function": {"name": c["name"], "arguments": c["arguments"]}} for c in calls]
        else:
            wired = [{"id": c.get("id"), "type": "function", "function": {
                "name": c["name"], "arguments": json.dumps(c["arguments"], separators=(",", ":"))}} for c in calls]
        return {"role": "assistant", "content": content, "tool_calls": wired}
    images = message.get("images") or []
    if api == "ollama":
        return {"role": role, "content": content} | {k: message[k] for k in ("images", "tool_call_id", "name") if message.get(k)}
    if not images:
        return {"role": role, "content": content}
    return {"role": role, "content": [{"type": "text", "text": content}] + [
        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{image}"}} for image in images]}


def request_body(turn, provider):
    body = {"model": turn["model"], "stream": True}
    messages, think = turn["messages"], turn.get("think")
    tools = [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                               "parameters": t["input_schema"]}}
             for t in turn.get("tools") or []] if turn.get("native_tools") and provider.api != "anthropic" else []
    if provider.api == "anthropic":
        body["messages"] = []
        for m in messages:
            if m["role"] != "system":
                images = m.get("images") or []
                body["messages"].append({"role": m["role"], "content": m.get("content", "") if not images else [
                    {"type": "text", "text": m.get("content", "")}] + [{"type": "image", "source": {
                        "type": "base64", "media_type": "image/png", "data": image}} for image in images]})
        body["system"] = "\n".join(m.get("content", "") for m in messages if m["role"] == "system")
        body["max_tokens"] = 4096
        return body
    body["messages"] = [wire_message(m, provider.api) for m in messages]
    if tools:
        body["tools"] = tools
    if provider.api == "ollama":
        if think is not None:
            body["think"] = think
        body["options"] = {"num_ctx": 32768}  # Ollama otherwise starts several small models at 4096
        return body
    if tools:
        body["parallel_tool_calls"] = False
    if think is None:
        return body
    if provider.cloud == "cloudflare":
        body["chat_template_kwargs"] = {"enable_thinking": think if isinstance(think, bool) else True,
                                        "clear_thinking": True}
    elif provider.cloud is None and isinstance(think, bool):
        body["chat_template_kwargs"] = {"enable_thinking": think}
    elif provider.cloud == "openrouter" and isinstance(think, bool):
        if not think:
            body["reasoning_effort"] = "none"  # OpenRouter takes named efforts; true is its default
    else:
        body["reasoning_effort"] = think
    return body


def chunk_of(provider, line, reported):
    """One stream line as {message, done, done_reason, eval_count, error, ...}, or None to skip it."""
    if provider.api != "ollama":
        if not line.startswith("data:"):
            return None
        line = line[5:].strip()
        if line == "[DONE]":
            return {"done": True}
    payload = json.loads(line)
    if provider.api == "ollama":
        return payload
    if provider.api == "openai":
        if provider.cloud == "openrouter" and not reported and payload.get("model"):
            reported.append(payload["model"])
        choice = (payload.get("choices") or [{}])[0]
        reason = choice.get("finish_reason")
        return {"message": choice.get("delta") or {}, "error": payload.get("error"), "done": isinstance(reason, str),
                "done_reason": reason, "eval_count": (payload.get("usage") or {}).get("completion_tokens")}
    kind, delta = payload.get("type"), payload.get("delta") or {}
    if kind == "content_block_delta":
        return {"message": {"content": delta.get("text")} if delta.get("type") == "text_delta" else
                {"reasoning_content": delta.get("thinking")} if delta.get("type") == "thinking_delta" else {}}
    if kind == "message_delta":
        reason = delta.get("stop_reason")
        return {"done": isinstance(reason, str), "done_reason": "length" if reason == "max_tokens" else reason,
                "eval_count": (payload.get("usage") or {}).get("output_tokens")}
    if kind == "message_stop":
        return {"done": True}
    if kind == "error":
        return {"error": (payload.get("error") or {}).get("message")}
    return {}


def collect_call(message, call):
    """Grove runs one action per step: the first call, whatever index the provider gives it."""
    for part in message.get("tool_calls") or []:
        index = part.get("index")
        if not call:
            call |= {"index": index or 0, "name": "", "arguments": ""}
        if index is not None and index != call["index"]:
            continue
        function = part.get("function") or {}
        call["name"] += function.get("name") or ""
        arguments = function.get("arguments")
        if isinstance(arguments, str):
            call["arguments"] += arguments
        elif arguments is not None:
            call["arguments"] = json.dumps(arguments)  # keep invalid values so the action parser rejects them


def chat(turn, emit, hold=None):
    """Stream one call, passing each event to emit."""
    provider = Provider(turn["provider"], hold)
    turn["messages"] = [{"role": "system", "content": turn.get("system", "")}] + turn["messages"]
    images = any(m.get("images") for m in turn["messages"])
    model = provider.details(turn["model"])
    if images and provider.cloud is None and provider.api == "openai" and model["vision"] is None:
        model["vision"] = {"yes": True, "no": False}.get(turn.get("vision"))
        if model["vision"] is None:
            model["vision"] = provider.probe_vision(model["id"])
    think = turn.get("think")
    if think is not None and model["options"] and think not in model["options"]:
        raise Failure("Unsupported thinking option. Refresh the model settings.")
    if images and model["vision"] is False:
        raise Failure("The selected model does not accept images.")
    turn["model"] = model["id"]
    response = provider.request("POST", {"ollama": "/api/chat", "openai": "/v1/chat/completions",
                                         "anthropic": "/v1/messages"}[provider.api],
                                request_body(turn, provider), timeout=30, read_timeout=300)
    with response:
        stream(provider, response, turn, emit, think)


def stream(provider, response, turn, emit, think):
    start, cloud, reported, call = time.monotonic(), bool(provider.cloud), [], {}
    if response.status >= 300:
        detail = error_detail(response.read().decode(errors="replace"))
        raise Failure(f"{'Cloud provider returned HTTP' if cloud else 'HTTP status:'} "
                      f"{response.status} {response.reason}{detail}")
    try:
        for raw in response:
            line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
            if not line.strip():
                continue
            try:
                chunk = chunk_of(provider, line, reported)
            except ValueError as error:
                raise Failure("Cloud provider stream failed" if cloud else str(error)) from None
            if chunk is None:
                continue
            if chunk.get("error") is not None:
                raise Failure("Cloud provider stream failed" if cloud else json.dumps(chunk["error"], separators=(",", ":")))
            message = chunk.get("message") or {}
            collect_call(message, call)
            done = chunk.get("done") is True
            text = message.get("content") if isinstance(message.get("content"), str) else ""
            key = "thinking" if provider.api == "ollama" else "reasoning_content"
            thinking = message.get(key) or (message.get("reasoning") if key != "thinking" else "") or ""
            if not (text or thinking or done):
                continue
            event = {"text": text, "thinking": thinking if isinstance(thinking, str) else "", "done": done}
            if done:
                event |= {"model": turn["model"], "thinking_enabled": think}
                if reported:
                    event["reported_model"] = reported[0]
                for field in ("done_reason", "prompt_eval_count", "eval_count", "eval_duration",
                              "total_duration", "load_duration"):
                    event[field] = chunk.get(field)
                if call.get("name"):
                    try:
                        arguments = json.loads(call["arguments"])
                    except ValueError:
                        arguments = call["arguments"]
                    event["tool_call"] = {"name": call["name"], "arguments": arguments}
                if event["total_duration"] is None:
                    event["total_duration"] = int((time.monotonic() - start) * 1e9)
            emit(event)
            if done:
                return
    except (OSError, http.client.HTTPException) as error:  # e.g. IncompleteRead when the server drops mid-chunk
        raise Failure("Cloud provider stream failed" if cloud else str(error) or type(error).__name__) from None
    raise Failure("Cloud provider stream failed" if cloud else "Provider closed the stream before finishing")


def catalog(query, hold=None):
    """Every listed model, or the one named in query["model"], as a list."""
    provider = Provider(query["provider"], hold)
    return [provider.lookup(query["model"])] if query.get("model") else provider.models()


def run(query, emit, hold=None, models=False):
    """Returns "" or the error text, like the process's exit status and stderr."""
    try:
        emit(catalog(query, hold)) if models else chat(query, emit, hold)
        return ""
    except Failure as error:
        return str(error)
    except (KeyError, TypeError, ValueError) as error:
        return f"Invalid request: {error}"


def main():
    """Debug from a shell: python3 desktop/worker.py [--models] < turn.json"""
    print_event = lambda event: print(json.dumps(event, ensure_ascii=False), flush=True)
    error = run(json.load(sys.stdin), print_event, models=sys.argv[1:] == ["--models"])
    if error:
        sys.exit(print(error, file=sys.stderr) or 1)


if __name__ == "__main__":
    main()
