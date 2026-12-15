# Herizon 1.2.0 qualification checkpoint

# Herizon stable-release candidate disposition

Updated 2026-10-09T18:54:53.804378+00:00. **PAUSED; NOT READY FOR STABLE RELEASE.**

Baseline source `04d8608880645feae368eab6a3b9fbd4a91a7348`, FEC `fec58490c48dd45681674f45f979d7a1c48b7f68006e2450e9e352e6f948cf45`, ISO SHA256 `58ac97660c633c813fbf711498fcdc262686292b205c8b3a5eebdce649deb56a`, 7340949504 bytes. Static M11/readback accepted; installed 6/40, visuals 0/2. Current code `8f56d256c864ec821f2b5a1ad56681fcd536726e` has no corrected ISO.

Do not flash any previous candidate defaults. Signed installed recovery, all final candidate cases/boots/resources/visuals and fresh physical authorization precede flash/readback/boot and public distribution. [current status](<E:/JE_Horizon/herizon-linux/docs/HERIZON_CURRENT_STATUS.md>) | [completion roadmap](<E:/JE_Horizon/herizon-linux/docs/HERIZON_COMPLETION_ROADMAP.md>) | [acceptance ledger](<E:/JE_Horizon/herizon-linux/docs/HERIZON_COMPLETION_LEDGER.json>)

## Original acceptance contract

The unchanged [visual rubric](release/visual-acceptance.md) governs both independent scores strictly above 9.00 and all hard gates. All 20 original case IDs are required per firmware; four later graceful disk-only persistence checks and genuine signed update/refusal/recovery remain mandatory. Prior R11/failed M11 narratives and their exact bytes remain in adjacent archives and immutable receipts. They are diagnostic history, not acceptance of current 8f56 source.
