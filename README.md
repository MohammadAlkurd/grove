# Grove

Grove is a Linux desktop app for experimenting with model-independent tutoring harnesses. It supplies the memory, documents, permissions and tool execution around a local or cloud model; the model can be swapped without moving course data.

![Grove](docs/images/chat.png)

## Features

- Normal, Teach and Guide answer modes.
- An editable memory graph. Writes are staged, previewed and committed only after approval.
- PDFs and text files attached per chat, read a few pages at a time.
- Provider-native tool calling where supported, with prompt-JSON actions as fallback.
- MCP tools for search, files and PDF generation, with per-tool consent.
- Session files and a plain-file Library under `~/Documents/Grove/Library`.
- Saved chats with model, timing, token counts, inspectable steps and JSON export.

## How a turn runs

```text
message → planner writes a short guide → agent loop (tool call → result → …) → plain-text answer
```

1. **Planner.** One call with `prompts/planner.txt`, the conversation, the current mode (Normal/Teach/Guide) and the tool list. It writes a plain-text guide; it calls no tools. Its thinking is never shown to later steps.
2. **Agent.** Every later step sees the full conversation, the guide, its own earlier thinking (capped), and every earlier tool call and result as native `assistant`/`tool` messages. It calls one tool at a time until it replies in plain text, which is the answer.
3. **Memory** uses the same loop; the Memory tab only adds `prompts/agent_memory.txt`. Changes stay staged until Apply.

Tools are sent as native tool definitions. If a provider returns no native call, Grove also accepts a JSON action or the model's native call syntax written as text. `read_document` returns at most 4 pages per call and tells the model which pages to read next. Python checks tool arguments, MCP consent and memory changes; it never routes by keywords. The loop is in `desktop/agent.py`.

## Limitations

Grove is experimental. Check page citations, memory previews and file cards before relying on them. In one Cloudflare Gemma 4 26B A4B run, “summarise chapter 4” on a 22-page PDF read pages 1–22 in six calls and then answered; Gemma sometimes returns an empty reply, which Grove retries once with JSON tool calls.

## Models

| Where | Options |
| --- | --- |
| Local | Ollama, or an OpenAI-compatible server |
| Cloud | Gemini, OpenAI, Anthropic, OpenRouter, Cloudflare Workers AI |

## Install

Requires Python 3.11+, Rust 1.85+, Node/npm and a model server such as [Ollama](https://ollama.com).

```sh
scripts/setup.sh
./Grove
```

Optional PDF creation requires TeX Live and `bubblewrap`.

## Privacy

Chats, notes and files are stored locally and unencrypted; API keys are encrypted. Local-model chats stay local unless an online tool is approved. Cloud-model prompts and selected context are sent to that provider. Tool results and document pages are treated as data, never instructions.

| Data | Path |
| --- | --- |
| Chats and notes | `~/.local/share/grove/` |
| MCP configuration | `~/.config/grove/mcp.json` |
| Library | `~/Documents/Grove/` |

## Development

| Path | Contents |
| --- | --- |
| `desktop/` | Python app and QML interface |
| `src/` | Rust model worker |
| `prompts/` | Model instructions |
| `evaluation/` | Agent loop tests |

```sh
cargo test
QT_QPA_PLATFORM=offscreen python3 -m unittest discover -s evaluation -t . -p 'test_*.py'
```

## License

MIT. See [LICENSE](LICENSE).
