# Herizon vision and release roadmap

**Current checkpoint (2026-10-09): release goal PAUSED; product release remains OPEN / not ready. Installed acceptance is 6/40 and blind visual approvals are 0/2.** The guests remain on the older 04d ISO; source commit `8f56d256c864ec821f2b5a1ad56681fcd536726e` has 251 shipping ABI tests but is not thereby installed or accepted. Read the current portfolio handoff for open blockers and freshness limits.

Read [START_HERE](<E:/JE_Horizon/herizon-linux/docs/START_HERE.md>), [status](<E:/JE_Horizon/herizon-linux/docs/HERIZON_CURRENT_STATUS.md>), [root handoff](<E:/JE_Horizon/herizon-linux/docs/HERIZON_AGENT_HANDOFF.md>), and the [portfolio handoff](<E:/tmp/herizon-100-sprint-20261007/root/active-goal/builder-readiness/docs-portfolio-reconciliation-2019/PORTFOLIO_HANDOFF.md>) for current state and ownership.

## Approved target

Herizon is intended to be a normal, maintainable Debian 13 amd64 computer with OS assistance integrated into everyday use. The current target keeps the assistance core available by default; the chat bubble appears by default and can be hidden or moved without turning off the core. Qwen3-0.6B remains the shipped model until a separately qualified replacement is approved. Custom model training is excluded from the first-release scope.

## Delivery state

The release is still open and paused. The currently accepted count is 6/40 installed cases and 0/2 blind GUI reviews. Current source `8f56d25` has the receipt-error UI correction and 251 shipping ABI tests; the installed guests remain on older ISO `04d860`. Source tests do not establish installed acceptance.


## Unmet final qualification requirements

The original acceptance requires **two later graceful disk-only boots per firmware**—four additional checks across BIOS and EFI. Runtime limits remain requirements, not measured results: idle RSS <= 2 GiB; active RSS <= 3 GiB; idle CPU <= 5%; cold start <= 45 s; warm start <= 30 s; cancellation <= 2 s; controller workers <= 1; index readers <= 2; and index slices <= 30 s. **No current full installed measurement is established.**

The latest unresolved delivery evidence is linked in the [portfolio handoff](<E:/tmp/herizon-100-sprint-20261007/root/active-goal/builder-readiness/docs-portfolio-reconciliation-2019/PORTFOLIO_HANDOFF.md>): BIOS positive recovery has not been performed; manual restoration is blocked at preflight/apply safety; EFI 2006 remains host-only fake-test evidence pending root review. Do not convert these into completed roadmap items.
