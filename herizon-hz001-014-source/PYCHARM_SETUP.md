# PyCharm integration

## JE Horizon umbrella workspace — 2026-09-07

Open `E:\python_gpu\jarvis_staging\20260907\herizon-hz001-014-source`, not the
`li` subdirectory. The project name is `JE_horizon`. Its checked project
metadata attaches seven external product/platform modules:

1. `local-intelligence` → `E:\python_gpu\local_ai_farm`
2. `qovaryx` → `E:\vfai-x_3.5_9b`
3. `contractor-platform` → `E:\Lead_rescue`
4. `windows-file-intelligence` → `E:\WindowsFileIntelligence`
5. `jehorizon-web` → `E:\jehorizon-llc`
6. `python-gpu-platform` → curated CPU/GPU code roots under `E:\python_gpu`
7. `pyre-gpu` → the full runnable PyRe project at `E:\python-gpu-maximize`

The full project therefore contains eight modules including
`je-horizon-umbrella`. PyRe is the installable CPU/GPU execution harness; the
separate Python GPU Platform module exposes `benchmarks`,
`box_optimization`, `crunch_toolbox_v1`, `dualcompute`, `portable_core`,
`tools\auto_accel`, and `docs`. It does not attach all of `E:\python_gpu`,
because that would overlap and hide the separate Local Intelligence and JE
Horizon content roots. Top-level Python GPU launchers and their source paths
remain indexed in `.JE_horizon-roadmap\python-gpu` documentation.

The consolidated roadmap is `.JE_horizon-roadmap\MASTER_ROADMAP.md`. Current
trading/Rolex documents appear under the Qovaryx module at
`docs\rolex\ROLEX_COMPREHENSIVE`; outputs and evidence stay outside that
documentation tree.

Generated tournament fixtures, model weights, virtual environments, runtime
state, caches, logs, and build output are excluded from indexing. Exclusion is
an IDE performance boundary; it does not delete or relocate the underlying
files. See `docs\PROJECT_INDEX.md` for authority and current-status details.

## Current local-inference control surface — 2026-09-03

The user-level PyCharm 2026.2 External Tool **Local Inference** is installed in
`options/tools/External Tools.xml`. It runs
`C:\Users\user\.local\bin\li.cmd shell --cold --root $ProjectFileDir$`, so it opens
the same persistent `li` terminal in the active project without selecting or
loading a model. Restart PyCharm once, then use **Tools → External Tools → Local
Inference**. Re-run its safe, backup-making installer if a JetBrains profile is
recreated:

```powershell
powershell -NoProfile -File E:\python_gpu\local_ai_farm\scripts\install_pycharm_local_inference.ps1
```

That tool now opens the prompt-first full-screen terminal. Type normal prose and
press **Enter** to chat; `/help` shows slash commands, **Escape** cancels the
current response, and conversation history persists. The terminal starts cold
and does not select, load, stop, or evict a model merely because PyCharm opened
it. If PyCharm itself is unavailable, the same UI is available from PowerShell
with `li shell --cold --root E:\path\to\project`.

For the actual model API, use the authenticated local loopback gateway:
`http://127.0.0.1:8077/v1`. The shared operator catalog, projected through
`/v1/models` and `/v1/desktop/catalog`, is authoritative: Primary 1–5 starts
with Auto, while Advanced/Experimental 6–9 contains the recommended default,
`farm/current:qwen38-q2-16k`. Manual entries are explicit selections and never
Auto candidates. Do not infer availability from a raw tag or a historical
architecture table.

The terminal and Desktop have parity for catalog selection, projects,
conversations, bounded discovery, read-only audit, and lifecycle status. Use
`li project <safe-absolute-path-or-id>` to select a durable project; `li find
<description>` is Q-RAG-first with a bounded current fallback; `li audit <path>`
never executes the target. Project/file writes are separately explicit,
checkpointed, and atomic. `li new`, `li conversations`, and `li resume` preserve
the project association and actual model switch without loading a model.

Auto describes its selected route and may report one operational fallback.
Discovery reports its own truth, bounds, and mode; it must never be inferred
from routing fallback. `NOT_CHECKED` means unavailable, unrun, or malformed;
`PARTIAL` means a stated bound/persistence limitation; neither means the project
does not contain an answer.

The gateway exposes each architecture as an **OpenAI model name**. You pick a model in the IDE;
you are picking an *architecture*. When the tournament crowns a different topology, nothing here
changes — `server/gateway.py` owns that decision.

```
PyCharm  (Continue · Aider · Cline · AI Assistant · MCP)
   │  OpenAI-compatible HTTP  →  http://127.0.0.1:8077/v1
   ▼
LOCAL ORCHESTRATOR  (server/gateway.py, on the Ryzen's cores)
   ├── Router · Scheduler · Model pool
   ├── Git checkpoint manager · Tool sandbox · Test runner
   ├── Metrics recorder · Escalation controller
        ├── Local  → Ollama :11434  (4B-A · 4B-B · 7B · 14B · MoE)
        └── Cloud  → DeepSeek (cheap floor) · Anthropic · Gemini
```

The full 16 GiB of VRAM stays dedicated to weights; orchestration, tool execution, test runs and
grading all live on the CPU. That division is the design, not an accident.

## 1. Start the stack

```powershell
# Runtime (once per boot)
powershell -NoProfile -ExecutionPolicy Bypass -File E:\python_gpu\local_ai_farm\scripts\start_ollama.ps1

# Reclaim desktop VRAM before a heavy arm (see below — this matters more than you'd think)
powershell -NoProfile -ExecutionPolicy Bypass -File E:\python_gpu\local_ai_farm\scripts\reclaim_vram.ps1 -Report
```

```powershell
# Gateway (Windows; authoritative guarded launch and protected bearer setup)
powershell -NoProfile -File .\scripts\start_local_inference_gateway.ps1
```

## 2. Available models

Use only this current shared catalog. Friendly labels are primary; raw routes
are secondary exact identifiers. Lifecycle changes are authenticated and
explicit: Desktop requires a visible confirmation for Load selected, Unload
selected, or Unload all; CLI reports the same guarded managed-state receipt.
Tournament guards remain backend-authoritative.

| Number | Friendly model | Raw route | Availability |
|---|---|
| 1 | Auto — fastest qualified option | `farm/auto` | Available virtual policy route |
| 2 | Best overall quality — Qwen 3.6 27B, 16K | `farm/current:qwen36-q3-16k` | Available; sealed winner |
| 3 | Fast test-and-fix — Qwen 4B runs tests after edits | `farm/arm:arm25` | Available; WEAK evidence |
| 4 | Code and testing team — two 4B agents plus a 3B specialist | `farm/arm:arm12` | Available; WEAK evidence |
| 5 | Repository builder and reviewer — two 4B agents | `farm/arm:arm06` | Available; WEAK evidence |
| 6 | Manual quality alternative — Qwen 3.8 27B, 16K (Recommended default) | `farm/current:qwen38-q2-16k` | Available; manual only |
| 7 | Manual Gemma — measured family leader, not qualified | `ollama:hf.co/sakamakismile/gemma-4-12B-coder-fable5-composer2.5-GGUF:gemma-4-12B-coder-fable5-composer2.5-Q4_K_M` | Available; manual only |
| 8 | Manual Mistral — retained representative, not tournament-ranked | `ollama:hf.co/mradermacher/Mistral-Devstral-2507-CODER-Brainstorm20x-34B-i1-GGUF:Mistral-Devstral-2507-CODER-Brainstorm20x-34B.i1-Q2_K_S` | Available; manual only |
| 9 | Experimental two-model 7B team — manual only | `farm/experimental:parallel_2x7b` | Available; manual only, weak historical evidence |

## 3. Client configuration

### Gateway credential for external clients

The authenticated gateway does **not** accept a literal `local` API key. For
Continue, Aider, Cline/Roo, or a PyCharm integration, use the current
43-character supervisor-managed bearer stored locally in
`%APPDATA%\Local Intelligence\gateway.token`. Put that value only in the
client's protected credential/secret store or a session-scoped environment
variable managed outside this repository. Do not print it, paste it into a
shell history or checked-in configuration, or commit a copied token file. The
exact secret-reference syntax varies by client, so this guide intentionally
does not prescribe interpolation syntax that has not been verified here.

Electron is different: its **main process** reads the local token file for its
own authenticated loopback requests and never exposes the bearer to a renderer.
External clients must provide their own protected credential reference.

### Continue (`~/.continue/config.json`)
```json
{
  "models": [
    {"title": "Farm Auto", "provider": "openai", "model": "farm/auto",
     "apiBase": "http://127.0.0.1:8077/v1"},
    {"title": "Best overall quality — Qwen 3.6 27B, 16K", "provider": "openai", "model": "farm/current:qwen36-q3-16k",
     "apiBase": "http://127.0.0.1:8077/v1"},
    {"title": "Code and testing team", "provider": "openai", "model": "farm/arm:arm12",
     "apiBase": "http://127.0.0.1:8077/v1"}
  ]
}
```
Configure the bearer separately through Continue's secure credential mechanism;
do not add a literal key to this repository configuration example.
No low-latency tab-autocomplete route is documented here because this catalog
contains no separately evidence-qualified current option for that use.

### Aider
```bash
export OPENAI_API_BASE=http://127.0.0.1:8077/v1
# Supply OPENAI_API_KEY through your session's secret-management mechanism.
# Its value is the current supervisor-managed bearer; never put it in shell history or a profile.
aider --model openai/farm/auto
```
Use `farm/auto` by default. If an explicit selection is needed, use only an
available current catalog route such as `farm/arm:arm12` or
`farm/current:qwen36-q3-16k`; Aider still owns its own repair loop.

### Cline / Roo (VS Code-family, if used alongside)
Set provider **OpenAI Compatible**, Base URL `http://127.0.0.1:8077/v1`, model
`farm/auto`, and the current supervisor-managed bearer through the extension's
protected credential setting. Do not use `local` as a key or store the bearer
in a workspace file.

### PyCharm AI Assistant
2026.2 accepts a custom OpenAI-compatible endpoint under
*Settings → Tools → AI Assistant → Models → Add custom model*. Point it at
`http://127.0.0.1:8077/v1`, and enter the current supervisor-managed bearer
only through a protected IDE credential field if the integration provides one.
Do not save it in a project setting. If your build pins the provider list, use
Continue's JetBrains plugin instead — it is the more capable agent surface anyway.

### Direct Ollama (bypassing the farm)
`http://192.0.2.1:11434/v1` from WSL, `http://127.0.0.1:11434/v1` from Windows. Useful for
comparing a bare model against an architecture — but note that bypassing the gateway also bypasses
the sandbox, the checkpoints and the audit trail.

## Desktop packaging and test-only package verification

From `E:\python_gpu\local_ai_farm\desktop`, `npm run dist` builds the NSIS and
portable package. `scripts/install_local_intelligence_desktop.ps1` installs or
configures that package; `scripts/install_desktop_icon.ps1` repairs its native
shortcut. The production executable keeps the bearer in Electron main and starts
no model automatically.

The package E2E smoke is intentionally read-only. Set
`LOCAL_INTELLIGENCE_E2E_EXECUTABLE` to a specific `win-unpacked` or installed
`Local Intelligence.exe`, then run `npm run dist` followed by
`npm run test:e2e -- tests/e2e/app.spec.ts` against an already-running
authenticated local gateway. The packaged app ignores all E2E port/token/user-
data overrides; the smoke only observes health/layout/catalog/Inspector state
and never sends prompts or invokes lifecycle controls. The unpackaged suite is
the only one that uses an ephemeral fake gateway. A `win-unpacked` executable
from that `dist` output can be tested directly; an installed target must be
reinstalled or updated from the newly created package before its smoke.

## 4. Safety envelope — what the gateway enforces

- **Workspace root jail.** Every tool path resolves through `farm/sandbox.py`; symlinks are resolved
  *before* the containment check. Denials are logged and raised, never silently coerced. Allowed
  roots live in `allowed_roots.json` (defaults to `workspaces/` only — **add your project roots
  explicitly** before pointing the farm at real code).
- **Git checkpoint before any mutating batch.** Every request gets a restore point, returned in the
  response as `farm.checkpoint`. `POST /farm/rollback {"checkpoint": "..."}` undoes it.
  Non-git workspaces get a content-addressed tar snapshot instead.
- **Append-only tool audit.** `logs/tool_audit.jsonl` — timestamp, arm, model, tool, arguments,
  result hash, allow/deny. This is also the source for `invalid_tool_calls` and
  `unnecessary_modifications`: the safety log and the metric log are the same log.
- **Deny-by-default shell.** Allowlisted head tokens only, per pipeline segment; redirection
  rejected; no network commands at all; API-key-shaped env vars stripped from the child process.
- **Explicit escalation.** Cloud calls never happen implicitly. `POST /farm/escalate` records why
  it escalated and what it sent. `GET /farm/metrics` reports the live **cloud avoidance rate**.

## 5. The VRAM fact you will trip over

Measured 2026-08-27 on an idle desktop: **7,385 MiB of the 16,303 MiB card was held by desktop
apps** — Photos, five WebView2 instances, M365Copilot, OneDrive, PyCharm's own jcef helper —
leaving 8,611 MiB free. The 7B + 4B + 3B concurrent recipe needs ~10.4 GiB and **will not fit**
alongside a busy desktop at default settings.

Two mitigations, both real:
1. `scripts/reclaim_vram.ps1` closes the cheap offenders (never PyCharm, never your terminal) and
   writes a receipt to `logs/vram_reclaim.jsonl`.
2. The runtime can evict desktop allocations under pressure — Ollama reported 14.7 GiB *available*
   against nvidia-smi's 8.6 GiB *free*, and four models did in fact go co-resident at 12,506 MiB.
   But eviction is a paging event, not free, and it comes out of your desktop's responsiveness.

`GET /health` reports live VRAM so you can see which it is before dispatching a heavy arm.
