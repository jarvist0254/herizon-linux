# Herizon Linux RC3

Release candidate 3, package revision 16. The ISO version is `1.2.4.1-rc.3` and all four Debian packages are `1.2.4.1~rc.3-16`. See [build identifiers and SHA-256 hashes](BUILD.json).

[Download and verify the ISO](https://jehorizon.com/herizon-linux/download/) · [Release notes](https://jehorizon.com/herizon-linux/release-notes/) · [Update instructions](https://jehorizon.com/herizon-linux/download/updates/)

## Source map

* [Runtime](packages/herizon-runtime/opt/herizon/li/) contains the Python assistant, terminal, search, voice, dialogue and form review code. The files named `rc_*.py` are new in RC3.
* [System](packages/herizon-system/) contains launchers, desktop integration, services, installer code and configuration, including the EFI fallback step added in RC3.
* Each package directory mirrors the installed paths and includes Debian control files and maintainer scripts. The two tools packages contain only packaging files here.
* [Tests](tests/) cover dialogue, drafts, goals, speech and the build tools. Some need the installed runtime on the import path.
* [Build and QA tools](build/) record the remaster, installed-system and live-session steps used for this revision. They refer to local staging paths and a local QEMU build.
* [Docs](docs/) hold the chat path notes, the QA record and the `herizon(1)` manual source.

## Check the Python source

From the repository root with Python 3.13 run

```sh
python3 -m compileall -q rc3
```

## Compare with the published packages

The four packages are in the public update archive. Extract one and compare it with this tree:

```sh
dpkg-deb -R herizon-runtime_1.2.4.1~rc.3-16_all.deb runtime
(cd rc3/packages/herizon-runtime && find . -type f -exec cmp {} ../../../runtime/{} \;)
```

[SOURCE_SHA256.json](SOURCE_SHA256.json) lists the SHA-256 of every package file published here.

## Coverage and licensing

The 549 package files here were copied from the four revision 16 packages whose hashes are in [BUILD.json](BUILD.json). They cover every path published for RC2 plus the Herizon-authored text files that are new in RC3. The 340 runtime and system source files tracked in the RC3 working repository at commit `9c0fd392b82bf4a9d4083e8bbf77d6c1dfcc0a74` matched the packages byte for byte.

Herizon-owned code uses the [MIT license](../LICENSE). Third-party components retain their own terms.

This snapshot excludes model weights, the speech model, third-party binary payloads, cached app-pack packages and signing material. One small compiled launcher, `usr/lib/herizon/herizon-core-settings-helper`, is shipped in the system package and its source is not in this tree yet; the Python helper it starts, `core_settings_helper.py`, is included.

## Attribution

> Thomas D. Jarvis, JE Horizon LLC (https://jehorizon.com)
