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

## Limitations and measured weaknesses

Grove is experimental. **Multi-step planning is a weakness.** The planner can assign several jobs in one turn, but a small model may skip a job or mix up the outputs. For more reliable results, ask for one job per message. For example, ask for a summary of pages 2–3, check the citations, then ask for a quiz PDF based on that summary. Request any change to course memory separately.

### Gemma 4 26B A4B with the specialist planner

With Ollama at temperature 0 and thinking off, Gemma matched the expected routing on **18/20** requests from the earlier set, up from **16/20** before the final prompt revision. It scored **11/16** on a second set. These checks covered preference destinations, course records, web search, document scope and pages, clarification and file delivery. They stopped before tool execution and did not grade the exact preference edits.

On the first set, Gemma split a Guide reset and its new default into two edits for the same destination. Grove asked for clarification. A PDF plus a folder also triggered an extra chat reply in the plan. On the second set, three misses selected the whole document. The other two treated a one-time hint as a preference and chose a note lookup when the request also forbade saving. Note lookup and storage cancellation are now separate planner fields; in two Cloudflare Gemma routing runs, “don't save anything; look up my note” selected both correctly. Those runs scored 18/20 on single-job requests and 5/5 on mixed requests, but still failed the Guide reset and an ambiguous handout request. In one placement probe, moving the planner instructions into the user turn scored worse (16/20 single-job), so stable instructions remain in the system message. Specialist steps now replay prior assistant actions with Grove's outcome notes as a causal transcript. In an eight-sample Cloudflare Gemma retry probe where the first search query failed, the old state-only view repeated the same query 7/8 times; the transcript repeated it 0/8 times and refined every retry. Both versions chose ready in 6/6 samples after a successful search. Large tool payloads are still mechanically elided.

The planner also receives up to eight document metadata entries (title, kind, page count and shelf/library location), never paths or contents. In four-sample Cloudflare Gemma probes, the metadata made “Give me the handout” select the existing handout 4/4 times and made “Create a handout” select file creation 4/4 times. System-message placement selected the existing handout 4/4 times, versus 2/4 when the metadata was appended after the user message; the truly ambiguous no-artifact wording remains unresolved.

In a planned-fallback continuation probe, the action-only transcript produced valid alternate refinements but followed the prior planned fallback 0/8 times. System-context thinking followed it 8/8 times; thinking appended after the assistant action followed it 7/8 times with an explicit instruction not to repeat that thinking. Grove therefore keeps step thinking in system context and passes capped planner thinking there too, as context rather than a command.

In separate live checks, Gemma cited the correct readings on pages 2–3, retrieved a saved lab note and created a two-question exam with the correct answers on a separate page.

### Earlier local baseline

These measurements predate the switch to job-specific prompts. Each model ran the same 20 requests through Ollama at temperature 0 with thinking off. A request passed when the entire routing decision matched the expected one, including any page selection, preference destination and file delivery choice. The test stopped before tool execution.

| Model | Correct routing decisions |
| --- | ---: |
| Gemma 4 26B A4B | 18/20 |
| Llama 3.1 8B | 16/20 |
| Qwen3 8B | 15/20 |
| Mistral 7B | 11/20 |

All four recognized a misspelled Guide preference but also requested a separate record write. Only one got every part of a combined PDF and folder request right. The sample is small, and the scores cover those specific prompts and settings.

In a separate trial across the same models, the first tool decision was correct in 27/32 prompt-JSON cases and 25/32 native cases. Only 6/12 exam drafts passed checks for a complete LaTeX document, questions, a separate key and both source values. Those checks measured draft structure and the presence of the numbers. A compiled file can still contain a wrong answer.

### Spot check with the new planner

With Qwen3 8B, thinking off and prompt JSON, “Summarise pges 2–3” selected the document reader. The answer cited both pages with the right times and temperatures. A separate question about a saved lab note selected the memory reader even with the handout and PDF creator available. Normal returned the correct cabinet number and equipment code. Guide asked a question that gave away the code. These were individual checks on one model.

### What to check

- **PDFs.** Compare page citations, units, times and answer keys with the source. In live trials, Qwen shortened a 7½-hour interval to 7 hours and Llama omitted a question in a combined request. Scanned pages need a vision-capable model when embedded text is insufficient. Large documents may require several passes and compression.
- **Memory.** Check the destination and previous text in the preview. A model can mistake a one-time hint for a lasting preference or miss one part of a combined edit. Apply commits the proposal. Discard leaves the saved records intact.
- **Tutoring.** The mode button sets Normal, Teach or Guide. A model can still give away an answer in Teach or cite the wrong page in Guide.
- **Tools.** A model can omit a job during planning or return invalid arguments. Check the tool result, source or file card before relying on a claim that something ran.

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
message → model selects jobs → scoped prompt and tools → validated actions → answer
```

The first call uses a planning prompt. Grove replaces it with instructions for the selected work and exposes only the relevant available tools. The same model can act as the document reader, PDF writer or tutor in separate calls. Grove checks permissions, page coverage and tool arguments, and keeps memory changes pending until review. [Reference](docs/REFERENCE.md)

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
