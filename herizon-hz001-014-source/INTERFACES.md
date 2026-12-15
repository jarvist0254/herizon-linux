# INTERFACES — the contract every module builds against

Frozen 2026-08-27. Modules are written by independent agents; **this file is the only shared
assumption.** If a module needs something not here, it adds it here first.

Project root: `E:\python_gpu\local_ai_farm` (WSL: `/mnt/e/python_gpu/local_ai_farm`).
Python: WSL `python3` (3.12). Import root is the project dir; everything is `from farm.X import Y`.

## Already built (do not rewrite)

### `farm/config.py`
- `MODELS: dict[str, ModelSpec]` — keys: `router-0.6b router-1.7b smol-1.7b coder-3b llama-3b
  qwen3-4b gemma-4b coder-7b qwen3-8b coder-14b moe-30b-a3b`
- `ModelSpec` fields: `key tag tier params_b weights_mib ctx_default tools reasoning role_hints notes`;
  methods `kv_mib(ctx)`, `footprint_mib(ctx)`
- `OLLAMA_HOST` (auto-detects the WSL→Windows gateway), `OLLAMA_BASE_URL`
- `ROOT RUNTIME_DIR LOG_DIR RESULTS_DIR WORKSPACE_DIR`
- `GPU_TOTAL_MIB=16303`, `VRAM_SAFETY_MIB`, `VRAM_CEILING_MIB`, `CLOUD_LADDER`
- `ANCHOR_7B='coder-7b'`, `ANCHOR_SMALL_A='coder-3b'`, `ANCHOR_SMALL_B='qwen3-4b'`

### `farm/telemetry.py`
- `gpu_sample() -> (used_mib, free_mib, util_pct)`; `free_vram_mib() -> int`
- `Sampler(interval=0.5, baseline_vram=None)` — context manager, `.summary()` returns
  `{wall_s, vram_mib:{peak,avg}, gpu_util_pct:{peak,avg}, cpu_pct:{peak,avg}, samples,
    vram_baseline_mib, vram_attributable_mib:{peak,avg}}`

### `farm/runtime.py`
- `serve()`, `server_up()`, `loaded_models()`, `installed_tags()`, `pull(tag)`,
  `ensure_models(keys)`, `stop_all_models()`
- `plan_fits(keys, ctx_override=None) -> (bool, detail)`; `require_fit(keys) -> detail`; `VRAMError`

## To build — exact signatures

### `farm/sandbox.py`
```python
class Sandbox:
    def __init__(self, root: Path, audit_path: Path, *, allow_write=True, allow_shell=True): ...
    def resolve(self, rel: str) -> Path        # raises SandboxError outside root (symlinks resolved)
    def checkpoint(self, label: str) -> str    # git commit/stash sha, or snapshot id; idempotent
    def rollback(self, ckpt: str) -> None
    def audit(self, **fields) -> None          # append-only JSONL line
    @property
    def touched(self) -> set[str]              # rel paths written this session
class SandboxError(RuntimeError): ...
```

### `farm/tools.py`
```python
TOOLS: list[dict]                 # OpenAI tool schemas
def dispatch(name: str, args: dict, sb: Sandbox) -> ToolResult
@dataclass
class ToolResult:
    ok: bool; content: str; error: str | None = None; meta: dict = field(default_factory=dict)
```
Tool set: `read_file(path, start?, end?)`, `list_dir(path, depth?)`, `grep(pattern, path?, glob?)`,
`write_file(path, content)`, `edit_file(path, old, new)`, `run_pytest(target?, k?)`,
`run_shell(cmd)` (allowlist), `finish(answer)`.
Every call goes through `sb.audit(...)`. Unknown tool name → `ToolResult(ok=False, error='unknown_tool')`
and is counted as an invalid tool call, never raised.

### `farm/client.py`
```python
@dataclass
class GenStats:
    input_tokens:int; output_tokens:int; ttft_ms:float; wall_s:float
    gen_tok_s:float; model:str; num_ctx:int; invocations:int=1
    invalid_tool_calls:int=0; ctx_consumed:int=0
class LocalClient:
    def __init__(self, model_key: str, *, num_ctx=None, temperature=0.2, keep_alive="10m"): ...
    async def chat(self, messages, tools=None, **kw) -> tuple[dict, GenStats]
    async def agent_loop(self, system, task, sb, *, max_steps=20, tools=None
                         ) -> tuple[str, GenStats, list[dict]]   # (answer, stats, transcript)
class CloudClient(LocalClient): ...   # walks config.CLOUD_LADDER
```
Ollama specifics: POST `{OLLAMA_BASE_URL}/chat/completions`; pass
`options={"num_ctx":N,"temperature":t}` and `keep_alive` via the native `/api/chat` when the OpenAI
route drops them. `GenStats` must be real, never estimated — read `prompt_eval_count`/`eval_count`.

### `farm/recipes/base.py`  — BUILT 2026-08-27
```python
@dataclass
class RecipeResult:
    answer: str; success: bool | None; stats: list[GenStats]; transcript: list[dict]
    telemetry: dict; models: list[str]; residency: str; notes: dict
    dense: bool = True                      # ADDED: SPEC 4.2 sparse firewall
    # derived properties: model_invocations input_tokens output_tokens wall_s
    #                     vram_peak_mib per_model summary()
class Recipe:
    id: str; name: str; question: str; compare_to: tuple[str, ...]
    residency: str          # 'concurrent'|'sequential'|'hybrid'
    dense: bool = True
    default_slots: dict[str, str]                  # role -> config.MODELS key
    distinct_roles: tuple[tuple[str, ...], ...]    # SPEC 9.3 guard groups
    allow_self_review: bool = False                # arm 2 / TDR only
    def __init__(self, slots: dict[str, str] | None = None, *, id=None, name=None,
                 ctx_override: dict[str, int] | None = None): ...
    @property
    def models(self) -> list[str]                  # DEDUPLICATED slot values
    def with_slots(self, **slots) -> Recipe        # relineage in one line (SPEC 2)
    def repair_model(self) -> str                  # which slot TDR hands failures to
    def pinned_models(self) -> list[str]           # hybrid arms only
    async def run(self, task, sb) -> RecipeResult  # FINAL — do not override
    async def execute(self, ctx: RunContext) -> str   # the arm body; subclasses implement
```
`run()` is a template method and is the measurement envelope: `require_fit` first,
free-VRAM-at-admission into notes, everything inside one `telemetry.Sampler`, every
`GenStats` appended individually, `stop_all_models()` on exit unless `residency=='hybrid'`.
Arms implement `execute(ctx)` only. Timeouts and exceptions inside `execute` are
RECORDED in `notes` and return the best partial answer — never a missing row (SPEC 9.5).

Also exported from `farm.recipes`:
`RECIPES: dict[str, Recipe]` (30 = arm01..arm25 + arm01/05/08/19/23-tdr), `CLASSES`
(the 11 SPEC 10.4 reporting classes), `TDR(base_recipe, max_rounds=3)`,
`parse_pytest_failures(text) -> list[TestFailure]`, `failure_digest(failures)`,
`RunContext`, `Agent`, `SelfCertificationError`, `ResidencyError`,
`dense_arms()`, `sparse_arms()`, `get(id)`, `manifest()`.

`base.wait_for_vram_release()` — poll nvidia-smi until free VRAM stops rising.
The runner MUST call it between arms: `stop_all_models()` returns before the driver
releases, and an admission gate fired in that window refuses an arm that fits
(measured: 4,481 MiB at t+0.5 s vs 14,267 MiB at t+4 s). Never called inside the
measured path — a fixed nap there would inflate `swap_s`.

### Extensions this layer needed (additive, nothing broken)

1. **`RecipeResult.dense: bool`** — SPEC 4.2 requires sparse results never be averaged
   into the dense leaderboard. The flag rides on the RESULT so a serialised row carries
   its own exclusion and a later report cannot re-merge it.
2. **`LocalClient.chat(**kw)` pass-through is load-bearing.** Recipes send `format=`
   (an Ollama JSON schema) and `think=False` through it. MEASURED: qwen3-4b asked
   politely for router JSON spent its entire 200-token budget inside `<think>` and
   returned an EMPTY string; the same call with `format` + `think=False` answered
   correctly in 51 tokens. Router components therefore CONSTRAIN the decode.
   `think` is only ever sent to models whose `ModelSpec.reasoning` is True.
3. **`keep_alive` is `str | int`.** Sequential arms pass `0`, arm 23 passes `-1`.
   Already true in `client.py`; recorded here because the frozen block said `str`.
4. **Stats granularity.** `LocalClient.agent_loop` returns ONE merged `GenStats` for the
   whole loop. Recipes store it as a single entry that still carries `invocations`/`steps`,
   so `model_invocations` and per-model attribution stay exact; the per-turn split is not
   recoverable. Flagged in `notes['stats_granularity']` so no report assumes 1 entry = 1 call.
5. **Task is duck-typed** (`.id .prompt .max_steps .timeout_s`), so `farm/bench/tasks.py`
   can land after the recipes without an import cycle.

### `farm/bench/tasks.py`
```python
@dataclass
class Task:
    id: str; domain: str; prompt: str; workspace: str   # fixture dir name under workspaces/
    grade: Callable[[Sandbox, str], "Grade"]            # (sandbox, answer) -> Grade
    max_steps: int = 20; timeout_s: int = 600; reference_files: tuple[str, ...] = ()
@dataclass
class Grade:
    success: bool; partial: float; test_pass_rate: float | None
    regressions: int; hallucinated: int; unnecessary_mods: int; detail: str
TASKS: list[Task]   # exactly 30, 5 per domain
def make_fixture(task: Task) -> Path   # materialise a clean copy under workspaces/_run/<taskid>
```
Domains: `repo_understanding coding debugging refactoring testing operations`.

### `server/gateway.py`
FastAPI, OpenAI-compatible. `GET /v1/models` lists each recipe as `farm/<recipe-id>`;
`POST /v1/chat/completions` runs that recipe and streams. Also `GET /farm/metrics`,
`POST /farm/escalate`.

---

## Amendment 1 — landed modules (2026-08-27)

### `farm/sandbox.py` ✅ LANDED (43 tests green)
Additive to the frozen signature; nothing changed. Extra surface:
- `denials: int`, `hallucinated_paths: set[str]`
- `note_write(path) -> str`, `note_missing(rel)` — recording entry points; `touched` and
  `hallucinated_paths` are read-only to consumers, so tools needs these
- `relpath(p)`, `require_write(rel)`, `require_shell(cmd)`, `is_git`, `metrics()` —
  `metrics()` hands the grader the safety slice of the scorecard in one call
- module-level `utc_now()`

**Behaviours downstream code must know:**
1. Git checkpointing is used **only when `root` is the git toplevel**. A root *inside* a larger
   repo falls back to tar, because `git add -A` from a subdir would stage the parent repo and
   rollback could clobber files outside the jail.
2. Checkpoints are content-addressed and idempotent; git ones are pinned under
   `refs/farm/ckpt/<sha>` so gc cannot eat them mid-tournament.
3. Tar checkpoints land in `<root>/../_ckpt/` — i.e. `workspaces/_run/_ckpt/`, deliberately
   outside the jail. **Fixture cleaners must know this directory exists.**
4. `rollback()` clears `touched` — otherwise a restored tree would still be charged
   `unnecessary_modifications`. Failed mutations never enter `touched` at all.

### `farm/tools.py` ✅ LANDED
- `TOOL_NAMES`, `tools_for(*, allow_write, allow_shell)`, `SHELL_ALLOWLIST`, `SHELL_DENYLIST`,
  `MAX_OUTPUT_BYTES`
- **Withholding a schema beats denying the call**: a read-only arm never sees `write_file`, so its
  `invalid_tool_calls` measures competence rather than configuration. Recipes must use
  `tools_for(...)` rather than the flat `TOOLS` list when an arm is read-only.
- Shell: pipes allowed with **every segment's head token** allowlist-checked independently;
  redirection rejected outright (a redirect target bypasses `resolve()`); denylist checked *before*
  the allowlist; `Path(tok).name` used so `/usr/bin/curl` is caught; API-key-shaped env vars
  stripped from the child environment because `python3` is allowlisted and transcripts are archived.
- **`run_pytest` returns `ok=True` on a failing suite.** Counts come from parsing the summary line,
  never the exit code — exit 1 collapses "1 of 40 failed" and "40 of 40 failed" into one value, and
  a metric that cannot tell those apart is useless even as a diagnostic. **`test_pass_rate` is NOT a
  headline metric** (SPEC §15: it is never reported as a headline number and never enters a derived
  ratio — a green suite is the default state of a repository nobody touched). The parsing still has
  to be exact, because a diagnostic that collapses its two extremes diagnoses nothing.
  `ok=False` only when pytest itself could not run.
