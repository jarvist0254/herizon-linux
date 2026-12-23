# Herizon Linux RC2

Build 17, revision 11 uses Debian package version `1.2.4.1~rc.2-11`. See [build identifiers and SHA-256 hashes](../CURRENT_BUILD.json).

## Source map

* [Runtime](packages/herizon-runtime/opt/herizon/li/) contains the Python assistant, terminal, search, voice and form review code.
* [System](packages/herizon-system/) contains launchers, desktop integration, services, installer code and configuration.
* Each package directory mirrors the installed paths and includes Debian control files and maintainer scripts. The two tools packages contain only packaging files here.
* [Tests](tests/) include installed-system and graphical probes. Run them in a disposable RC2 VM with the appropriate desktop session. Some invoke programs and change session state.
* [Build scripts](build/) record the original package and ISO steps. The older top-level build trees predate RC2.

## Check the Python source

From the repository root with Python 3.13 run

```sh
python3 -m compileall -q rc2
```

## Build a modified runtime package

Start with the authenticated Herizon-RC2-build17-APT.tar matching the hash above. On Debian, from the repository root, use a fresh working directory and run

```sh
export work=$(mktemp -d)
tar -xf Herizon-RC2-build17-APT.tar -C "$work"
(cd "$work/repo" && sha256sum -c ../SHA256SUMS)
dpkg-deb -R "$work"/repo/pool/main/h/herizon/herizon-runtime_1.2.4.1~rc.2-11_all.deb "$work/runtime"
(cd rc2/packages/herizon-runtime && find . -type f -exec sh -ec 'for f do cat "$f" > "$work/runtime/$f"; done' sh {} +)
(cd "$work/runtime" && find . -type f ! -path './DEBIAN/*' -printf '%P\0' | LC_ALL=C sort -z | xargs -0 md5sum > DEBIAN/md5sums)
dpkg-deb --root-owner-group --build "$work/runtime" "$work/runtime-local.deb"
```

This produces an unsigned local package. This copies edits to existing files while preserving the package file modes, including on Windows-mounted checkouts.

## Coverage and licensing

The 535 package files here were compared byte for byte against the four packages in the RC2 update archive. Herizon-owned code uses the [MIT license](../LICENSE). Third-party components retain their own terms.

This snapshot excludes model weights, third-party binary payloads, cached packages, signing material and some assets. The original build scripts refer to a prior revision 9 package repository, an earlier ISO workspace and local staging paths. A clean ISO build requires those additional inputs. This repository does not contain the complete corresponding source for every bundled distribution component.

