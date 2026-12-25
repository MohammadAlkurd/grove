# Grove

Grove is a Linux desktop app for experimenting with model-independent tutoring harnesses. It supplies the memory, documents, permissions and tool execution around a local or cloud model; the model can be swapped without moving course data.

![Grove](docs/images/chat.png)

## Features

- Normal, Teach and Guide answer modes.
- An editable memory graph. Writes are staged, previewed and committed only after approval.
- PDFs and text files attached per chat. Grove extracts embedded text, uses bounded vision transcription for sparse or scanned pages, and says when it cannot cover the material.
- Provider-native tool calling where supported, with prompt-JSON actions as fallback.
- MCP tools for search, files and PDF generation, with per-tool consent.
- Session files and a plain-file Library under `~/Documents/Grove/Library`.
- Saved chats with model, timing, token counts, inspectable steps and JSON export.

## Status

Experimental research software. The PDF, memory, MCP and model-comparison paths have focused regression tests, but large scanned textbooks and complex small-model planning remain hard.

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

## Reply flow

```text
message → model proposes one action → Grove validates and executes it → repeat → answer
```

Grove owns permissions, budgets, execution and saving; the model only proposes actions. Details are in [docs/REFERENCE.md](docs/REFERENCE.md).

## Development

| Path | Contents |
| --- | --- |
| `desktop/` | Python app and QML interface |
| `src/` | Rust model worker |
| `prompts/` | Model instructions |
| `evaluation/` | Tests and benchmarks |

```sh
cargo test
QT_QPA_PLATFORM=offscreen python3 -m unittest discover -s evaluation -t . -p 'test_*.py'
```

## License

MIT. See [LICENSE](LICENSE).
