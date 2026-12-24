# Grove

A desktop study app for testing how well open models can teach.

Grove is a model-independent tutoring harness. It is the part around the model: memory, tools, textbooks, planning and the chat itself. You bring the model, local or cloud, and can swap it at any time. What Grove has learned about your courses stays on your computer and works with whichever model you pick next.

![Grove](docs/images/chat.png)

## What it does

- **Three modes.** Normal answers, Teach explains with examples, Guide helps you get there yourself.
- **Memory you can see and edit.** Notes and skills live in a graph. The tutor looks up what it needs, and nothing is saved until you press Apply.
- **Course material.** A side panel holds the PDFs and text files for the current chat. Read them in a PDF viewer with zoom, send a page to the chat, or link one to memory from the page you are on. The tutor sees everything on the panel and decides which pages to read, from more than one file if the question needs it. Slide decks reach vision models as page images.
- **Textbooks in memory.** Link a PDF or a long text file to a topic at its starting page. Grove writes a short description from a few sample pages, and you approve it before it is saved.
- **Tools over MCP.** Web search and image search (Wikimedia Commons and any web page's main picture) are one click each, or connect your own server. Each tool asks before it runs, unless you always allow it.
- **Temporary files.** Generated documents and fetched pictures stay with the chat as temporary course material until you save them into the Library — or discard them.
- **A library** of the files you've added and the documents Grove has made, stored as plain files under `~/Documents/Grove/Library`.
- **Chats are kept** between sessions, with the model and timing of every answer.
- **Made for comparing models.** Every answer shows its model, time and token count. Every step the model took can be opened and read, and chats export to JSON.

## Status

Grove is a sandbox for testing how different models behave inside a local tutoring harness, and for working out how the harness around them can be improved. It is built to be extended: swap models, change prompts and steps, and compare results. Most testing so far used scripted models, so expect rough edges with real ones.

## Models

| Where | Options |
| --- | --- |
| On your computer | Ollama, or any server with an OpenAI-compatible API |
| Cloud | Gemini, OpenAI, Anthropic, OpenRouter (free models), Cloudflare Workers AI |

## Install

Grove is developed on Linux and hasn't been tested on other systems. You need Python 3.11+, Rust 1.85+, Node with npm, and a model server such as [Ollama](https://ollama.com).

```sh
scripts/setup.sh
./Grove
```

Optional: PDF creation needs TeX Live and `bubblewrap` on Linux; add it from Tools.

## Privacy

- Chats, notes and files are stored on your computer, not encrypted. API keys are encrypted.
- With a local model, chats stay on your computer unless you approve a call to an online tool.
- With a cloud model, your chat is sent to that provider. Course memory is on by default, so the notes the tutor opens are sent too. You can turn it off under the message box.
- Web pages, tool results and textbook pages are treated as reference material, never as instructions.

| What | Where |
| --- | --- |
| Chats and notes | `~/.local/share/grove/` |
| Tool servers | `~/.config/grove/mcp.json` |
| Library and created PDFs | `~/Documents/Grove/` |

## How a reply is made

```text
your message
  → the model picks one step: open notes, read a page, call a tool, prepare a memory change
  → Grove checks it, runs it and shows the result to the model
  → repeat, up to a limit
  → answer
```

Grove enforces the limits, permissions and saving. The model only proposes. [docs/REFERENCE.md](docs/REFERENCE.md) covers the details.

## Development

| Path | What's there |
| --- | --- |
| `desktop/` | Python app and QML interface |
| `src/` | Rust worker that talks to models |
| `prompts/` | Every instruction the models receive |
| `evaluation/` | Tests and model benchmarks |

```sh
cargo test
QT_QPA_PLATFORM=offscreen python3 -m unittest discover -s evaluation -t . -p 'test_*.py'
```

## License

MIT. See [LICENSE](LICENSE).
