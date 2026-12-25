# Grove — agent notes for local-model operation

## Running the local stack
- Server: vLLM at `http://localhost:8000/v1`, model id `qwen3-vl-4b`
  (Qwen3-VL-4B-Thinking GPTQ-int4, vision + toggleable thinking via custom
  chat template). Start with `~/AI inference/start-vllm.sh`. See
  `~/AI inference/AGENTS.md` for server-side facts (memory limits, mm caps).
- Build+run the app: `./Grove` (rebuilds the Rust worker; prompts are
  `include_str!` — editing prompts/*.txt REQUIRES a rebuild to take effect).
- Eval: `QT_QPA_PLATFORM=offscreen python3 -m evaluation.evaluate_vllm [--think]`
  — drives the real GUI end-to-end. Baseline (hybrid qwen3-4b, Dec 2025):
  13/14 with thinking on (the one miss is exact-format strictness, not correctness).
- Protocol probes (fast iteration, no GUI): `~/AI inference/harness-tests/probe_steps.py`
  and `probe_route.py` — replay harness-shaped step/route dispatches and check
  the JSON actions. Use these before AND after any prompt edit.

## Facts learned the hard way (small local models)
- **Examples in protocol prompts are parrot magnets — unless their values are
  impossible.** A 4B copies examples verbatim instead of answering the actual
  request (measured: 3/5 scenarios parroted `{"action":"page","id":"sh-1",...}`
  from the old tutor_step.txt). The danger is REALISTIC values, not examples
  themselves: the tasks-protocol example in tutor_step.txt uses values that
  cannot collide with a real task, plus an explicit "examples use invented
  values on purpose" warning, and measured validation showed the model adopting
  the task-list protocol BECAUSE of it — examples teach format better than rules
  at this size. Rule: actions stay rule-form; examples are allowed only with
  impossible values + the invention warning. Never reintroduce an example whose
  ids/pages/tools could exist in a real context.
- **Vision capability must be probed, not assumed.** vLLM/TRT-LLM hard-400 on
  image parts for text-only models ("not a multimodal model"), killing the whole
  turn. provider.rs probe_vision() sends a 1px image per catalog entry for
  OpenAI-shaped local servers; any error means text-only (safe side: a vision
  model flagged text-only degrades to extracted text, the reverse hard-fails).
- **Textbook pages need the text-extraction fallback.** tutor.py used to put only
  an "image attached" placeholder in context when a page had a PNG; text-only
  models then received literally nothing. Now extraction is inlined when
  vision != yes. Extraction quality for math-heavy PDFs is rough — inherent.
- **Thinking wiring**: vLLM emits reasoning as `delta.reasoning` (NOT
  `reasoning_content` — main.rs reads both). Thinking toggles via
  `chat_template_kwargs: {"enable_thinking": true}` — reasoning_effort is ignored
  by vLLM for qwen3. The hybrid qwen3 template force-opens <think> when enabled.
- **Sampling**: vllm applies the model's generation_config.json defaults
  (temp 0.6/top_p 0.95) — do not add sampling params harness-side.
- Over-eager gathering is the residual small-model failure: it sometimes reads
  one more page than strictly needed. Benign, but costs ~1-2s per extra step.

## Deterministic enforcement (the model cannot be trusted to self-check)
A 4B does not reliably notice its own contradictions — enforcement belongs in
the harness, with corrective feedback written in the model's own language:
- **Coverage checkpoint** (tutor.py, ready path): a contiguous read front from
  page 1 that stops short of the document end is rejected ONCE with exact
  numbers ("read only 1-4 of 30 — continue with 5-8, or choose ready again").
  One-shot: targeted questions legitimately finish early, so re-readying passes.
  Measured: without it, the page-1 roadmap creates a false sense of coverage and
  whole-document reads stop after one batch while sincerely reciting the sections.
- **Task-completion gate**: ready while the model's own task list has
  pending/doing items is rejected once. The books example models all-done on
  ready — a "doing" write-up task on ready is invalid by design.
- **Blind-notes enforcement**: notes written before anything was visible are
  stripped with a corrective note. Watch the timing subtlety: models write notes
  for the batch they are REQUESTING in the same step — structurally blind.
- Raw step actions are captured in invocation detail (capped) — the ground truth
  for debugging; parse failures include the raw reply too. Expanded step rows
  in the UI render both thinking and detail.
- Thinking continuity is unconditional (keep_thinking=True hardcoded in
  grove.py) — multi-step gathering needs it; the only escape is internal:
  a context-overflow retry drops carried thinking once.
- The evaluation harness pattern `ChatBridge()` without memory/vault NEVER
  engages course routing — turns fall through to plain answers. Reproductions
  must construct ChatBridge(vault=Vault(), memory=PinnedMemory()) like the
  real app. evaluation/repro_pdf_summary.py is the faithful end-to-end driver.

## Wire-protocol facts
- The step loop is prompt-based JSON actions, not OpenAI native tool calling —
  correct design: actions like page/open/ready are not tools.
- Grove sends no max_tokens for OpenAI providers; responses run to EOS.
- Prefix caching server-side makes the repeated step-loop system prompts cheap;
  keep the stable prefix stable (system prompt first, changing state last).

## Facts learned the hard way — vision-model era (Dec 2025)
- **Thinking must be OFF for step dispatches.** Verbose-thinking models (VL-Thinking)
  spend 15-25s reasoning per step and blow token budgets before emitting the JSON;
  with enable_thinking=false the same dispatches take 1-4s with identical protocol
  compliance (measured). tutor.py forces turn["think"]=False for steps; main.rs now
  sends enable_thinking:false explicitly — silence is not "off" on always-thinking
  templates. The final answer keeps the user's think setting.
- **Blind notes are poison.** Notes written in the same step that REQUESTS pages are
  necessarily invention (the model has not seen them). Invention then self-reinforces:
  a hallucinated chapter title anchored every later step into a wrong summary.
  tutor.py strips notes when nothing was ever presented/visible/opened and posts a
  corrective step note. Prompt rules alone did NOT stop a 4B inventing — enforce.
- **Small models cannot track coverage — signal it deterministically.** Successful
  page reads append "Coverage: N of M pages of this document read. Next unread: page X."
  to the step result. Before: premature ready after 4-8 of 30 pages. After: full-span
  reading. Same class of fix as the repeat-read orientation errors.
- **The repeat-read error must be vision-mode-aware.** In image mode pages drop out
  after viewing, so "already visible above" is false — the correct message points at
  the notes as the only record.
- **"tasks" is the model's own commitment device** — an optional full-replacement
  array in every step reply, validated/capped in tutor.py, carried as yourTasks.
  Rules alone got zero adoption; the worked example in tutor_step_books.txt models it.
- **Examples in prompts: use invented values, say so explicitly.** Research-backed
  (IBM granite cookbook, ReAct literature): fake ids/values cannot leak into answers.
  tutor_step.txt states the rule once; examples use shX7example/search.example etc.
  Probes must re-run after any example edit (parroting regression risk).
- **Step-JSON leakage into answers is filtered.** StepJsonFilter (tutor.py) holds back
  reply text while it could still be a step object, suppresses confirmed ones, and
  recovers the trapped reason/answer text at stream end. Wired in grove.py's answer
  path after NativeCallStripper.
- **Image payload cap**: attachments downscale to 1.2M px (cap_image_pixels in
  grove.py) matching the server's mm-processor max_pixels — the server would rescale
  anyway, so only wire cost is saved. PDF pages render at MAX_EDGE 1200 (~1M px,
  ~1000 image-tokens/page; 4-page batch ~4k tokens while fresh).
