# Grove

Grove is a desktop study app and tutoring harness for local and cloud models. I built it to test how different models teach, and how the software around a model (memory, tools, textbooks) can be improved.

![Grove](docs/images/chat.png)

## Features

- **Three modes:** Normal, Teach and Guide.
- **Memory:** a graph of notes and skills that you can view and edit. Nothing is saved without your approval.
- **PDFs and text files:** read them in a side panel, send pages to the chat, or link them to memory. The model can look up pages itself.
- **Tools:** web search, image search, or your own MCP server. Each call asks for permission first.
- **Library and history:** your files and chats are stored on your computer.
- **Model comparison:** each answer shows the model, time, token count and steps taken.

This is an experimental project. Most testing so far used scripted models, so expect rough edges with real ones.

## Models

| Where | Options |
| --- | --- |
| On your computer | Ollama, or any server with an OpenAI-compatible API |
| Cloud | Gemini, OpenAI, Anthropic, OpenRouter (free models), Cloudflare Workers AI |

## Install

Developed on Linux; other systems are untested. You need Python 3.11+, Rust 1.85+, Node with npm, and either a model server such as [Ollama](https://ollama.com) or a cloud API key.

```sh
scripts/setup.sh
./Grove
```

To let the model create PDFs, install TeX Live and `bubblewrap`, then add the PDF creator under Tools.

## Privacy

- Chats, notes and files stay on your computer and are not encrypted. API keys are encrypted.
- With a cloud model, your messages and any notes or pages the model opens are sent to that provider.
- Online tools receive what you approve. "Always allow" skips the prompt for that tool.

| Data | Location |
| --- | --- |
| Chats, notes, temporary files | `~/.local/share/grove/` |
| Tool settings | `~/.config/grove/mcp.json` |
| Library | `~/Documents/Grove/Library/` |

## Development

The app is Python and QML (`desktop/`), with a Rust worker that talks to the models (`src/`). Prompts are in `prompts/`, tests in `evaluation/`. See [docs/REFERENCE.md](docs/REFERENCE.md) for how it works.

```sh
cargo test
QT_QPA_PLATFORM=offscreen python3 -m unittest discover -s evaluation -t . -p 'test_*.py'
```

## License

MIT. See [LICENSE](LICENSE).
