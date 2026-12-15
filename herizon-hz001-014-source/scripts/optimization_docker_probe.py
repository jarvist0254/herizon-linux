"""Offline, one-shot CUDA-container comparison under the native lifecycle lease.

Uses one explicitly selected existing GGUF read-only. Never starts a second Ollama service,
publishes ports, mounts journals, changes settings, or downloads model weights.
Native residency is restored only after the uniquely owned container is absent.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import re
import time
import uuid

import httpx

from farm.client import LocalClient
from li import power
from server.runtime_lease import runtime_lease

ROOT = Path(__file__).resolve().parents[1]
DOCKER = "/mnt/c/Program Files/Docker/Docker/resources/bin/docker.exe"
# CUDA 13 image required cuda>=13.3 and was rejected by the installed driver.
# Retain that failed receipt; use the official CUDA 12 amd64 artifact instead.
IMAGE = "ghcr.io/ggml-org/llama.cpp@sha256:974bbb2f37c60404859807b3884dd18461c476d92cec8ab9c837feac81e04d7c"
MODEL_BLOBS = {
    "qwen3.5:4b": "81fb60c7daa80fc1123380b98970b320ae233409f0f71a72ed7b9b0d62f40490",
    "qwen2.5-coder:3b-instruct-q4_K_M": "4a188102020e9c9530b687fd6400f775c45e90a0d7baafe65bd0a36963fbb7ba",
}
PROMPT = "What is 19 plus 23? Answer with only the integer, no explanation."


def model_artifact(model: str) -> tuple[str, str]:
    if model not in MODEL_BLOBS:
        raise ValueError("probe model requires an exact inspected artifact identity")
    digest = MODEL_BLOBS[model]
    return "D:\\DevCache\\ollama\\blobs\\sha256-" + digest, digest


def container_command(name: str, blob: str, prompt_file: str, context: int) -> list[str]:
    if not re.fullmatch(r"li-probe-[a-z0-9]+", name):
        raise ValueError("invalid owned container name")
    if not re.fullmatch(r"D:\\DevCache\\ollama\\blobs\\sha256-[0-9a-f]{64}", blob):
        raise ValueError("model mount must be one content-addressed installed blob")
    if not re.fullmatch(r"E:\\python_gpu\\local_ai_farm\\results\\optimization_20260905\\[a-zA-Z0-9_-]+\.txt", prompt_file):
        raise ValueError("prompt must be one isolated probe fixture")
    if type(context) is not int or context not in {16384, 32768}:
        raise ValueError("unassessed probe context")
    return [DOCKER, "run", "--rm", "--name", name, "--label", "li.optimization-probe=20260905",
        "--network", "none", "--read-only", "--gpus", "all", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges", "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m",
        "--log-driver", "local", "--log-opt", "max-size=5m", "--log-opt", "max-file=2",
        "--mount", f"type=bind,source={blob},target=/model.gguf,readonly",
        "--mount", f"type=bind,source={prompt_file},target=/prompt.txt,readonly",
        "--entrypoint", "/app/llama-cli", IMAGE, "--offline", "-m", "/model.gguf",
        "-f", "/prompt.txt", "-c", str(context), "-n", "128", "-ngl", "99",
        "-fa", "on", "-ctk", "q8_0", "-ctv", "q8_0", "--fit", "off",
        "--temp", "0", "--seed", "73", "--reasoning", "off", "-st",
        "--no-display-prompt", "--simple-io", "--color", "off", "--log-colors", "off", "--perf", "--verbose"]


async def command(args: list[str], timeout: float = 30):
    process = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE,
                                                  stderr=asyncio.subprocess.PIPE)
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout)
        return {"exit_code": process.returncode, "stdout": stdout.decode(errors="replace"),
                "stderr": stderr.decode(errors="replace")}
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


def blob_sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(8 * 1024 * 1024): digest.update(block)
    return digest.hexdigest()


async def run(args):
    model = args.model
    blob, blob_hash = model_artifact(model)
    output = Path(args.output).resolve()
    if output.parent != ROOT / "results/optimization_20260905" or output.exists():
        raise ValueError("require a new receipt in the isolated optimization directory")
    name = "li-probe-" + uuid.uuid4().hex
    prompt_path = output.with_suffix(".txt")
    if prompt_path.exists(): raise ValueError("probe fixture already exists")
    prompt_win = "E:\\python_gpu\\local_ai_farm\\results\\optimization_20260905\\" + prompt_path.name
    argv = container_command(name, blob, prompt_win, args.context)
    local_blob = Path("/mnt/d/DevCache/ollama/blobs/sha256-" + blob_hash)
    if not local_blob.is_file() or local_blob.is_symlink(): raise ValueError("missing regular model artifact")
    actual_hash = await asyncio.to_thread(blob_sha256, local_blob)
    if actual_hash != blob_hash: raise ValueError("installed blob hash changed")
    # Only generated synthetic data, never a user's prompt or source tree.
    prompt_path.write_text(PROMPT, encoding="utf-8")
    receipt = {"status": "running", "model": model, "weight_blob_sha256": actual_hash,
        "image": IMAGE, "context": args.context, "prompt": PROMPT,
        "scope": "one-shot-offline-GPU-container-comparison", "native_samples": [],
        "container_samples": [], "gpu_samples": [], "container_name": name,
        "comparison_limits": ["Same weights and user prompt; runtime versions/templates differ",
            "Native second sample reuses resident weights; container samples each include a fresh process",
            "Container wall time includes Docker startup; CLI first visible answer not separately measured",
            "Short arithmetic validates GPU execution, not long-context quality or application integration"]}
    started = time.monotonic()
    async with runtime_lease(ROOT / "state/active_model_set.json"):
        phase, sampling_done = ["preflight"], asyncio.Event()
        async def sample_gpu():
            while not sampling_done.is_set():
                value = await asyncio.to_thread(power._gpu_once)
                if value: receipt["gpu_samples"].append({"phase": phase[0], **value})
                try: await asyncio.wait_for(sampling_done.wait(), .5)
                except TimeoutError: pass
        sampler = asyncio.create_task(sample_gpu())
        changed = False
        before = []
        async with httpx.AsyncClient(base_url=f"http://{power.host()}:11434", timeout=180) as http:
            async def residents():
                response = await http.get("/api/ps")
                response.raise_for_status()
                return response.json().get("models", [])
            async def native_load(tag, context, keep_alive):
                response = await http.post("/api/chat", json={"model": tag, "messages": [],
                    "keep_alive": keep_alive, "options": {"num_ctx": context}})
                response.raise_for_status()
            async def empty_native():
                for attempt in range(40):
                    if not await residents(): return
                    await asyncio.sleep(.25)
                raise RuntimeError("native residency did not release within 10 seconds")
            try:
                existing = await command([DOCKER, "ps", "-q"])
                if existing["exit_code"] or existing["stdout"].strip():
                    raise RuntimeError("bounded probe requires no running containers; none will be stopped")
                before = await residents()
                receipt["native_before"] = before
                if any(row.get("name") not in args.replace_model for row in before):
                    raise RuntimeError("resident model not in explicit replacement allowlist")
                show = await http.post("/api/show", json={"model": model})
                show.raise_for_status()
                if blob not in show.json().get("modelfile", ""):
                    raise RuntimeError("native tag does not refer to comparison GGUF")
                changed = True
                for row in before: await native_load(row["name"], row["context_length"], 0)
                await empty_native()
                phase[0] = "native"
                native = LocalClient(model, num_ctx=args.context, host=f"{power.host()}:11434",
                    keep_alive="30m", temperature=0)
                native.extra_options["seed"] = 73
                for sample_number in range(2):
                    t0, first, pieces, final = time.monotonic(), None, [], None
                    async for chunk in native.chat_stream([{"role": "user", "content": PROMPT}], max_tokens=128, think=False):
                        piece = (chunk.get("message") or {}).get("content", "")
                        if piece:
                            if first is None: first = time.monotonic() - t0
                            pieces.append(piece)
                        if chunk.get("done"): final = chunk
                    answer = "".join(pieces).strip()
                    receipt["native_samples"].append({"sample": sample_number, "answer": answer,
                        "exact_match": answer == "42", "first_visible_s": first,
                        "wall_s": time.monotonic() - t0, "final": final})
                receipt["native_comparison_residency"] = await residents()
                await native_load(model, args.context, 0)
                await empty_native()
                phase[0] = "container"
                for sample_number in range(2):
                    t0 = time.monotonic()
                    sample = await command(argv, timeout=600)
                    sample.update(sample=sample_number, wall_s=time.monotonic() - t0)
                    sample["answer_line_present"] = bool(re.search(r"(?m)^\s*42\s*$", sample["stdout"]))
                    receipt["container_samples"].append(sample)
                    if sample["exit_code"]: raise RuntimeError("container inference exited nonzero; see captured stderr")
                receipt["status"] = "measured"
            except BaseException as exc:
                receipt.update(status="failed", error=f"{type(exc).__name__}: {exc}")
                raise
            finally:
                async def cleanup():
                    # Name and label both belong to this invocation. No unrelated cleanup.
                    found = await command([DOCKER, "ps", "-aq", "--filter", f"name=^/{name}$",
                                           "--filter", "label=li.optimization-probe=20260905"])
                    if found["exit_code"]: raise RuntimeError("cannot verify owned container cleanup")
                    if found["stdout"].strip():
                        stopped = await command([DOCKER, "stop", "--time", "10", name])
                        if stopped["exit_code"]: raise RuntimeError("owned container failed to stop")
                    absent = await command([DOCKER, "ps", "-aq", "--filter", f"name=^/{name}$"])
                    if absent["exit_code"] or absent["stdout"].strip():
                        raise RuntimeError("owned container remains; native restoration withheld")
                    receipt["container_absent_after"] = True
                    if changed:
                        phase[0] = "restore"
                        remaining = await residents()
                        if any(row.get("name") != model for row in remaining):
                            raise RuntimeError("unexpected native residency; restoration withheld")
                        if remaining: await native_load(model, args.context, 0)
                        await empty_native()
                        for row in before: await native_load(row["name"], row["context_length"], "30m")
                        restored = await residents()
                        receipt["native_after"] = restored
                        want = {(row["name"], row["context_length"]) for row in before}
                        got = {(row["name"], row["context_length"]) for row in restored}
                        receipt["native_residency_restored"] = got == want
                        if got != want: raise RuntimeError("native residency restoration mismatch")
                task = asyncio.create_task(cleanup())
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    await task
                    raise
                except Exception as exc:
                    receipt.update(status="cleanup_failed", cleanup_error=f"{type(exc).__name__}: {exc}")
                    raise
                finally:
                    sampling_done.set()
                    await sampler
                    receipt["wall_s"] = time.monotonic() - started
                    output.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
                    print(json.dumps({key: receipt.get(key) for key in ("status", "error", "cleanup_error",
                        "container_absent_after", "native_residency_restored", "wall_s")}), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", choices=tuple(MODEL_BLOBS), default="qwen3.5:4b")
    parser.add_argument("--context", type=int, default=32768)
    parser.add_argument("--replace-model", action="append", default=[])
    parser.add_argument("--output", required=True)
    asyncio.run(run(parser.parse_args()))
