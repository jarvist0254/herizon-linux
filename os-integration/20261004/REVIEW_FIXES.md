# Console milestone review fixes

One fix pass addressed all three findings. Exporter validates all source/destination paths, allowlists, digests and selected pointers before creating output or copying. Plain preview displays advisory/degraded head status. Known semantic or grounded failures remain visible in status; a successful semantic call cannot erase a grounded failure. The two user-facing truth findings were regraded from Minor to Important because this milestone promises visible integrated/degraded behavior.

Verification: adversarial exporter and failed-grounded-status tests observed failing before fixes; 100 focused tests passed after fixes. Original 20 staged IDE files and unrelated changes remain outside commits.

Rulings on reviewer boundaries (cost accepted):
- Final-image acceptance remains pending until the new desktop image boots; prior candidate evidence is not a final delivery. Cost: no claim from an obsolete artifact.
- Exact source matching does not establish semantic correctness or production accuracy. Cost: candidate answers still require source review.
- GUI now enters the extended milestone; physical GPU/hardware-wide compatibility, installer/persistence/recovery remain unqualified. Cost: users must retain boot media and test hardware.
- Unrelated dirty foundation changes are preserved and the included source snapshot is hash-bound. Cost: those changes have not all been reviewed here.
- Root-owned model assets are checked for integrity, not authenticity against a privileged local attacker. Cost: privileged tampering is outside qualification.
- Selected allowlisted Transformers assets are local-only; all possible library sidecar indirections are not adversarially qualified. Cost: inference-library behavior is not a general sandbox certification.
- Captured direct pins and wheel hashes do not establish complete transitive reproducibility or legal review. Cost: future dependency updates require fresh validation.
