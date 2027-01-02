# Herizon Linux 1.2.4.1 RC4

[Release notes and test record](TESTS.md) · [Build inventory](BUILD.json) · [Tested scope](CLAIMS.md) · [Install and verify](https://jehorizon.com/herizon-linux/download/)

The [source snapshot](source/) covers the Herizon components for package revision `1.2.4.1~rc.4-1`. Its [rebuild guide](source/REBUILD.md) lists the offline inputs. Keep the third-party notices with the source. See [AI usage](../AI_USAGE.md) for the development disclosure.

The downloadable RC4 source archive adds a Git bundle with the RC3 revision 16 and RC4 revision 1 snapshots, plus a tag guide. The 406 payload files in this directory match the corresponding archive files, including executable modes. The directory and the larger archive have different checksum manifests because the lists of files differ. Verify the downloaded archive against the signed release checksums. The two-snapshot history is separate from this repository.

## Run the selected tests

Use a disposable Linux installation as an ordinary user. Install Python 3.10 or later as the system Python, PySide6 with QtWidgets and the offscreen platform plugin, and Bubblewrap with support for unprivileged user and network namespaces. Keep the original line endings. From the repository root, run

```sh
(cd rc4/source && sha256sum --check SHA256SUMS)
python3 -B rc4/check/run.py rc4
```

The runner checks the source manifest and selected file hashes, stages a temporary copy and runs with network isolation and offscreen Qt. It fails if the required isolation is unavailable, a test is skipped or a check fails.

The 23 public modules cover local answers, document access, actions, privacy, desktop interfaces, worker lifecycle and offline packaging. The selected suite passed 389 tests in a separate isolated RC4 run. The larger image suite passed 759. The public suite omits tests requiring additional build inputs, host or privileged setup and other fixtures outside this snapshot. Neither count measures generated-answer accuracy. No model weights or training data are included.

The [Audit Engineering report](https://www.audit.engineering/investigations/herizon-linux-rc3?lang=en) assessed RC3. The RC4 observations are from JE Horizon.
