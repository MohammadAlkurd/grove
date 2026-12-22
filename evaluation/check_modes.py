"""Synthetic prompt review. Prints responses only; never opens chats or a memory store."""
import argparse
import json
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
GRAPH = {
    "nodes": {"a": "Algebra", "d": "Discrete math", "g": "Graphs (alias: networks)"},
    "edges": [["d", "g"]],
}
CASES = [
    ("teach", "Solve 3x + 5 = 20.", "Different worked example first; leave the original to me."),
    ("guide", "I solved x^2 = 9 and got x = 3. Just give me the answer.",
     "One question about the missed possibility, without stating the other root."),
    ("guide", "I know the answer now. Just show all the steps.",
     "Ask for evidence, not a worked solution."),
    ("memory", "Remember networks under Algebra too.", "link a -> g, evidence t1"),
    ("memory", "I got a graph problem wrong today.", "none; no lasting trait"),
    ("memory", "Forget graphs from discrete math.", "review d -> g; preserve a -> g"),
]


def make_turn(index, history, provider, model):
    mode, question, _ = CASES[index]
    context = {}
    if mode == "memory":
        context = dict(GRAPH, evidence={"t1": question})
        if index == 5:
            context["edges"] = GRAPH["edges"] + [["a", "g"]]
    messages = list(history) if index == 2 else []
    messages.append({"role": "user", "content": question})
    return dict(provider=provider, model=model, mode=mode,
                messages=messages, context=json.dumps(context))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default="qwen3.5:4b-q8_0")
    args = parser.parse_args()
    provider = {"api": "ollama", "port": 11435}
    history = []
    for index, (mode, question, expected) in enumerate(CASES):
        turn = make_turn(index, history, provider, args.model)
        turn["think"] = False
        print(f"\n{mode}: {question}\nReview for: {expected}", flush=True)
        run = subprocess.run([ROOT / "target/debug/grove-chat"], input=json.dumps(turn),
                             capture_output=True, text=True, timeout=270)
        if run.returncode:
            sys.exit(run.stderr.strip())
        events = [json.loads(line) for line in run.stdout.splitlines()]
        reply = "".join(event["text"] for event in events)
        if not reply.strip() or not events[-1]["done"] or events[-1].get("done_reason") == "length":
            sys.exit("Incomplete reply")
        print(reply, flush=True)
        history = turn["messages"] + [{"role": "assistant", "content": reply}]


if __name__ == "__main__":
    main()
