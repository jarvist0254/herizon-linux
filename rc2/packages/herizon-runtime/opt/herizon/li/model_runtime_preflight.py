"""Offline compatibility guard for the installed Herizon local model runtime."""
from __future__ import annotations

import json
import os
import selectors
import subprocess
import time
from dataclasses import dataclass
from pathlib import PurePosixPath

PYTHON = '/usr/bin/python3'
TRUSTED_VENDOR_ROOT = '/opt/herizon/python'
MAX_OUTPUT_BYTES = 8192
PROBE_TIMEOUT_SECONDS = 45

# Run by Python isolated mode. The fixed vendor path is the only non-stdlib
# import path. The probe checks APIs used by li.model_inference and executes a
# tiny Torch operation on CPU. It never loads model assets or contacts a service.
PROBE_SCRIPT = r'''import json, os, sys
os.environ["CUDA_VISIBLE_DEVICES"] = ""
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
os.environ["TOKENIZERS_PARALLELISM"] = "false"
sys.path.insert(0, "/opt/herizon/python")
try:
    import torch
    import torch.nn.functional as functional
    import transformers
    import safetensors
    import safetensors.torch
    components = {
        "torch": {"version": str(torch.__version__), "origin": os.path.realpath(torch.__file__)},
        "transformers": {"version": str(transformers.__version__), "origin": os.path.realpath(transformers.__file__)},
        "safetensors": {"version": str(safetensors.__version__), "origin": os.path.realpath(safetensors.__file__)},
    }
    from transformers import AutoConfig, AutoModel, AutoModelForCausalLM, AutoTokenizer, LlamaForCausalLM
    torch.set_num_threads(1)
    apis = {
        "torch.tensor": callable(torch.tensor),
        "torch.nn.Linear": callable(torch.nn.Linear),
        "torch.nn.ModuleDict": callable(torch.nn.ModuleDict),
        "torch.inference_mode": callable(torch.inference_mode),
        "torch.ones_like": callable(torch.ones_like),
        "torch.isfinite": callable(torch.isfinite),
        "torch.set_num_threads": callable(torch.set_num_threads),
        "torch.Tensor.clamp": callable(torch.Tensor.clamp),
        "torch.nn.Module.eval": callable(torch.nn.Module.eval),
        "torch.nn.Module.load_state_dict": callable(torch.nn.Module.load_state_dict),
        "torch.nn.functional.scaled_dot_product_attention": callable(functional.scaled_dot_product_attention),
        "torch.float32": isinstance(torch.float32, torch.dtype),
        "transformers.AutoConfig.from_pretrained": callable(AutoConfig.from_pretrained),
        "transformers.AutoModel.from_config": callable(AutoModel.from_config),
        "transformers.AutoModelForCausalLM.from_pretrained": callable(AutoModelForCausalLM.from_pretrained),
        "transformers.AutoTokenizer.from_pretrained": callable(AutoTokenizer.from_pretrained),
        "transformers.LlamaForCausalLM": callable(LlamaForCausalLM),
        "safetensors.torch.load_file": callable(safetensors.torch.load_file),
    }
    layer = torch.nn.Linear(2, 1).eval()
    with torch.inference_mode():
        output = layer(torch.tensor([[1.0, 2.0]], device="cpu"))
        query = torch.ones((1, 1, 2, 4), device="cpu")
        attended = functional.scaled_dot_product_attention(query, query, query)
    cpu_ok = (tuple(output.shape) == (1, 1) and output.device.type == "cpu"
              and tuple(attended.shape) == (1, 1, 2, 4) and attended.device.type == "cpu"
              and bool(torch.isfinite(output).all()) and bool(torch.isfinite(attended).all()))
    print(json.dumps({"state": "PASS", "python": sys.version.split()[0], "components": components,
                      "apis": apis, "cpu_operation": {"ok": cpu_ok, "device": output.device.type}},
                     separators=(",", ":")))
except ModuleNotFoundError as exc:
    print(json.dumps({"state": "FAIL", "reason": "RUNTIME_COMPONENT_MISSING", "exception": type(exc).__name__},
                     separators=(",", ":")))
except Exception as exc:
    print(json.dumps({"state": "FAIL", "reason": "RUNTIME_IMPORT_FAILED", "exception": type(exc).__name__},
                     separators=(",", ":")))
'''

REQUIRED_APIS = (
    'torch.tensor', 'torch.nn.Linear', 'torch.nn.ModuleDict',
    'torch.inference_mode', 'torch.ones_like', 'torch.isfinite', 'torch.set_num_threads',
    'torch.Tensor.clamp', 'torch.nn.Module.eval', 'torch.nn.Module.load_state_dict', 'torch.float32',
    'torch.nn.functional.scaled_dot_product_attention',
    'transformers.AutoConfig.from_pretrained',
    'transformers.AutoModel.from_config',
    'transformers.AutoModelForCausalLM.from_pretrained',
    'transformers.AutoTokenizer.from_pretrained',
    'transformers.LlamaForCausalLM',
    'safetensors.torch.load_file',
)
COMPONENTS = ('torch', 'transformers', 'safetensors')
ENVIRONMENT = {
    'PATH': '/usr/bin:/bin', 'HOME': '/nonexistent',
    'CUDA_VISIBLE_DEVICES': '', 'HF_HUB_OFFLINE': '1',
    'TRANSFORMERS_OFFLINE': '1', 'TOKENIZERS_PARALLELISM': 'false',
}


@dataclass(frozen=True)
class PreflightResult:
    compatible: bool
    reason: str
    details: dict | None = None


def probe_argv() -> list[str]:
    """Return the only permitted runtime probe invocation."""
    return [PYTHON, '-I', '-c', PROBE_SCRIPT]


def _trusted_origin(value: object, package: str) -> bool:
    if not isinstance(value, str):
        return False
    expected = f'{TRUSTED_VENDOR_ROOT}/{package}/__init__.py'
    if value != expected:
        return False
    parts = PurePosixPath(value).parts
    return (str(PurePosixPath(value)) == value and len(parts) == 6
            and parts[1:5] == ('opt', 'herizon', 'python', package)
            and parts[5] == '__init__.py' and all(part not in {'', '.', '..'} for part in parts[1:]))


def _json_object_no_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate JSON key')
        result[key] = value
    return result


def _reject_json_constant(value):
    raise ValueError(f'invalid JSON constant: {value}')


def validate_output(stdout: str | bytes) -> PreflightResult:
    """Fail closed on malformed, incomplete, incompatible or untrusted probe data."""
    if isinstance(stdout, bytes):
        if len(stdout) > MAX_OUTPUT_BYTES:
            return PreflightResult(False, 'RUNTIME_PROBE_INVALID')
        try:
            stdout = stdout.decode('utf-8')
        except UnicodeDecodeError:
            return PreflightResult(False, 'RUNTIME_PROBE_INVALID')
    if not isinstance(stdout, str) or len(stdout.encode('utf-8')) > MAX_OUTPUT_BYTES:
        return PreflightResult(False, 'RUNTIME_PROBE_INVALID')
    try:
        data = json.loads(stdout, object_pairs_hook=_json_object_no_duplicates,
                          parse_constant=_reject_json_constant)
    except (ValueError, TypeError):
        return PreflightResult(False, 'RUNTIME_PROBE_INVALID')
    if not isinstance(data, dict) or type(data.get('state')) is not str or data['state'] not in {'PASS', 'FAIL'}:
        return PreflightResult(False, 'RUNTIME_PROBE_INVALID')
    if data['state'] == 'FAIL':
        reason = data.get('reason')
        if type(reason) is str and reason in {'RUNTIME_COMPONENT_MISSING', 'RUNTIME_IMPORT_FAILED'}:
            return PreflightResult(False, reason)
        return PreflightResult(False, 'RUNTIME_PROBE_INVALID')
    components = data.get('components')
    if not isinstance(components, dict):
        return PreflightResult(False, 'RUNTIME_COMPONENT_MISSING')
    for name in COMPONENTS:
        item = components.get(name)
        if not isinstance(item, dict) or not isinstance(item.get('version'), str) or not item['version'].strip():
            return PreflightResult(False, 'RUNTIME_COMPONENT_MISSING')
        if not _trusted_origin(item.get('origin'), name):
            return PreflightResult(False, 'RUNTIME_ORIGIN_UNTRUSTED')
    apis = data.get('apis')
    if not isinstance(apis, dict) or any(apis.get(name) is not True for name in REQUIRED_APIS):
        return PreflightResult(False, 'RUNTIME_API_UNAVAILABLE')
    cpu = data.get('cpu_operation')
    if not isinstance(cpu, dict) or cpu.get('ok') is not True or cpu.get('device') != 'cpu':
        return PreflightResult(False, 'RUNTIME_CPU_PROBE_FAILED')
    return PreflightResult(True, 'PASS', {
        'python': data.get('python'),
        'components': {name: {'version': components[name]['version'], 'origin': components[name]['origin']}
                       for name in COMPONENTS},
    })


def _effective_uid() -> int:
    return os.geteuid() if hasattr(os, 'geteuid') else -1


def _effective_gid() -> int:
    return os.getegid() if hasattr(os, 'getegid') else -1


def _valid_local_caller(uid: object, gid: object) -> bool:
    return (type(uid) is int and type(gid) is int and 1000 <= uid < 65534
            and 1 <= gid < 65534)


def check_runtime(caller_uid: int, caller_gid: int, *, popen=subprocess.Popen) -> PreflightResult:
    """Run the probe with a strict wall-time and stdout byte bound."""
    if not _valid_local_caller(caller_uid, caller_gid):
        return PreflightResult(False, 'RUNTIME_CALLER_INVALID')
    effective_uid, effective_gid = _effective_uid(), _effective_gid()
    if effective_uid != 0 and (effective_uid != caller_uid or effective_gid != caller_gid):
        return PreflightResult(False, 'RUNTIME_CALLER_INVALID')
    identity = ({'user': caller_uid, 'group': caller_gid, 'extra_groups': []}
                if effective_uid == 0 else {})
    try:
        process = popen(
            probe_argv(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, env=ENVIRONMENT, close_fds=True, **identity,
        )
    except OSError:
        return PreflightResult(False, 'RUNTIME_PROBE_UNAVAILABLE')

    output = bytearray()
    deadline = time.monotonic() + PROBE_TIMEOUT_SECONDS
    try:
        with process.stdout, selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    process.kill()
                    process.wait()
                    return PreflightResult(False, 'RUNTIME_PROBE_TIMEOUT')
                events = selector.select(min(remaining, 1.0))
                if events:
                    chunk = os.read(process.stdout.fileno(), min(4096, MAX_OUTPUT_BYTES + 1 - len(output)))
                    if not chunk:
                        break
                    output.extend(chunk)
                    if len(output) > MAX_OUTPUT_BYTES:
                        process.kill()
                        process.wait()
                        return PreflightResult(False, 'RUNTIME_PROBE_INVALID')
                elif process.poll() is not None:
                    # Selector reports EOF on the next pass; keep the loop bounded.
                    continue
        returncode = process.wait(timeout=max(0.1, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
        return PreflightResult(False, 'RUNTIME_PROBE_TIMEOUT')
    except OSError:
        process.kill()
        process.wait()
        return PreflightResult(False, 'RUNTIME_PROBE_FAILED')
    if returncode != 0:
        return PreflightResult(False, 'RUNTIME_PROBE_FAILED')
    return validate_output(bytes(output))

