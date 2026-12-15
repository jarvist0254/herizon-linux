# Desktop builder evidence

Built `herizon-desktop-builder:20261004-r1` from task-only context in `builder-inputs/`, using local base `herizon-ai-builder:20261004-r3` and standard Debian trixie plus trixie-security APT sources. `docker buildx build --check` passed. The tagged image is 7,853,932,406 bytes; this daemon-native build used the existing `desktop-linux` builder explicitly, so a 4 CPU / 6 GiB builder cap was not applied or measured.

The image has 30/30 direct `core` catalog packages installed, along with LightDM/greeter, PySide6 QtWidgets, Xvfb, xdotool, and xauth. APT lists are retained (21,514,323 bytes). Optional pack caches contain 4,724 `.deb` archives totaling 6,264,419,804 bytes:

| Pack | Archives | Bytes |
| --- | ---: | ---: |
| office | 251 | 201,157,972 |
| creative | 1,146 | 1,128,242,696 |
| development | 719 | 635,341,744 |
| internet | 505 | 506,074,700 |
| media | 580 | 282,342,144 |
| accessibility | 316 | 353,518,380 |
| system | 385 | 203,437,960 |
| games | 247 | 2,361,393,420 |
| science | 575 | 592,910,788 |

All nine pack closures passed `apt-get --no-download --download-only --yes --no-install-recommends` in a separate `--network none` container. The command reported successful completion for each pack and installed no packages. The image build installed the core/desktop set only. Games is the largest cache, mostly from `0ad-data` (1.39 GB); its estimated unpacked footprint is several gigabytes.

The llama archive SHA256 matched `1bd4c897884fa67a3b729653801872b15a1b48e6dff90ab194399c9d4a013dee`. Safe extraction validated all 61 archive members. `llama-server --version` returned `0.5.0-dev (build 11387, commit 8330e9696)`, `--help` succeeded, `ldd` found no missing libraries, and `libggml-cpu-x64.so` is present. This establishes generic x64 backend presence and loader/runtime CLI compatibility on the builder host. Its CPU flags included AVX2 and AVX-512; inference/model performance and compatibility on the target modest CPU were not tested (no model weights were part of this build).

APT service-start blocking was active during installation. No systemd `.wants` links were present in the builder image; LightDM has the display-manager alias for the integrator to use. Cached optional packages include system units, and cached `postinst` scripts for `cron`, `network-manager`, `openvpn`, `rsync`, `speech-dispatcher`, `udisks2`, and `ufw` include unit-enable logic. `policy-rc.d` blocks service starts but does not prevent future package installs from enabling units; the runtime pack-install path should explicitly account for this.

Linux PySide6/XCB QA ran from bind-mounted read-only UI/test source in a disposable `--network none` container. `python3-pytest` was installed inside that disposable container from the development pack cache, then a manually started Xvfb server ran `tests/test_desktop_bubble.py`: **7 passed** in 1.45 s. A first `xvfb-run` invocation did not receive its X-server-ready signal and waited indefinitely; only that task-owned container was stopped. The manual Xvfb run passed. No VM was accessed or controlled.
