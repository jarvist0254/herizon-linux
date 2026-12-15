# Local AI Agent Farm — RTX 5070 Ti (16 GB)

An empirical tournament: **do several small models cooperating beat one large model inside 16 GB?**

Start with **[FINDINGS.md](FINDINGS.md)** — the answer so far, every number traceable to `results/`.

---

## The short answer

| | |
|---|---|
| **Best single arm** | a **4B** with a test-driven repair loop — solves 8/12 screening tasks at 4,316 MiB |
| **Model vs topology** | both necessary, neither sufficient. Same loop: `coder-7b` 0/11, `qwen35-4b` 7/11. Same model: 14B alone 2/11, 14B + tests 4/12 |
| **Routing is worth** | **17%** — perfect routing adds 2 tasks over always picking the best arm |
| **Quantize to** | **Q3_K_M (3.5 bpw)**. `f16` costs 3.5× the VRAM for **+0.00** tool-call exactness |
| **Sparse MoE** | 8.75 tok/s vs a dense 4B's 161. **PCIe binds, not the CPU** |
| **VRAM planning** | **KV geometry, not parameter count** — a 0.6B router costs more at 32K than the 7.6B anchor |

---

## Running it

```bash
# 1. runtime (once per boot)
powershell -NoProfile -File E:\python_gpu\local_ai_farm\scripts\start_ollama.ps1

# 2. everything checkable without a GPU — tests, report refresh, findings + retraction audits
bash scripts/audit_all.sh

# 3. the tournament (resumable; every cell is config-hash keyed)
python3 -m farm.bench.runner --arms every --tasks all --repeats 1 \
  --contexts 16384 --vram-state dirty --ctx-per-arm --retry-on-overflow \
  --out results/tournament.jsonl --timeout-scale 0.35

# 4. the IDE backend (Windows; guarded launch and protected bearer setup)
powershell -NoProfile -File .\scripts\start_local_inference_gateway.ps1
```

The native Windows client lives in `desktop/`. Run `npm run dist` there to build
the NSIS and portable applications. It opens without browser chrome, keeps the
gateway bearer in Electron main, and never loads or evicts a model automatically.
External OpenAI-compatible clients are different: use the current
supervisor-managed bearer from `%APPDATA%\Local Intelligence\gateway.token`
through that client's protected credential store or a session-scoped secret
environment variable. Never use a literal `local` key, print the bearer, or
commit it to a configuration file.

### Local Intelligence operator surface

The implemented assistant is project-aware across Desktop, CLI, and the
terminal. Its catalog is numbered continuously **1–9**: Primary **1–5** plus
Advanced/Experimental **6–9**. Qwen 3.8 (choice 6) is the default and
recommended manual route; Auto remains choice 1. Friendly labels are primary;
raw routes and tags stay technical. Select with `li auto`, `li models`,
`li model <number-or-name>`, or the accepted `li models <number-or-name>` alias
to switch models: numbered selections unload previous Local Intelligence
models, load the chosen model/team, and save the selection only after verification.
Inside chat, `models 9`, `li models 9`, `/models 9`, and `/li models 9` work too.
Desktop model selection uses the same switch operation. `li models` only lists;
Auto defers its model choice until a prompt arrives. Explicit unload controls remain guarded.
The authenticated gateway remains the authority for tournament refusals.

Desktop and terminal chat use a bounded, tool-free conversation mode. A team
uses its selected components to draft and refine the reply; it does not run an
engineering recipe or a tournament for a greeting. Conversational models stay
warm between turns. File operations and reviewed audits retain their separate
sandboxed workflows. Chat-mode results are not tournament evidence.

Reopen terminals that were already running when an update was installed: they
retain their imported Python code. Re-selecting a resident model with the same
context reuses its weights. A cold 27B load still takes tens of seconds on this
machine; the UI shows loading and remains responsive. Long replies have a 4096
token output allowance; reaching the limit is reported rather than silently
presented as completion. Oversized multi-model context is refused before the
runtime can silently discard earlier instructions.

Projects, conversations, model switches, verified discovery citations, file
receipts, and checkpoints are durable. `li project`, `li find`, and `li audit`
share the same bounded services as Desktop. Auto may show one routing fallback;
it is distinct from discovery mode. Discovery records safe bounds and a known
source mode (`qrag_current`, `manifest_then_live`, `manifest_current`, or
`live_current`). `NOT_CHECKED` is an honest unavailable/unrun/malformed state,
not an absence claim; `PARTIAL` identifies an explicit bound or persistence
limitation.

For a read-only packaged smoke, run `npm run dist` first, then set
`LOCAL_INTELLIGENCE_E2E_EXECUTABLE` to either the unpacked or installed
`Local Intelligence.exe`, then run `npm run test:e2e -- tests/e2e/app.spec.ts`
inside `desktop/` against the already-running authenticated local gateway. The
package ignores E2E port/token/user-data overrides; the smoke does not send
prompts, change model/project/conversation state, or touch lifecycle controls.
The separate unpackaged suite uses the ephemeral fake gateway. A fresh
`win-unpacked` executable may be tested directly after `dist`; test an installed
target only after reinstalling or updating it from those new package bytes.

For a terminal-first workflow, run `li shell --cold` (or the PyCharm External
Tool named **Local Inference**). A real TTY opens the full-screen Textual client:
plain text chats immediately, prior conversations restore automatically,
responses stream, **Escape** cancels, and `/help` lists the explicit slash
commands. Pipes and automation retain the legacy plain-output fallback.

**The GPU is the constraint.** A busy desktop blocks everything — see *Operational realities*.

---

## Documents, in reading order

| file | what it is |
|---|---|
| **FINDINGS.md** | the results. Start here. |
| `results/REPORT.md` | generated per-run: integrity warnings → normalisations → diagnostics → results |
| `results/ROUTING_POLICY_DPE.md` | the fitted policy: one default, two exceptions, two escalations |
| `SPEC.md` | the contract, plus **81 amendments** — every correction, with what it invalidated |
| `PLAN.md` | phases and their *measured* definitions of done |
| `LOOP_STATE.md` | 80 iterations, newest first. What was done and why. |
| `HARNESS_FREEZE.md` | what may still be changed, and what a change now costs |
| `MODEL_DOSSIER.md` | model provenance; every vendor number tagged `SELF_REPORTED` |
| `PYCHARM_SETUP.md` | Continue / Aider / Cline configs, sandbox, checkpoints |

---

## Operational realities

**One card, three claimants.** The tournament, the IDE backend and the desktop compete for 16 GB.

- tournament + IDE **can** share — the runner evicts between cells, so the gateway waits ~one cell
  (`vram_wait_s`, default 90 s) and then runs
- a **browser cannot** share. Measured: the desktop grew to 14,900 MiB and every arm was refused.
  `scripts/vram_gate.sh` pauses the runner rather than burning cells, and resumes automatically
- `scripts/reclaim_vram.ps1` frees the desktop's share. It is never called automatically — closing
  someone's browser for a benchmark is their call

**Nothing is lost to a pause.** Cells are config-hash keyed; a stopped runner resumes where it was.

---

## What is measured, and what is not

**Measured:** context sweep + per-arm floors · precision weight axis (10 rungs, q2_K→f16) ·
tool-call battery · sparse MoE with PCIe/CPU · LEGACY_SLATE control across 6 topologies ·
routing policy · Pareto front with S/s, S/GB, S/kTok, S/GPU-min, S/Wh, CAR · gateway serving
`farm/auto`.

**Not measured:**

| | |
|---|---|
| full 30-task grid | 11 of 31 competitor arms have data; ~27 GPU-hours remain |
| `n=3` repeats | **every figure is `n=1` and labelled `PROVISIONAL`** |
| cloud escalation success path | wired and denial-tested; needs a funded DeepSeek account |
| CAR | degenerate while nothing escalates — currently identical to success rate |
| KV-quant axis | one rung settled; re-run queued |

---

## The thing this project kept learning

Eight distinct instrument defects, all the same shape: **a condition that occurred, was recordable,
and was folded into an optimistic number.**

`/v1` silently dropping `num_ctx` · attributable VRAM collapsing to 0 · `ctx_override` write-only ·
overflow reported `OK` · an outage counted as cloud avoidance · retries counted as extra samples ·
the planner sizing arms it was not running · a KV reading below the model's own weight floor.

They share a direction. **Anything that makes a result look better deserves the scrutiny a wrong-looking
result gets automatically** — and gets it last, because nothing downstream complains.

The rule that caught all of them: **a number is measured only when something independent of the
writer confirms it.** `scripts/audit_all.sh` is that rule, automated as far as it goes — and it
reports its own coverage rather than claiming completeness.
