# Generative AI use in Herizon Linux development

Herizon Linux was developed with substantial help from generative AI. Coding assistants helped write and revise Herizon-owned source and scripts, investigate bugs, and draft tests and documentation. Their use extended beyond occasional advice or copyediting.

The project maintainers set requirements, scope the work, and decide what goes into a build and what is ready to release. Changes are evaluated against the checks for the part of the system they affect. The release notes identify the build tested, describe what passed, and call out preview features and checks that are still open.

For build `1.2.4-internal.r15r4.20261213.12`, BIOS virtual-machine testing covered live boot, installation, booting from the installed disk, login, and persistence across a reboot. UEFI live boot passed on that build. Full UEFI installation and the five-node diskless boot test were verified on the preceding build. Mothership and Sidecar are previews, and physical-hardware testing is ongoing.

[Release notes, test results, and download verification](https://github.com/jarvist0254/herizon-linux/releases/tag/v1.2.4-internal.r15r4.20261213.12)

We appreciate LinuxLinks asking maintainers to make AI use and verification visible. Herizon Linux users can report problems through the [public issue tracker](https://github.com/jarvist0254/herizon-linux/issues). Please include the build number and the hardware or virtual machine where you observed the issue.
