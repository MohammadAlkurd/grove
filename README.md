# Grove

Run `./Grove` from this directory. The launcher builds the Rust worker and
opens Qt. It does not manage model servers. Normal, Teach and Guide chats are
live when Qt has its local chat bridge; without it they remain UI previews.
The memory workspace (pinned notes, graph, activity and the memory agent) is
live and local; only the study data in the sidebar is a preview. Chats are kept
in memory.

## Providers

Start a server separately. This machine has two saved local profiles:

- **Ollama**, `http://127.0.0.1:11434`, uses the system service.
- **Ollama Labs**, `http://127.0.0.1:11435`, uses the existing LFM3-VL-2B
  BF16 download in `.runtime/models`. If offline, run `sh scripts/serve-ollama.sh`
  in a separate terminal. Stop that server with Ctrl+C in that terminal.

Click the model in the header to select a provider, refresh its catalog,
or add a named local connection. A bare loopback HTTP address and port selects
Ollama; append `/v1` for an OpenAI-compatible server. Use a trusted server: it
receives recent chat history, sample context and selected attachments, and
controls any onward routing.

Gemini, OpenRouter and Cloudflare Workers AI are built-in cloud profiles using
fixed HTTPS endpoints. Keys are entered manually. By default they are saved on
the device: encrypted with AES-GCM into per-provider records under
`~/.local/share/grove/credentials`, unlocked by a random key held in the system
wallet (freedesktop Secret Service via `secret-tool`) when available, or in a
separate local key file otherwise — the UI discloses that file-backend
arrangement before connecting. Saved credentials restore when Grove starts.
Unchecking **Save on this device** connects for the session only; if a saved
credential already exists it must be forgotten first, so nothing is silently
deleted or reused. Forget removes both the session key and the encrypted
record, and works even when the wallet is locked. Keys and account IDs are
never written to preferences, copied into chat state or shown in results, and
forgetting one cancels pending catalog lookups for that provider. Unused cloud
providers are hidden from the list until added or connected. OpenRouter lists
only `:free` models plus
`openrouter/free`. Gemini filters its catalog to chat-oriented `gemini-` models;
free access is not promised. Cloudflare Workers AI also needs the 32-digit
hexadecimal account ID, which is protected exactly like the token, and lists three
curated models: Gemma 4 26B A4B IT, GLM 4.7 Flash and Nemotron 3 120B A12B; only
Gemma is marked as vision-capable. Workers AI free daily limits apply and paid
accounts may incur charges. Cloud chat sends recent chat history, sample context
and selected attachments to the selected provider, and the provider's data-use
terms apply.

Provider settings can run six prompt checks against the selected chat model.
The button sends exactly six synthetic Teach, Guide and Memory requests with no
real chat history, personal data or memory-store contents. It uses the current
provider-native thinking effort when supported, hides thinking from results, and
reports that effort in the copyable report. Running status and results stay at
the top of settings and the last report remains available if the dialog is
reopened during the same app session. Closing settings cancels an active run.
Failures are sanitized and include only an HTTP status code when one is known.
If a transient rate-limit or service error stops a run after at least one case,
Grove offers a manual same-session resume from that case when the provider,
model and effort are unchanged. It never retries automatically; Start over is
available instead. For OpenRouter, each completed case also reports the routed
model when the provider supplies one, without replacing the requested model.

Chat text is selectable with the mouse in both user and assistant messages,
and Ctrl+C copies the selection. Sent messages auto-scroll so the end of the
prompt settles near the middle of the window with a short animation while the
reply streams; any manual wheel, drag or scrollbar scrolling takes over
immediately and is never overridden, including at completion. Image filenames
are not repeated under sent images; only typed text and non-image attachments
appear in the message caption. Completed replies render a small Markdown
subset: headings, inline `**bold**` outside code, and MathJax equations. Fenced
code blocks of any language stay literal monospaced text with horizontal and
vertical scrolling, exact-body copy, optional saving as a `.txt` file, and an
expand control when the block overflows its collapsed height. A copy button on
each reply copies the whole response as plain text. Model output is never
rendered as HTML.

Image attachments are snapshotted when a message is sent. Sent images appear
inline in the chat and can be opened in a dimmed enlargement with the mouse or
closed with its button, outside click or Escape. The snapshots remain unchanged
if the original files later change and stay only in the current in-memory chat.
The latest image set stays active across mode and intensity switches: follow-up
turns resend the original immutable bytes once each at their historical position
for as long as the provider and model stay unchanged. A new image message
replaces the active set, the compact active-images row above the composer removes
it without touching the sent previews, and switching provider or model pauses
forwarding. Switching back resumes it. To use the images with another provider
or model, attach them again.

Normal uses `prompts/normal.txt`, Teach uses `prompts/teach.txt`, and Guide
uses `prompts/guide.txt` plus the selected hint intensity. Strict asks for
intuition or justification, Balanced may point to one definition or relationship,
and Supportive may simplify a prerequisite. Hint intensity is pedagogical and
separate from provider-native thinking effort. Guide replies are buffered until
the stream finishes successfully, provider thinking is not exposed there, and
an output-limited partial answer is discarded. This is stream hygiene, not
enforceable verification that the model followed Guide pedagogy. At every hint
intensity Guide may offer a reminder of the relevant rule or formula when the
learner is stuck, and supplies the general rule in one or two sentences when
asked, without substituting values.

Memory lives in its own full-page workspace in the main window: pick Memory in
the sidebar (or a study-topic graph link) and the tutoring chat swaps out — its
draft and scroll position are preserved exactly until you return with Back to
chat or Escape. The workspace header switches between Chat, Graph, Pinned and
Activity tabs, with a New session action for the memory agent. The workspace
holds pinned memory: one short plain-text note per scope (all modes, Normal,
Teach or Guide), stored locally and sent with every matching chat turn —
including to cloud providers when one is selected. Notes are edited directly,
or through the memory agent. The Pinned tab's quick edit sends only the
selected note and your explicit request to the memory-selected model and
replies with a proposed replacement; the Chat tab organizer instead browses the
graph itself and everything it opens plus the session conversation goes to the
session's model. The organizer works in stages: it first drafts an ordered task
checklist, then executes one validated change per task (several independent
tasks per batch when `GROVE_BATCH_SIZE` is raised above 1), retrying a failed
step once and replanning once before pausing for a typed correction — the
checklist, handoff notes and pause state are visible in the chat. Nothing is
written without an explicit Apply of the complete staged batch; malformed proposals
are rejected, clearing a note requires an explicit save or Apply, and stale
edits are refused rather than overwriting newer ones.

Course memory is a separate per-chat opt-in (composer toggle, off by default).
When enabled, the tutor briefly consults course records before answering —
never the pinned preference notes — using the same provider and model, and the
consent resets whenever the provider or model changes. Mentioning a course code
(such as MICA-17) is enough: matching course folders and their notes are looked
up deterministically on the local graph before the model runs, so they reach
the tutor even when the lookup model answers immediately, and a follow-up like
"try again" reuses the code from your own earlier message. Records it opened, rules
it failed to find and lesson checklists are shown in a strip above the composer.
If you supply a rule it reported missing on an earlier turn, the tutor uses
it immediately and a background memory session drafts it as a new course note
(never a pin or an edit) for your explicit Apply or Discard; the tutor only
treats the rule as saved once Apply succeeds. When you explicitly direct the
tutor to use a formula or course convention you typed — even when nothing was
missing — it may offer "Remember this formula or rule?" above the composer
with the exact verbatim text; accepting only plans the same reviewed capture.

## Memory-agent handoffs

With course memory enabled, the tutor can hand a self-contained request to the
memory agent — for example when you ask it to save, correct, reorganize or
forget something. The tutor finishes its visible reply first; the handoff block
itself is never shown, saved to history or copied. The memory agent receives
only the request — never the chat — and drafts exact changes (pins, notes,
edits, links) in a staged review card above the composer, visible even when the
course strip is collapsed. Before/after is shown for every edit, and nothing is
ever written before your explicit Apply. The tutor is instructed to say it is
*preparing* a change, never that it is saved — only "applied" status means
saved. A handoff never overwrites a capture already waiting for review, and
consent is re-checked at dispatch; stopping or failing the answer cancels the
handoff entirely.

## Textbook PDFs

Dropping or picking a local PDF opens a dialog asking how Grove should use it.
"Attach page" inserts one physical page's text (and optionally a rendered image
for vision models) into the composer as a one-off attachment — nothing is
written. "Link to memory…" creates an ordinary memory note at a destination
you choose (title, topic and starting PDF page are yours to edit), after an
explicit preview of the exact plan and a final Apply; the file path itself is
stored only in a private local table, never in the note, the graph, prompts or
history. The same book can be linked to several nodes at different starting
pages without re-uploading.

When course memory is enabled and a linked textbook note is opened during the
lookup, the lookup model may request physical pages (one book, at most 4 page
reads per turn, each page at most once). Pages are read locally with QtPdf —
bounded text plus optional rendered images — and passed to the tutor as
untrusted reference with the physical page and printed label; the tutor is
instructed to cite them and never claim it read a page that was not supplied.
Page contents are never cached between turns, the file is re-checked for
changes on every read, and a changed or missing file simply ends the reading.
Because printed labels often differ from physical PDF pages, the dialog shows
the printed label and first line of the chosen start page so you can adjust
the offset manually.

Pinned notes live in a versioned local SQLite graph at
`~/.local/share/grove/memory.db` (an existing `pinned.json` is imported once,
as a single history revision, and never modified or deleted). Every change —
manual save, approved agent edit, or undo — is a revision with author, model,
timestamp and before/after text, listed in the Memory dialog's Activity tab.
Text-only revisions can be undone non-destructively as long as nothing newer
touched the same note. Structural revisions (creates, links, unlinks) can only
be undone while they are still the latest revision — once anything newer lands
on top, use a new change instead. Undoing is itself a revision, so undo of
undo works. History is
local plain text and stays behind when a note is cleared; the activity view
shows the latest 50 revisions. The Graph tab maps the real stored graph as an
animated node-link view on a fixed map: nodes never move — clicking a node,
or pressing the center node and sliding onto a visible neighbor, smoothly pans
the camera so the node rests at the center, lit up along with its outgoing
children. Includes Back/Root navigation, hover highlighting (neighbors
brighten, unrelated nodes dim) and a full-graph overview with bounded zoom and
pan. The graph in the study sidebar remains a labelled sample.

The workspace Chat tab is a conversational memory editor in the same style
as the tutoring chat: user bubbles, memory-agent replies, a multiline composer
and starter suggestions when empty. The agent browses the graph itself, opening
only the nodes it needs (visible as an "Opened: …" trace under each reply), and
answers with either conversation or a proposed batch of changes — pins, new
folders/notes/skills, edits and link changes — shown inline as a review card
with destinations and before/after text plus Apply and Discard. Nothing is ever
written without an explicit Apply; approval re-validates the exact reviewed
batch against the current memory state and records it as one agent-approved
revision with the proposing model attached, so undo works the same as for
manual edits. When a proposal fails validation the agent gets exactly one
automatic correction round with the validation error as feedback; if the retry
also fails, nothing is saved, the error is shown in the chat, and Edit request
restores your input for revision. Provider-supplied thinking is shown live
while the agent works and attached to its reply (kept in memory only, never
sent back or saved); failures are sanitized — HTTP statuses, unreachable
servers and timeouts surface as short actionable messages, never raw provider
output.
The session belongs to the provider and model it started with — opened memory
and the conversation are sent there, including to cloud providers — and a New
session button is required before switching models. Facts and procedures stored
in the ordinary graph are not automatically injected into tutoring chats, and
no automatic retrieval runs yet; cross-device pairing or sync is not
implemented.

Chats can be managed from the sidebar "···" button: rename, pin, archive
(session-only — archives collapse into a sidebar section and are cleared on
quit), delete with an explicit confirmation, and **Summarize & continue** for
long sessions. Summarizing sends bounded text excerpts — the opening and most
recent successful exchanges, each capped, no files, images, pins or thinking —
to the currently selected model, and the result opens as an editable draft in a
NEW chat; nothing is ever sent automatically and the original chat is
untouched. When a chat grows past six successful exchanges a footer cue notes
that new turns only carry the latest six. Deleted chats leave no content
behind; archives and deletions are in-memory only like all chats.

Thinking appears in the composer when the provider lists choices. Ollama reports
`thinking.values` via `/api/show`. Some compatible servers include
`supported_reasoning_efforts` or `reasoning_efforts` in `/v1/models`. For known
Gemini chat models Grove uses model-specific choices: Gemini 4 Hydrogen and Neon
support low, medium, high and extra high; supported Gemini 3 models offer low
through high; Gemini 2.5 Flash and Flash Lite also offer none, while 2.5 Pro
offers low through high. Unknown cloud models omit the option instead of
guessing. Profiles, model selections, thinking preferences, hint intensity and
theme live in `.grove-ui.ini`.

If a provider streams separate thinking text, expand **Thinking** above its
reply to inspect it. Grove keeps that text in the current session only, separate
from the answer, later model inputs and benchmark output. LFM3-VL uses an 8,192
token context with up to 4,096 generated tokens shared by thinking and the answer.
If it runs out, **Retry** resends the same turn and attachments using the
current thinking setting. Lower the effort or turn thinking off in the
composer first if desired. Grove never changes this setting on retry.

## External tools (MCP)

Grove can optionally retrieve external evidence (for example web search) into a
tutoring answer through local MCP servers. This is strictly opt-in per chat and
off by default: nothing external ever runs for an ordinary message.

Setup:

```sh
uv venv .venv-mcp && uv pip install --python .venv-mcp/bin/python 'mcp>=1.12,<2'
```

Then open Tools from the composer (the globe button) or from Settings and add
servers there: the one-click presets (web search through Exa, no account; PDF
creation with LaTeX on this computer), a custom command or URL, or a pasted
`mcpServers` configuration. Adding always connects and inspects first — nothing
is written before you save — and key values go to the vault, never the file.

The file `~/.config/grove/mcp.json` (respects `XDG_CONFIG_HOME`) looks like:

```json
{"mcpServers": {"web": {
  "url": "https://mcp.exa.ai/mcp",
  "tools": ["web_search_exa", "web_fetch_exa"],
  "headerKeys": {"x-api-key": "EXA_API_KEY"}
},
 "latex": {
  "command": "/absolute/path/to/.venv-mcp/bin/python",
  "args": ["/absolute/path/to/desktop/latex_server.py"],
  "tools": ["create_pdf"]
}}}
```

A server is either a trusted local stdio command (absolute path, never through
a shell, minimal child environment) or a hosted URL — https only, except http
on localhost. Secrets are referenced by NAME only (`envKeys` for stdio,
`headerKeys` for hosted) and resolved vault-first, then from your environment;
they reach the helper only through its own environment, never the config,
arguments, logs or prompts. Only the allowlisted `tools` are visible.

The on/off choice persists across chats and restarts, defaults off and switches
on automatically when the first server is added.

The step loop: every tutor turn with course memory consented or MCP toggled
on runs as one agent loop — the model looks at your request and what it has
gathered, picks exactly one action, sees the result and picks again, then
answers. Actions are opening saved records, reading linked textbook pages,
calling an external tool, staging a small memory change, or finishing. Nothing
is pre-fetched when MCP is on: the model decides the source first, so an
explicit online request goes straight to the external tool even when a saved
record looks related. With MCP off, course memory behaves as before: named
courses are opened deterministically before the first step.

Limits: at most 12 model steps, 5 external calls, 4 textbook page reads and
4 record-opening rounds per turn; identical repeated calls are rejected, and a
declined tool disappears for the rest of the turn. External results are
condensed into short cited evidence records shown with the answer; the raw
result never reaches the tutor and is never written to memory.

Created files: servers can hand back PDF documents (the built-in PDF creator
compiles LaTeX inside a bubblewrap sandbox — no network, no shell escape, no
host files). Grove writes them into `Documents/Grove` without ever overwriting,
and a card under the answer opens, reveals or saves a copy of them. The file
path never enters any prompt, record or history — only the name and page count.
The local PDF creator is exempt from the notes-open extra approval below
because nothing leaves the machine.

Approval: before each external call you see the exact server tool, arguments
and reason — Allow once, Always allow (this exact configured tool only;
forgotten if the configuration changes; resettable from the MCP menu) or Skip.
One exception: Always allow auto-approves only while no saved record or
textbook page has been opened in that turn. As soon as your notes are open,
even an always-allowed tool asks again — a hostile web result must never push
your private notes into a second automatic search.

Memory changes: the loop can prepare a small change (create, edit, link or
unlink, 1-3 operations on records it opened) which is only staged — you review
the exact diff and choose Apply or Discard; nothing is ever written before
Apply. Bigger jobs still go to the memory organizer through the tutor's
handoff, with the same review.

Limitations: text/structured results only (non-PDF binary blocks are
dropped), citations are limited to http(s) URLs literally present in the
result, and the evidence is as unreliable as the external source itself — it
is untrusted data, never instructions.

## Layout

| Path | Purpose |
| --- | --- |
| `src/` | Rust chat worker, model discovery and provider requests |
| `prompts/` | System prompts embedded when Rust builds |
| `desktop/` | PySide6 bridge, MathJax renderer, QML components and assets |
| `evaluation/` | Synthetic checks, local model benchmark and its results |
| `docs/` | Engineering plan and UI previews |
| `scripts/` | Optional manual server and installation utilities |

## Development

Use a recent Rust toolchain (1.85+), Python with PySide6, Node and npm.
Saving cloud credentials on the device additionally requires the Python
`cryptography` package and, for system-wallet storage, a running freedesktop
Secret Service with `secret-tool` installed; without them Grove either uses the
disclosed key-file backend or keeps credentials session-only.
Run `npm ci` for MathJax, then `./Grove`. On this Arch setup the launcher
prefers the system Rust toolchain over the older rustup default.

After building, run these from the root:

```sh
QT_QPA_PLATFORM=offscreen QT_QUICK_BACKEND=software python3 -m evaluation.check_providers
QT_QPA_PLATFORM=offscreen QT_QUICK_BACKEND=software python3 -m evaluation.evaluate
QT_QPA_PLATFORM=offscreen QT_QUICK_BACKEND=software python3 -m evaluation.evaluate --think
```

The picker check uses a disposable streaming fixture and temporary preferences.
The last two commands require an already running Ollama with the benchmark
model (`qwen3.5:4b-q8_0` by default) on port 11435 (override with
`GROVE_OLLAMA_PORT`). They replace their respective benchmark results in
`evaluation/results/`.
