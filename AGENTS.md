# Grove — agent notes for local-model operation

## Running the local stack
- Server: vLLM at `http://localhost:8000/v1`, model id `qwen3-4b` (Qwen3-4B hybrid
  AWQ). Start with `~/AI inference/start-vllm.sh`. See `~/AI inference/AGENTS.md`
  for server-side facts (memory limits, why vLLM not TRT-LLM).
- Build+run the app: `./Grove` (rebuilds the Rust worker; prompts are
  `include_str!` — editing prompts/*.txt REQUIRES a rebuild to take effect).
- Repro harness: `/tmp/run-repro.sh` drives the real GUI offscreen through the
  exact failing workflow (PDF import → "summarise chapter 4"), dumping step
  records to `evaluation/results/repro-pdf-*.json`. A wire-capture proxy can sit
  between Grove and vLLM writing exact request/response bytes to /tmp/wirecapture.
  Use both before theorizing about model behavior — almost every initial theory
  about what was wrong this project was wrong.

## Architecture: conversational ReAct (rewritten Dec 2025)
The step loop is a real multi-turn conversation — the shape instruct models are
trained on — adapted from smolagents' memory.py and OpenHands' event stream:
- system: static protocol only (rules, action shapes, tool list). NEVER embed
  dynamic state or reference data in it — that was the old design and the root
  of most failures.
- user: "New task: {question}" + reference data (shelf ids, titles, page counts)
- document turns run a dedicated planning generation first (facts survey +
  high-level plan, tutor_plan.txt, mode tutorplan); the plan joins the replay
  as the model's own assistant message + "Now proceed and carry out this plan."
- each step replays as assistant (verbatim model output) + user ("Observation: ..."
  with results, corrections, errors, page images for fresh reads)
- image dropout: page images strip from older observations unless explicitly
  kept — notes are the lasting record
- condensation: observations older than 4 exchanges compress to their first line
  (OpenHands pattern) — deep turns hit the 24k window otherwise (fin=length
  measured: the model knew the correct action and was cut off mid-thought)

## Facts learned the hard way (small local models)
- **Thinking is mandated ON everywhere** (user decision, Dec 2025): steps cost
  20-120s each but the model double-checks its own plan — ready-spam dropped
  from 14/turn to 1, coverage completion 22/30 → 30/30. Never force-disable it.
  ROUTE_TIMEOUT_MS is 480s because of this.
- **Any gate relying on model honesty is gameable**: the model fake-claims
  coverage ("based on all 30 pages read" at 22), writes outcome-tasks it can
  mark done anytime, and persists through escape hatches. Only mechanical
  ground truth (pages actually presented) is enforceable.
- **The coverage checkpoint is a backstop, not a steering mechanism** — with the
  conversational format it fires ~once per turn instead of a dozen times.
- **Examples in protocol prompts remain necessary-but-dangerous**: the books
  example models notes discipline but costs 3.9k chars. Never add more.
- **Trailing markdown fences**: small models append stray ``` after JSON —
  parse_step_reply strips terminal fences. Regression-test against wire captures.
- **vLLM emits reasoning as delta.reasoning**; generation_config.json temp 0.6
  is set server-side (Qwen-recommended) — do not add sampling params harness-side.
- Page images: ~1170 tokens each at the 1.2M-pixel budget; tokens ≈ pixels/1024;
  1200px reads equations correctly, 700px drops subscripts. Answer composition
  caps at 4 images (server limit is 8/prompt).

## Wire-protocol facts
- The step loop is prompt-based JSON actions, not OpenAI native tool calling.
- Grove sends no max_tokens for OpenAI providers; responses run to EOS.
  fin=length means prompt+thinking hit max-model-len 24576 — condensation is
  the mitigation, larger KV does not fit the 8GB card.
- Prefix caching server-side makes the growing conversational replay cheap:
  each step is a prefix extension of the previous one.

## Cloud provider facts (measured Dec 2025)
- gemma-4-26b-a4b-it on cloudflare workers-ai: REAL context 131072 (docs claim
  256k — API enforces 128k). Vision yes, reasoning yes, function calling yes.
  $0.10/M input tokens — a 30-page chapter as images costs ~$0.003.
- **Cloud vision endpoints cap images per request far below their token
  windows**: measured 10-image batches rejected in 0.3s, 6-image accepted.
  Pipeline caps cloud batches at 6.
- **Never blind-retry provider errors**: 400s are deterministic, 429s demand
  backoff. The pipeline's instant-retry-on-empty turned a payload rejection
  into a 429 rate-limit cascade. Errors surface on the invocation now.
- probe_context_window() reads max_model_len from /v1/models on OpenAI-shaped
  servers — windows are deployment choices, not model constants (local dropped
  24576 -> 16384 between sessions when the server config changed).
