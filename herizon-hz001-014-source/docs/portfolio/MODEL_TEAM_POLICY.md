# Herizon model and Factory policy

**Current checkpoint (2026-10-09): release goal PAUSED; product release remains OPEN / not ready. Installed acceptance is 6/40 and blind visual approvals are 0/2.** The guests remain on the older 04d ISO; source commit `8f56d256c864ec821f2b5a1ad56681fcd536726e` has 251 shipping ABI tests but is not thereby installed or accepted. Read the current portfolio handoff for open blockers and freshness limits.

Read [START_HERE](<E:/JE_Horizon/herizon-linux/docs/START_HERE.md>), [status](<E:/JE_Horizon/herizon-linux/docs/HERIZON_CURRENT_STATUS.md>), [root handoff](<E:/JE_Horizon/herizon-linux/docs/HERIZON_AGENT_HANDOFF.md>), and the [portfolio handoff](<E:/tmp/herizon-100-sprint-20261007/root/active-goal/builder-readiness/docs-portfolio-reconciliation-2019/PORTFOLIO_HANDOFF.md>) for current state and ownership.

## Shipped product model

The current shipped OS model remains **Qwen3-0.6B** until a separately qualified replacement is approved. Custom model training is excluded from the first-release scope. The assistance core is intended to remain available by default; the visible chat bubble is optional and movable independently of the core.

## Factory contributors

Factory contributors are separate from the model shipped in Herizon. Qwen and Qwen-hosted DeepSeek handle admitted bulk implementation work. Gemini is used for review **only through AGY**. Muse has a reported quota wall through October 12, 2026; Grok is retired. Keep real model identity, transport, inference-family independence, scope admission, and shared quota accounting distinct. No paid overages, quota bypass, old queue replay, or direct Gemini route.

These are role rules, not a live quota or qualification report. Do not infer current balances. See the Factory contract and the [portfolio handoff](<E:/tmp/herizon-100-sprint-20261007/root/active-goal/builder-readiness/docs-portfolio-reconciliation-2019/PORTFOLIO_HANDOFF.md>) for this release’s bounded evidence.
