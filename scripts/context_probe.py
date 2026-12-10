"""Measure whether a larger context fits BIRD's whole schemas on this machine (M4b).

For each context length, sends the agent's generate prompt with every table of a BIRD
database (as with linking off, or after a linking fallback), and two prompts cut to the
size budget at 2.5 and 3.0 characters per token. Each prompt is sent cold: the model is
unloaded first, so no cached prefix shortens the prompt reading. Records the tokens
Ollama processed, whether prompt and the longest reply fit the context, the loaded
size and GPU share, the machine's swap and free memory, and the speeds Ollama reports.

Model answers are not stored and accuracy is not measured. Output goes to
runs/m4b/context_probe.json.

Usage: uv run python scripts/context_probe.py [--num-ctx 8192 16384]
"""

import argparse
import json
import re
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from evaluate import MODEL, bird_config, bird_tables, load_bird_layers

from sqlwarden.context import build_context, render

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "runs" / "m4b" / "context_probe.json"
OLLAMA = "http://127.0.0.1:11434"
QUESTION = "How many rows does the largest table have?"
NUM_PREDICT = 64  # the reply is discarded; memory is allocated for the whole context
RATIOS = (2.5, 3.0)
NS = 1e9

type Json = dict[str, Any]


def call(path: str, body: Json | None = None) -> Json:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(  # noqa: S310 (fixed local URL)
        OLLAMA + path, data=data, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=900) as response:  # noqa: S310
        result: Json = json.load(response)
        return result


def machine_memory() -> Json:
    swap = subprocess.run(
        ["/usr/sbin/sysctl", "-n", "vm.swapusage"], capture_output=True, text=True, check=True
    ).stdout
    pressure = subprocess.run(
        ["/usr/bin/memory_pressure", "-Q"], capture_output=True, text=True, check=True
    ).stdout
    used = re.search(r"used = ([\d.]+)M", swap)
    free = re.search(r"free percentage: (\d+)%", pressure)
    return {
        "swap_used_mb": float(used.group(1)) if used else None,
        "free_percent": int(free.group(1)) if free else None,
    }


def loaded(model: str) -> Json:
    for entry in call("/api/ps")["models"]:
        if entry["name"] == model:
            return {
                "size_gb": round(entry["size"] / 1e9, 2),
                "gpu_share": round(entry["size_vram"] / entry["size"], 3),
                "context_length": entry.get("context_length"),
            }
    raise RuntimeError(f"{model} is not loaded")


def unload(model: str) -> None:
    call("/api/generate", {"model": model, "keep_alive": 0})


def probe(model: str, name: str, prompt: str, num_ctx: int) -> Json:
    """One cold call; a refused prompt is recorded, not raised."""
    unload(model)
    before = machine_memory()
    try:
        r = call(
            "/api/chat",
            {
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "stream": False,
                "truncate": False,
                "keep_alive": "5m",
                "options": {
                    "num_ctx": num_ctx,
                    "num_predict": NUM_PREDICT,
                    "temperature": 0,
                    "seed": 0,
                },
            },
        )
    except urllib.error.HTTPError as exc:  # truncate: false refuses a prompt over the context
        refused = {
            "prompt": name,
            "num_ctx": num_ctx,
            "chars": len(prompt),
            "refused": exc.read().decode()[:200],
        }
        print(json.dumps(refused))
        return refused
    tokens = int(r["prompt_eval_count"])
    result = {
        "prompt": name,
        "num_ctx": num_ctx,
        "chars": len(prompt),
        "prompt_tokens": tokens,
        "chars_per_token": round(len(prompt) / tokens, 2),
        "fits_with_full_reply": tokens + MODEL.max_output_tokens <= num_ctx,
        "memory_before": before,
        "memory_after": machine_memory(),
        "loaded": loaded(model),
        "prompt_tokens_per_s": round(tokens / (float(r["prompt_eval_duration"]) / NS), 1),
        "output_tokens_per_s": round(int(r["eval_count"]) / (float(r["eval_duration"]) / NS), 1),
    }
    print(json.dumps(result))
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--num-ctx", type=int, nargs="+", default=[8192, 16384])
    args = parser.parse_args()
    model = MODEL.model

    config = bird_config(bird_tables())
    layers = load_bird_layers(config)
    schemas = {
        db: render(build_context(layer, tuple(layer.tables), QUESTION, None))
        for db, layer in sorted(layers.items())
    }
    joined = "".join(sorted(schemas.values(), key=len, reverse=True))

    runs = []
    for num_ctx in args.num_ctx:
        room = num_ctx - MODEL.max_output_tokens
        for db, prompt in sorted(schemas.items(), key=lambda kv: -len(kv[1])):
            runs.append(probe(model, db, prompt, num_ctx))
        for ratio in RATIOS:
            budget = int(room * ratio)
            if budget <= len(joined):
                runs.append(probe(model, f"budget at {ratio}", joined[:budget], num_ctx))
    unload(model)

    OUT.parent.mkdir(parents=True, exist_ok=True)
    result = {
        "model": model,
        "digest": next(m["digest"] for m in call("/api/tags")["models"] if m["name"] == model),
        "ollama_version": call("/api/version")["version"],
        "max_output_tokens": MODEL.max_output_tokens,
        "whole_schema_chars": {db: len(p) for db, p in schemas.items()},
        "runs": runs,
    }
    OUT.write_text(json.dumps(result, indent=2) + "\n")
    print(f"-> {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
