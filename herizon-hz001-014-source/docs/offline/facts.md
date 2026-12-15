# Herizon candidate facts

Release decision: prepare version 1.2.0 as a candidate. The current candidate ISO and source-manifest identity are recorded in the current release qualification record; the R11 1.2.0-rc1 ISO is historical diagnostic evidence, not the current candidate.
Base platform and distribution: The console is based on Debian 13.
Desktop: Xfce. Installer: Calamares, with actual installed qualification tracked per candidate and firmware path.
Inference target: local CPU. No GPU performance or universal-hardware claim is qualified.
Model inventory: 13 trained output entries in the registry across two distinct parameter sets; a separate route extension provides one additional advisory output surface. The separate Qwen3-0.6B Q8_0 controller is not part of that registry count. These are inventory facts, not a production-quality result.
Approved revised behavior: assistance core and chat available by default; chat visibility independent from the explicit privacy/resource pause. This architecture is present in the current candidate ISO. Guest installation and qualification results remain candidate-specific; consult the current release qualification record. Source tests and the R11 GTK render prototype are not installed-system acceptance.
Filesystem assistance design bounds: 10,000 regular files/root, 1 MiB/text file, 128 MiB text/root, depth 32, two concurrent readers, 30-second reconciliation slice. Selected roots only; incomplete work must remain visibly partial.
Package selection: 226 direct Debian package selections, 30 core and 196 optional across ten packs; dependency packages are additional.
Publisher tools: uv, Ruff, Nuclei and Trivy, pinned with release hashes and license notices.
Network for shipped model inference: not required by the documented CPU-local design. This does not imply a currently qualified model response.
Installed-state persistence: designed for the installed ext4 filesystem; actual revised-architecture persistence acceptance remains pending.
Account onboarding: installer-selected username and a required installation password for first desktop sign-in; first-login setup then recommends a final password and offers an explicitly acknowledged password-free local administrator mode.
Updates: signed Herizon APT packaging is part of the design. Production endpoint activation and anonymous hosted verification remain pending.
Visual qualification: R11 failed the measured focus-contrast gate; two independent scores strictly above 9.00 are pending on a new final candidate.
Release qualification: NOT COMPLETE. Do not label this candidate stable or announce a release until every required gate passes.
