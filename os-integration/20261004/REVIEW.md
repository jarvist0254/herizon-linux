# Whole-milestone senior code review

Reviewed range: `41952fb..80a77e7`, exclusively.
Reviewer scope: read-only source/history/evidence review; no source, index, HEAD, branch, VM, service, model, or other artifact mutations. This report is the sole written artifact.

## Strengths

- Model predictions remain advisory. `OSAssistant.intent()` submits the original operator query to the deterministic planner, and neither compatibility predictions nor inferred plan families create authority. Actual broker execution receipts remain unchanged by advice.
- Grounded output requires a contiguous excerpt from supplied evidence. Both answer citations and general evidence are checked again after inference; field previews similarly withdraw suggestions when their cited file identity changes.
- Required model component files, path traversal, malformed registries, digest failures, local-only loading, safetensors, explicit CPU behavior, prompt overflow, and truncated support predictions have concrete protections and focused regressions.
- The guest acceptance path exercises installed CLI behavior, all twelve classifier labels, the separate generated answer, sourced fields, refused mutation, current citations, and actual saved broker receipts. The verifier checks firmware, no NIC, real live boot, and captured source/model registry hashes.
- Qualification limits are unusually clear: two parameter sets, thirteen outputs, synthetic development evidence, uncalibrated scores, and the measured missing-target weakness are disclosed.

## Issues

### Critical (Must Fix)

None found.

### Important (Should Fix)

1. **Exporter can overwrite files outside its destination before rejecting a malformed manifest.**

   Locations: `scripts/export_os_models.py:22`, `scripts/export_os_models.py:26`, `scripts/export_os_models.py:31`, `scripts/export_os_models.py:43`, `scripts/export_os_models.py:45`, `scripts/export_os_models.py:54`.

   The exporter converts manifest entries into ordinary `Path` values and checks only their source digest. It then creates directories and copies files using those unvalidated entries. `ModelAssets.load()` rejects traversal only after the copies have happened. The grounded checkpoint-directory check does not constrain the individual filenames inside its `files` mapping. Checking that the export directory does not already exist also does not protect siblings or ancestors from these escaped writes.

   Reproduction: in a disposable fixture, put an entry `../../escaped.txt` with the matching source digest into semantic `INFERENCE_BUNDLE.json`. Supply the other pointer manifests and call `export(semantic, grounded, output)`. The first copy can target `output/semantic/../../escaped.txt`, outside `output`, before the generated registry is rejected. A pre-existing sibling destination can therefore be overwritten. The same issue exists for grounded file entries. Absolute entries and non-allowlisted files also need preflight rejection.

   I reproduced the actual exporter control flow in memory, replacing directory creation and copying with mocks. Captured copy destination:

   ```text
   review-output\export\semantic\..\..\escaped.txt
   resolved: <workspace>\review-output\escaped.txt
   ```

   No reproduction files were created. Execution reached `copyfile` before any registry validation.

   Fix: preflight the complete manifest before creating/copying output. Normalize the intentionally supported Windows manifest separators, then validate every relative component, reject absolute/drive/traversal paths, enforce the selected inference asset allowlist, and verify resolved source containment and destination containment. Preserve the intended semantic checkpoint-to-`model.safetensors` mapping explicitly. Add negative exporter regressions for both components, including a pre-existing sibling sentinel whose bytes must remain unchanged, and assert no copy occurs for any invalid manifest.

### Minor (Nice to Have)

1. **Default intent previews hide all new trained advice, including degraded-model status.**

   Locations: `li/herizon_cli.py:40`, `li/herizon_cli.py:47`, `li/herizon_cli.py:110`; documentation: `docs/offline/guide.md:17`.

   `main()` adds `head_advice` to a preview, but the normal text renderer only prints the deterministic reason, steps and fault. Consequently the documented `herizon intent <request>` workflow and normal interactive shell show neither intent/plan predictions nor an unavailable-model notice. The information is accessible through `--json`, so the underlying functionality and refusal boundary still work.

   Reproduction: render a prepared result with `head_advice={'state':'DEGRADED','reason':'ValueError'}` and `as_json=False`. The captured output contains neither `DEGRADED` nor the reason; confident advisory predictions are dropped by the same branch.

   Fix: print a concise advisory annotation or degraded notice in the preview branch, clearly preserving the deterministic plan's authority. Add a text-render regression for both available and unavailable advice.

2. **Status continues to advertise thirteen available outputs after a known model-load failure.**

   Locations: `li/os_assistant.py:20`, `li/os_assistant.py:23`, `li/os_assistant.py:60`; `li/herizon_cli.py:161`.

   Structural registry loading populates `assets` without digest verification, as expected for lazy loading. However, a later failed semantic load leaves `assets` populated, and `status()` derives availability exclusively from that object. In the retained interactive shell, a corrupt selected weight can produce a degraded `ask`, followed by `status` reporting `AVAILABLE`, thirteen available outputs, and trained advisory mode alongside `problem='ValueError'`. This is contradictory diagnostic information, though retrieval itself correctly falls back.

   Reproduction: start with a structurally valid registry and corrupt a weight, invoke analysis to hit digest failure, then request status using the same assistant. I also reproduced the status calculation in memory with the corresponding post-failure state: `AVAILABLE`, thirteen outputs, zero loaded models, empty verified components, and `problem='ValueError'`.

   Fix: distinguish registered/unverified assets, successfully loaded components, and component load failures. Report degraded availability after a known model load failure; do not treat an unrelated invalid query/head as a component failure. Test the retained-shell transition, including recovery if supported.

## Review focus assessment

1. Runtime registry omission and traversal: required files and path containment are enforced before model construction/loading; malformed registries fall back. Export preparation has the separate Important escaped-write flaw above.
2. Changed evidence or hallucinated output: current digest/line/text checks and exact excerpt matching are correctly placed after inference. The tests include withdrawal of generated answers, their citations, evidence advice, and stale field suggestions.
3. Confident unsafe predictions: original typed planning and explicit false authority/route-admission fields preserve refusal. No model-to-effect path was found.
4. Long prompt/evidence: grounded prompt construction rejects overflow without truncation; truncated semantic support cannot approve generation. Original citations remain available.
5. Offline live delivery: actual r2 BIOS and EFI verifier receipts were read and both record PASS for ISO SHA-256 `6b197aa09d67083b8d8d432743e6a8f7109002602efde767b71018aef9461d8f`, with owned VMs stopped. These are historical candidate results, not acceptance of the eventual fixed final image.

## Validation and limits

Read all changed implementation, test, guide, boot configuration, and packaging logic in the task range, plus relevant existing `OfflineRuntime`, citation verification and field suggestion code. Inspected the selected registry/config and earlier real VM receipts. Confirmed the task-owned implementation paths had no working-tree differences from reviewed head at the time of inspection; unrelated staged/dirty files were not reviewed or altered.

Independently executed only read-only in-memory reproductions of exporter control flow, intent rendering, and status calculation with `python -B`. Did not run the filesystem-writing pytest suite or model inference under this review's no-mutation/no-GPU constraints. Read `focused-final.log`, which records **88 passed, 1 warning in 8.12s**; that is executor-provided test evidence, not an independent rerun. No network calls, model loads, VM operations, or service operations were performed.

## Declined to judge

- Final rebuilt ISO acceptance: the final source capture/build and post-fix BIOS/UEFI boots are explicitly pending; earlier candidate receipts cannot establish that result.
- Broad production language accuracy, calibration, robustness to all misleading source wording, and independent benchmark quality: the supplied development-only qualification explicitly limits those claims; exact excerpt matching does not prove semantic correctness.
- GPU inference/training, physical hardware, graphical desktop, installation, durable overlay persistence, updates and recovery guarantees: explicitly outside this console/live CPU milestone, and no such new capability is claimed.
- Unrelated pre-existing dirty source and twenty staged IDE files: outside the authorized review range; preserved.
- Resistance to a privileged actor actively rewriting model files between verification and library loading, or replacing the registry itself: no immutable storage/authenticity boundary is claimed, and the shipped offline root-owned asset arrangement was not dynamically adversarially qualified here.
- Optional Hugging Face sidecar/config indirection behavior beyond the inspected selected asset set: not dynamically exercised; this review establishes the explicit registry checks and the selected local load paths, not a general adversarial audit of Transformers internals.
- Reproducible dependency resolution and upstream legal-license completeness beyond included notices/package receipts: the builder pins primary inference packages and records wheels/packages, but this review neither independently rebuilt dependencies nor performed a legal review.

## Recommendations

Fix the exporter before final delivery, preferably in the same bounded pass as the two visibility defects. Keep the targeted negative regression evidence. Re-capture any changed shipped source, rebuild the final image, and require fresh no-NIC BIOS and EFI receipts matching that image and its captured source/model registry hashes.

## Assessment

**Ready to merge? With fixes.**

**Verdict: REQUEST CHANGES. Confidence: HIGH for the reported findings.**

The advisory runtime and current-evidence boundary are solid for the declared developer scope. The exporter can perform unintended host writes before its safety validation, so the milestone should not be considered complete until that Important finding is fixed and the final artifact is verified.
