# Herizon Linux — current requirements and delivery state

**Current checkpoint (2026-10-09): release goal PAUSED; product release remains OPEN / not ready. Installed acceptance is 6/40 and blind visual approvals are 0/2.** The guests remain on the older 04d ISO; source commit `8f56d256c864ec821f2b5a1ad56681fcd536726e` has 251 shipping ABI tests but is not thereby installed or accepted. Read the current portfolio handoff for open blockers and freshness limits.

Read [START_HERE](<E:/JE_Horizon/herizon-linux/docs/START_HERE.md>), [status](<E:/JE_Horizon/herizon-linux/docs/HERIZON_CURRENT_STATUS.md>), [root handoff](<E:/JE_Horizon/herizon-linux/docs/HERIZON_AGENT_HANDOFF.md>), and the [portfolio handoff](<E:/tmp/herizon-100-sprint-20261007/root/active-goal/builder-readiness/docs-portfolio-reconciliation-2019/PORTFOLIO_HANDOFF.md>) for current state and ownership.

## Product requirement

Deliver a maintainable Debian 13 amd64 desktop whose integrated assistance remains useful and recoverable through the normal desktop, keyboard, terminal, and package-update paths. The assistance core is intended to be on by default. The chat bubble is default-visible and hideable/movable independently of the core. Existing model: Qwen3-0.6B; custom training is out of first-release scope. See the canonical [vision](<E:/JE_Horizon/herizon-linux/docs/HERIZON_VISION.md>) for the approved target.

## Evidence boundary

- Source commit `8f56d256c864ec821f2b5a1ad56681fcd536726e`; receipt UI result: 251 shipping ABI tests.
- BIOS and EFI guests remain on source `04d8608880645feae368eab6a3b9fbd4a91a7348` ISO SHA `58ac97660c633c813fbf711498fcdc262686292b205c8b3a5eebdce649deb56a`.
- Acceptance: 6/40 installed cases; visual: 0/2. Product release remains OPEN; release goal is PAUSED.
- BIOS test cleanup 2016 is reported complete with original trust/source state preserved; positive recovery is still unperformed. The installed package state after cleanup has not been re-read in this documentation task.
- Manual restoration candidate 1970 passed its read-only archive preflight, but actual apply is blocked by 1,116 paths with missing ancestors. The 2009 repair was parked before any worker dispatch.
- EFI helper 2006: 23 fake host-supervisor tests pass; root review pending; no live acceptance.


## Unmet final qualification requirements

The original acceptance requires **two later graceful disk-only boots per firmware**—four additional checks across BIOS and EFI. Runtime limits remain requirements, not measured results: idle RSS <= 2 GiB; active RSS <= 3 GiB; idle CPU <= 5%; cold start <= 45 s; warm start <= 30 s; cancellation <= 2 s; controller workers <= 1; index readers <= 2; and index slices <= 30 s. **No current full installed measurement is established.**

No full benchmark, uptime, performance/head score, or overall completion percentage is asserted here. The [portfolio handoff](<E:/tmp/herizon-100-sprint-20261007/root/active-goal/builder-readiness/docs-portfolio-reconciliation-2019/PORTFOLIO_HANDOFF.md>) records evidence source and freshness.
