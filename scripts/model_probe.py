"""Measure a local Ollama model for ADR 0016: fit in memory, context and speed.

What it measures, per model:
1. Identity: Ollama version, model digest, quantization and parameter size.
2. Context: the longest official baseline prompt (of all 500) is sent with a very large
   context to learn its true token count, then with the chosen context and with Ollama's
   default, to see whether anything is cut off. Only the token count is read; the model
   generates one token, which is discarded.
3. Memory and speed: a few tuning-split questions, sent as the official baseline prompts.
   Records how much of the model is on the GPU and the timings Ollama reports.

Model answers are not stored and accuracy is not measured. Output goes to
runs/m0/model_probe_<model>.json.

Usage: uv run python scripts/model_probe.py qwen2.5-coder:14b [--num-ctx 8192] [--count-ctx 12288]
       [--questions 5]

A 32K counting context was tried first: with the 14B model on a 16 GB machine, macOS
killed the server process (out of memory), so the default is 12,288.
"""

import argparse
import json
import platform
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
PROMPTS = ROOT / "data" / "bird" / "baseline_mini_dev_postgresql.jsonl"
SPLIT = ROOT / "data" / "splits" / "bird_mini_dev_postgresql.json"
OLLAMA = "http://127.0.0.1:11434"
MAX_OUTPUT_TOKENS = 1024
NS = 1e9


# Ollama's responses are untyped JSON; this throwaway script reads them as Any.
type Json = dict[str, Any]


def call(path: str, body: Json | None = None) -> Json:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(  # noqa: S310 (fixed local URL)
        OLLAMA + path, data=data, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=900) as response:  # noqa: S310
        result: Json = json.load(response)
        return result


def chat(model: str, prompt: str, options: Json, keep_alive: int | str) -> Json:
    return call(
        "/api/chat",
        {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
            "options": options,
            "keep_alive": keep_alive,
        },
    )


def prompt_tokens(model: str, prompt: str, num_ctx: int | None) -> int:
    """Tokens the model actually processed. The model is unloaded afterwards, so no
    cached prefix from an earlier request can shrink the count."""
    options: Json = {"num_predict": 1, "temperature": 0}
    if num_ctx is not None:
        options["num_ctx"] = num_ctx
    return int(chat(model, prompt, options, keep_alive=0)["prompt_eval_count"])


def loaded_model(model: str) -> Json:
    for entry in call("/api/ps")["models"]:
        if entry["name"] == model:
            return {
                "size_bytes": entry["size"],
                "size_vram_bytes": entry["size_vram"],
                "gpu_share": round(entry["size_vram"] / entry["size"], 3),
                "context_length": entry.get("context_length"),
            }
    raise RuntimeError(f"{model} is not loaded")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("model")
    parser.add_argument("--num-ctx", type=int, default=8192)
    parser.add_argument("--count-ctx", type=int, default=12288)
    parser.add_argument("--questions", type=int, default=5)
    args = parser.parse_args()
    model: str = args.model

    prompts = {r["question_id"]: r["prompt"] for r in map(json.loads, PROMPTS.open())}
    tuning = json.loads(SPLIT.read_text())["tuning"]

    digest = next(m["digest"] for m in call("/api/tags")["models"] if m["name"] == model)
    details = call("/api/show", {"model": model})["details"]

    longest_id = max(prompts, key=lambda i: len(prompts[i]))
    longest = prompts[longest_id]
    true_tokens = prompt_tokens(model, longest, args.count_ctx)
    if true_tokens > args.count_ctx - 2048:  # too close to the window: may be cut off
        raise SystemExit(
            f"{true_tokens} tokens is close to --count-ctx; raise it to count reliably"
        )
    context = {
        "longest_prompt_question_id": longest_id,
        "longest_prompt_chars": len(longest),
        "longest_prompt_tokens": true_tokens,
        "tokens_seen_at_chosen_ctx": prompt_tokens(model, longest, args.num_ctx),
        "tokens_seen_at_ollama_default_ctx": prompt_tokens(model, longest, None),
    }
    context["fits_at_chosen_ctx"] = (
        context["tokens_seen_at_chosen_ctx"] == true_tokens
        and true_tokens + MAX_OUTPUT_TOKENS <= args.num_ctx
    )

    step = max(1, len(tuning) // args.questions)
    sample = sorted(tuning)[::step][: args.questions]
    options = {
        "num_ctx": args.num_ctx,
        "temperature": 0,
        "seed": 0,
        "num_predict": MAX_OUTPUT_TOKENS,
    }
    runs = []
    memory: dict[str, object] = {}
    for qid in sample:
        r = chat(model, prompts[qid], options, keep_alive="5m")
        if not memory:
            memory = loaded_model(model)
        runs.append(
            {
                "question_id": qid,
                "prompt_tokens": r["prompt_eval_count"],
                "output_tokens": r["eval_count"],
                "hit_output_cap": r.get("done_reason") == "length",
                "load_s": round(float(str(r.get("load_duration", 0))) / NS, 2),
                "prompt_s": round(float(str(r["prompt_eval_duration"])) / NS, 2),
                "generate_s": round(float(str(r["eval_duration"])) / NS, 2),
                "total_s": round(float(str(r["total_duration"])) / NS, 2),
            }
        )
        print(runs[-1])
    call("/api/generate", {"model": model, "keep_alive": 0})  # unload

    def rate(tokens: str, seconds: str) -> float:
        return round(sum(int(r[tokens]) for r in runs) / sum(float(r[seconds]) for r in runs), 1)

    result = {
        "model": model,
        "digest": digest,
        "details": details,
        "ollama_version": call("/api/version")["version"],
        "machine": f"{platform.machine()} {platform.platform()}",
        "num_ctx": args.num_ctx,
        "options": options,
        "context_check": context,
        "memory": memory,
        "runs": runs,
        "prompt_tokens_per_s": rate("prompt_tokens", "prompt_s"),
        "output_tokens_per_s": rate("output_tokens", "generate_s"),
        "mean_total_s": round(sum(float(r["total_s"]) for r in runs) / len(runs), 1),
    }
    out = ROOT / "runs" / "m0" / f"model_probe_{model.replace(':', '_')}.json"
    out.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({k: result[k] for k in ("context_check", "memory")}, indent=2))
    print(
        f"prompt {result['prompt_tokens_per_s']} tok/s, output {result['output_tokens_per_s']} "
        f"tok/s, mean {result['mean_total_s']} s per question -> {out.relative_to(ROOT)}"
    )


if __name__ == "__main__":
    main()
