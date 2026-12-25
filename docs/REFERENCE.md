# How Grove works

## The tutor's steps

When Course memory or Tools is on, the model works in steps before it answers. At each step it sees your request and what it has so far, then picks one action:

| Action | What Grove does |
| --- | --- |
| Open notes | Shows the model the notes it asked for |
| Read a page | Reads one page of a linked textbook |
| Call a tool | Asks you first, then runs it |
| Prepare a memory change | Checks it and waits for Apply or Discard |
| Answer | Moves on to the reply |

Limits per message are 12 steps, 5 tool calls and 4 textbook pages. Grove rejects repeated calls, and a tool you skip stays off for the rest of that message.

Within one message the model hears its own thinking from the most recent steps as a hint (capped, tail-kept; facts still come from results, never from memory of them). If you stop a reply, the next message hears once what was being thought when you stopped it, so the model does not repeat an approach you interrupted. When a provider reports a full context, Grove drops the carried thinking and retries the step once; if it still does not fit, you are told to start a new chat or shorten the request. Turn this off under **Settings → Keep thinking between steps** to compare.

Opening a note doesn't mean it is used. The model picks which opened notes go into the answer, and you can see both lists.

## Memory

Notes and skills live in a graph, stored in `~/.local/share/grove/memory.db`. Notes hold facts and conventions. Skills hold procedures. Every change is a revision that you can look up under Memory → Activity. Text changes can be undone unless something newer touched the same note.

- **Small changes** (up to 3) are prepared by the tutor during a chat.
- **Bigger jobs** go to the planner on the Memory page, which works through a task list and shows the whole batch for approval.
- **Pinned notes** are short preferences sent with every message in the modes you choose.

## Textbooks and course material

Add a PDF or text file to the Course material panel to read it, send pages to the chat, or link it to memory. A link stores a starting page, and the model reads on from there. It reads the first pages to give the note a title and description, which you approve before saving. A book that is already linked is not described again. PDF pages are sent as images unless the model is known to be text-only. Models never see where a file is stored.

## Tools

Tools are [MCP](https://modelcontextprotocol.io) servers. Add them under **Tools**, or edit `~/.config/grove/mcp.json`:

```json
{
  "mcpServers": {
    "exa": {
      "url": "https://mcp.exa.ai/mcp",
      "tools": ["web_search_exa"],
      "headerKeys": {"x-api-key": "EXA_API_KEY"}
    },
    "mine": {
      "command": "/absolute/path/to/server",
      "args": [],
      "tools": ["search"],
      "envKeys": ["SEARCH_KEY"]
    }
  }
}
```

- `envKeys` and `headerKeys` hold the names of keys, never their values. Values are stored encrypted, or read from your environment. Each server only receives its own.
- Only tools listed in `tools` are visible to the model.
- A command must be an absolute path. A URL must use `https`, except on localhost. Local servers run as your user, so only add ones you trust.

**Approval.** You see the tool and its exact arguments before each call. "Always allow" covers that tool until its configuration changes. Grove still asks when your notes or textbook pages are open in that message, so a web page can't trick the model into sending them somewhere. The built-in PDF creator is exempt because it runs offline.

**Results.** Long results are condensed with their sources before the tutor sees them. Links are kept only if they appear in the result.

**Created files.** Generated PDFs and fetched pictures are temporary course material: they appear in the Course material panel, the model can read them again later in the chat, and they are deleted with the chat. **Save to Library** keeps a copy permanently; **Discard** removes one at once.

**PDFs.** LaTeX runs in a `bubblewrap` sandbox with no network, no shell commands and no access to your files. If it fails, the model sees the error and can try again.

## Models

Local servers need no setup beyond their address. Add `/v1` for an OpenAI-compatible server. API keys are encrypted with AES-GCM, and the key that unlocks them is kept in the system wallet when there is one, otherwise in a local file.

Each message sends the latest six exchanges. **Summarize and continue** starts a new chat from a longer one.

## Comparing models

Export a chat as JSON to get each answer with its model, provider, timings, token count and steps. **Settings → Test this model** runs six fixed questions. `evaluation/evaluate.py` runs a longer benchmark against a local Ollama server.
