# Herizon offline developer environment

This Debian 13 based console environment is an early developer release. It provides bounded document inspection, offline retrieval, and local CPU trained assistance. It does not yet include a graphical desktop, installer, voice assets, or a qualified GPU training environment.

To inspect the running system, preview `herizon intent inspect system` and execute with `herizon intent --execute inspect system`. The measured snapshot contains kernel, Python, hostname, memory when available, disk space, and measurement time. The actual read goes through the capability broker and Intent Shell. Receipts are local observations, not cryptographic signatures.

Recovery: keep the original boot media and separate backups. This live developer image does not provide an installed-system upgrade or recovery guarantee. Its writable overlay and local receipt history are lost after shutdown unless you copy the evidence to durable storage.

Use `herizon ask recovery boot media` for current excerpts with path, line ranges, digest, and observation time. To select personal files, put global options before the command: `herizon --root /home/herizon/Documents ask backups`. Each collection is bounded to 512 regular UTF-8 text documents and 16 MiB total, with a 256 KiB per-file bound. Symlinks, hidden paths, and files named secrets, credentials, passwords, or tokens are excluded. Narrow the selected directory if it exceeds these limits.

Use an exact relative filename for inspection: `herizon --root /home/herizon/Documents intent read notes.txt`, followed by the same command with `--execute`. File identity is checked again before dispatch and after the read. Unknown actions and stale targets fail without claiming success. Arbitrary shell commands are not part of the intent capability set.

`herizon test` exercises retrieval, real broker reads and receipts, stale evidence, refusals, and measured status. It exits unsuccessfully if a required check fails. `herizon status` distinguishes available model assets from models loaded in the current process and reports optional resource/GPU components as unqualified.

The image includes twelve learned advisory classifier outputs sharing one encoder and a separate grounded answer model. `herizon ask <question>` retrieves fresh local citations, evaluates narrow evidence, and shows a model answer candidate only when it matches the supplied source text. Missing models, unsupported answers, and long evidence cause visible abstention; source excerpts remain usable. Scores are uncalibrated. These models passed a narrow synthetic development benchmark, which was exposed during iteration; they are not qualified for unrestricted production use. The error head's missing-target recall was 50%.

`herizon intent <request>` adds intent and plan advice to the deterministic preview. Execution still needs `--execute` and an exact registered read. `herizon diagnose <error text>` offers error/recovery suggestions; registered typed faults remain authoritative. `herizon compatibility <description>` offers route advice without qualifying an app or admitting a route. `herizon analyze --context <text> <query>` exposes document, entity and the other classifiers as advisory predictions.

Use `herizon --root /home/herizon/Documents autofill --field Email --field Phone contacts` for sourced field previews. Regex validates the candidate type, deterministic field hints and trained matching must agree, competing values abstain, and secrets are excluded. This command does not submit forms. Optional `--qrag` uses an existing loopback service and re-reads paths inside selected roots; no service is started. The built-in local RAG works without that service. `herizon shell` retains lazily loaded CPU models across commands. Global `--model-registry` explicitly selects a local registry; installed commands default to /opt/herizon/models/registry.json.

The developer live account is herizon with password herizon and passwordless sudo. Use this build in a disposable offline VM while desktop, installation, security hardening, updates, recovery, and hardware qualification are developed.
