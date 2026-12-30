# Grove

Grove is a Linux desktop study app and a research harness for one question: **can a single, small, model-independent agent loop give useful tutoring across very different language models?** Grove owns the learner's memory, documents, permissions and tools; the model is a replaceable part, local or cloud, and can be swapped without moving any course data.

![Grove](docs/images/chat.png)

## Design

Every turn, in every mode, runs the same two-stage loop (`desktop/agent.py`):

```text
learner message
  → planner: one call that writes a short plain-text guide (no tools)
  → agent:   tool call → result → tool call → … → plain-text answer
```

- **Planner.** Sees the conversation, the active mode (Normal, Teach or Guide), the tools that are actually available this turn, and the learner's saved skills. It writes a short guide for the agent. Its own reasoning is never passed on.
- **Agent.** Sees the full conversation, the guide, every earlier tool call and result, and its own earlier reasoning (capped). It calls one tool at a time and finishes by replying in plain text.
- **Memory chat** is the same loop with one extra system prompt (`prompts/agent_memory.txt`).
- **Model independence.** Tools are sent as native tool definitions. When a model writes a call as JSON or in its own native syntax as text, Grove parses that instead. Python only validates: tool arguments (JSON Schema), MCP consent, and memory changes. Nothing is routed by keywords.
- **Bounded reads.** `read_document` returns at most 4 pages and tells the model which pages come next, so long PDFs are read in batches the model chooses to continue. Image search returns a text list, and pictures are fetched one at a time.

## Features

- Normal, Teach and Guide modes, each a short prompt in `prompts/`.
- Course memory: an editable graph of notes, pinned preferences and skills. The model can only *stage* changes; nothing is written until the learner clicks Apply.
- Skills: short procedures saved in memory. Saved memory is listed to the planner and agent as a tree of folders, notes and skills, each with the first line of its text; they open whatever may help, even a loosely related folder, and follow any skill they open.
- Per-chat PDFs and text files, cited by page.
- MCP tools (web search, image search, PDF creation, or any stdio/HTTP server) with per-call consent.
- Live LaTeX rendering while the answer streams.
- Saved chats with inspectable steps, timing and token counts.

## Models

| Where | Providers |
| --- | --- |
| Local or LAN | Ollama, any OpenAI-compatible server (LM Studio, llama.cpp), on this computer or another one by IP address |
| Cloud | Gemini, OpenAI, Anthropic, OpenRouter, Cloudflare Workers AI |

Model lists and capabilities (tools, vision, thinking) are read from each provider's catalog, not hardcoded.

## What has been tested

Testing so far is single-run, hands-on checks, mostly with **Gemma 4 26B A4B on Cloudflare Workers AI**, plus manual use. There is no benchmark yet, so these are observations, not measurements.

- **Long document.** "Summarise chapter 4" on a 22-page PDF: the agent read pages 1–4, 5–8 … 21–22 on its own (six calls), then answered.
- **Failing tool.** With the image service returning "busy", the agent retried once, then told the learner. Before the prompt rule it retried about five times.
- **Several pictures.** "3 pictures of how a solar cell works": three searches, then three single fetches. One search hit a busy error and the agent moved on.
- **Skill from memory.** A saved "Wikipedia lookups" skill was opened first and its citation format followed, but only after the planner was told to check skills. Without that line it was ignored.
- **Native tool calls** also worked with Llama 3.3 on Cloudflare.

Automated tests are deliberately small: agent-loop and parser tests with a fake provider, plus provider request and stream tests.

## Limitations

- **Single runs, mostly one model.** Behaviour on other models is largely untested, and results can vary between runs.
- **Weak tool calling in small models.** Gemma sometimes returns an empty reply or writes its tool call as text. Grove re-asks for a JSON call and parses text calls, which costs extra steps. (Many "empty" Gemma replies on Cloudflare were real native calls numbered from index 2, which Grove dropped; the worker now takes the first call at any index.)
- **Context grows within a turn.** Tool results, pages and fetched pictures stay in context until the answer. There is no summarisation yet.
- **External services are unreliable.** Wikimedia Commons search is often busy, the Exa web search rejected requests in testing, and the `wikipedia-mcp` server was rate-limited by Wikipedia.
- **Prompt-dependent behaviour.** Stopping after failures and opening skills both rely on one-line prompt rules, not on code enforcement.
- **Linux desktop only.** Chats and notes are stored unencrypted on disk; only API keys are encrypted.

## Install

Requires Linux, Python 3.11+, Node/npm (only to build), and a model server such as [Ollama](https://ollama.com) or a cloud API key.

```sh
scripts/setup.sh
./Grove
```

PDF creation additionally needs TeX Live and `bubblewrap`.

## Privacy

With a local model, nothing leaves the machine unless the learner approves an online tool. With a cloud model, the conversation and selected context go to that provider. Tool results and document text are treated as data, never as instructions.

| Data | Path |
| --- | --- |
| Chats and memory | `~/.local/share/grove/` |
| MCP configuration | `~/.config/grove/mcp.json` |
| Library | `~/Documents/Grove/` |

## Repository

| Path | Contents |
| --- | --- |
| `desktop/agent.py` | Planner and agent loop, document and memory tools |
| `desktop/` | Python app (PySide6) and QML interface |
| `desktop/grove.py`, `desktop/bridge_*.py` | `ChatBridge`, the object the QML calls, split by area: keys, memory, library, files, chats, MCP |
| `desktop/worker.py` | Provider requests, streaming and model catalogs (standard library only) |
| `prompts/` | All model instructions |
| `evaluation/` | Agent-loop tests |

```sh
scripts/check.sh            # lint and run all tests (~15 s)
scripts/check.sh -k Memory  # only tests whose name matches
```

## License

MIT. See [LICENSE](LICENSE).
