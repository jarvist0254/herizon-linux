# Herizon portfolio — current entry point

**Current checkpoint (2026-10-09): release goal PAUSED; product release remains OPEN / not ready. Installed acceptance is 6/40 and blind visual approvals are 0/2.** The guests remain on the older 04d ISO; source commit `8f56d256c864ec821f2b5a1ad56681fcd536726e` has 251 shipping ABI tests but is not thereby installed or accepted. Read the current portfolio handoff for open blockers and freshness limits.

Read [START_HERE](<E:/JE_Horizon/herizon-linux/docs/START_HERE.md>), [status](<E:/JE_Horizon/herizon-linux/docs/HERIZON_CURRENT_STATUS.md>), [root handoff](<E:/JE_Horizon/herizon-linux/docs/HERIZON_AGENT_HANDOFF.md>), and the [portfolio handoff](<E:/tmp/herizon-100-sprint-20261007/root/active-goal/builder-readiness/docs-portfolio-reconciliation-2019/PORTFOLIO_HANDOFF.md>) for current state and ownership. The approved direction is an ordinary Debian 13 amd64 desktop with integrated OS assistance.

## Current product boundary

Qwen3-0.6B remains the shipped model; custom training is excluded from the first-release scope. The assistance core is intended to remain available by default. Its chat bubble is shown by default and may be hidden or moved independently without disabling the core. These are approved target decisions, not a claim that every target behavior is implemented.

## Current evidence

- BIOS and EFI guests still use ISO source `04d8608880645feae368eab6a3b9fbd4a91a7348` (ISO SHA-256 `58ac97660c633c813fbf711498fcdc262686292b205c8b3a5eebdce649deb56a`).
- BIOS fixture cleanup 2016 is reported verified; the signed positive recovery remains unperformed.
- The manual restoration apply path is blocked by 1,116 missing planned ancestors; do not use the current candidate.
- EFI helper 2006 has 23 host-supervisor fake passes, with root review pending and no live guest acceptance.


## Unmet final qualification requirements

The original acceptance requires **two later graceful disk-only boots per firmware**—four additional checks across BIOS and EFI. Runtime limits remain requirements, not measured results: idle RSS <= 2 GiB; active RSS <= 3 GiB; idle CPU <= 5%; cold start <= 45 s; warm start <= 30 s; cancellation <= 2 s; controller workers <= 1; index readers <= 2; and index slices <= 30 s. **No current full installed measurement is established.**

See the [latest portfolio handoff](<E:/tmp/herizon-100-sprint-20261007/root/active-goal/builder-readiness/docs-portfolio-reconciliation-2019/PORTFOLIO_HANDOFF.md>) for limits and the source evidence trail.
