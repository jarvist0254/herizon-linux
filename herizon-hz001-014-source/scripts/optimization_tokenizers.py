"""Build offline counters from live selected-model metadata, never model weights.

Writes a new digest-addressed cache and receipt. Does not promote profiles.
"""
import hashlib
import json
from pathlib import Path
import subprocess
import time

from li import power
from li.model_tokenizer import counter_from_metadata
from li.operator_catalog import operator_choices


def main():
    root = Path(__file__).resolve().parents[1]
    target = root / "results/optimization_20260905/tokenizers"
    target.mkdir(exist_ok=True)
    receipt = target / "receipt.json"
    if receipt.exists(): raise ValueError("refusing to overwrite tokenizer acceptance")
    inventory = {item["name"]: item for item in power._api("/api/tags")["models"]}
    tags = sorted({tag for choice in operator_choices(root / "results") for tag in choice.tags})
    rows = []
    probes = ["Hello, world!", "def clamp(x, lo, hi):\n    return min(hi, max(lo, x))\n",
              "Hindi marks: कि की; 漢字; café; emoji: 🧠🚀", "1234567890 ++===!=\n\n\t whitespace   "]
    for tag in tags:
        metadata = power._api("/api/show", {"model": tag, "verbose": True})
        info = metadata["model_info"]
        row = {"model": tag, "digest": inventory[tag]["digest"], "pre": info.get("tokenizer.ggml.pre")}
        rows.append(row)
        try:
            started = time.monotonic()
            counter = counter_from_metadata(info)
            blob = next(line[5:].strip().strip('"') for line in metadata["modelfile"].splitlines() if line.startswith("FROM "))
            if not blob.startswith("D:\\DevCache\\ollama\\blobs\\sha256-"):
                raise ValueError("unexpected installed model blob scope")
            comparisons = []
            for probe in probes:
                process = subprocess.run([str(root / "runtime/llamacpp/llama-tokenize.exe"), "--offline", "-m", blob,
                                          "--stdin", "--ids", "--no-bos", "--no-parse-special"],
                                         input=probe.encode(), capture_output=True, timeout=30)
                if process.returncode: raise RuntimeError(process.stderr.decode(errors="replace")[-500:])
                ids = json.loads(process.stdout)
                actual, counted = len(ids), counter.count(probe)
                comparisons.append({"utf8_bytes": len(probe.encode()), "native_tokens": actual, "counter_tokens": counted})
                if actual != counted: raise ValueError(f"native counter mismatch: {actual} != {counted}")
            path = target / (row["digest"] + ".json")
            counter.save(path)
            row.update(status="native_tokenizer_matched", comparisons=comparisons,
                       file=str(path.relative_to(root)), sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                       build_and_validation_s=time.monotonic()-started)
        except Exception as exc:
            row.update(status="conservative_fallback", reason=f"{type(exc).__name__}: {exc}")
        receipt.write_text(json.dumps(rows, indent=2), encoding="utf-8")
        print(json.dumps(row), flush=True)


if __name__ == "__main__": main()
