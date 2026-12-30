"""Rebuild the four private RC3 chat packages from the pinned public RC3 release."""
import argparse
import gzip
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import tarfile

import zstandard as zstd

ROOT = Path(__file__).resolve().parents[1]
BASE = "9b46ad9eb2ef8bc784af60b7e52649a149715864"
OLD = "1.2.4.1~rc.3-5"
NEW = "1.2.4.1~rc.3-16"
RUNTIME = "herizon-runtime"
SYSTEM = "herizon-system"
MAN_SOURCE = ROOT / "docs/herizon.1"
MAN_PATH = "usr/share/man/man1/herizon.1.gz"
MAN_OLD_SHA = "cb8fcf3cac6e06ab83f7b9ad5bb69a5da4ba8f4ea902b370789dc5b50a022cb2"
PINS = {
    "herizon-cybersecurity-tools": "0cd0f2105ee98976ab9ab960140d85ed9a58021d8a216a5ae85b68a0b1445928",
    "herizon-development-tools": "e6b80a1b1857be0d8bdb33c2744320d779dfda86892123dd60730b961ee7cf07",
    RUNTIME: "7b33c3943047c05fd3bf419e5238684489de328ce3df0089a964b4e35ec730a8",
    SYSTEM: "aeba345a220a78fa76643aca7b32456cfb1561c983affaf7fba53040d14275a6",
}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def work(label):
    require(re.fullmatch(r"build-[a-zA-Z0-9_-]+", label), "unsafe output label")
    out = ROOT / "work" / label
    require(out.resolve() == out, "unexpected redirected workspace")
    return out


def sha(data):
    return hashlib.sha256(data).hexdigest()


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as fp:
        for chunk in iter(lambda: fp.read(4 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def manual(raw):
    text = raw.replace(b"\r\n", b"\n")
    require(text.startswith(b".TH HERIZON 1 ") and b"1.2.4.1-rc.3" in text.splitlines()[0]
            and b"1.2.4.1-rc.2" not in text and b"\r" not in text, "wrong manual version or line endings")
    buf = io.BytesIO()
    with gzip.GzipFile(filename="", fileobj=buf, mode="wb", compresslevel=9, mtime=0) as gz:
        gz.write(text)
    return buf.getvalue()


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def blob(data):
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def sources():
    base = {}
    for row in git("ls-tree", "-r", "-z", BASE, "src").split(b"\0"):
        if row:
            meta, name = row.decode().split("\t")
            base[name[4:]] = meta.split()[2]
    paths = git("ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "src")
    src = {}
    for name in paths.decode().strip("\0").split("\0"):
        p = ROOT / name
        require(p.is_file() and not p.is_symlink() and p.resolve() == p, f"missing or redirected {name}")
        key = name[4:]
        require(re.fullmatch(r"[-+a-zA-Z0-9_./]+", key), f"unsupported name {name}")
        src[key] = p.read_bytes()
    require(base and base.keys() <= src.keys(), "removed sources need explicit package review")
    return base, src


def delta(base, src):
    edits = {}
    for key, data in src.items():
        if blob(data) == base.get(key):
            continue
        if key not in base:
            require(re.fullmatch(r"opt/herizon/li/(?:[a-zA-Z_]\w*/)*[a-zA-Z_]\w*\.py", key),
                    f"new file needs explicit owner/mode: {key}")
        if key.endswith(".py"):
            compile(data, key, "exec")
        edits[key] = data
    return edits


def members(path):
    with path.open("rb") as fp:
        require(fp.read(8) == b"!<arch>\n", "invalid ar")
        for expected in (b"debian-binary", b"control.tar.zst", b"data.tar.zst"):
            h = fp.read(60)
            require(h[:16].rstrip() == expected and h[58:] == b"`\n", "bad archive header")
            n = int(h[48:58])
            data = fp.read(n)
            require(len(data) == n and fp.read(n % 2) == b"\n" * (n % 2), "truncated ar")
            if expected == b"debian-binary":
                require(data == b"2.0\n", "unsupported deb format")
            yield h, data
        require(not fp.read(1), "extra ar data")


def transform(data, changes, additions=None):
    remaining = dict(changes)
    out = io.BytesIO()
    dirs = set()
    with zstd.ZstdDecompressor().stream_reader(data) as stream, \
         tarfile.open(fileobj=stream, mode="r|") as before, \
         zstd.ZstdCompressor(level=3).stream_writer(out, closefd=False) as compressed, \
         tarfile.open(fileobj=compressed, mode="w|", format=tarfile.GNU_FORMAT) as after:
        for m in before:
            if m.isdir():
                dirs.add(m.name)
            src = before.extractfile(m) if m.isfile() else None
            if m.name in remaining:
                content = remaining.pop(m.name)
                m.size = len(content)
                src = io.BytesIO(content)
            after.addfile(m, src)
        require(not remaining, f"missing tar members {list(remaining)}")
        for name, content in sorted((additions or {}).items()):
            for parent in reversed(PurePosixPath(name).parents):
                key = "./" + parent.as_posix()
                if key not in dirs and parent.as_posix() != ".":
                    d = tarfile.TarInfo(key)
                    d.type, d.mode = tarfile.DIRTYPE, 0o755
                    d.uname = d.gname = "root"
                    after.addfile(d)
                    dirs.add(key)
            m = tarfile.TarInfo(name)
            m.uname = m.gname = "root"
            m.size, m.mode = len(content), 0o644
            after.addfile(m, io.BytesIO(content))
    return out.getvalue()


def inspect(path, pkg, version, baseline=None):
    entries, hashes, controls, owned = {}, {}, {}, set()
    for h, data in members(path):
        group = h[:16].strip()
        if group == b"debian-binary":
            continue
        with zstd.ZstdDecompressor().stream_reader(data) as stream, tarfile.open(fileobj=stream, mode="r|") as t:
            for m in t:
                k = group, m.name
                require(k not in entries, f"duplicate {k}")
                content = t.extractfile(m).read() if m.isfile() else b""
                entries[k] = (m.type, m.uid, m.gid, m.uname, m.gname, m.mode, m.linkname, m.mtime, sha(content))
                if group == b"control.tar.zst":
                    controls[m.name] = content
                    if m.name == "./md5sums":
                        for line in content.splitlines():
                            md, name = line.split(b"  ", 1)
                            require(name not in hashes, "duplicate md5sum")
                            hashes[name] = md
                elif m.isfile():
                    name = m.name[2:]
                    if name.encode() in hashes:
                        require(hashes.pop(name.encode()) == hashlib.md5(content).hexdigest().encode(), m.name)
                    if name == MAN_PATH:
                        require(pkg == SYSTEM and (m.uid, m.gid, m.mode) == (0, 0, 0o644), "wrong man page owner or mode")
                        if version == OLD:
                            require(sha(content) == MAN_OLD_SHA, "RC3-5 manual drift")
                            owned.add(name)
                    if baseline and name in baseline:
                        require(blob(content) == baseline[name], f"baseline drift: {name}")
                        owned.add(name)
    require(not hashes, "orphan md5sums")
    ctl = controls["./control"].decode()
    require(f"Package: {pkg}\n" in ctl and f"Version: {version}\n" in ctl, "metadata mismatch")
    if pkg == SYSTEM:
        for dep in PINS.keys() - {pkg}:
            require(ctl.count(f"{dep} (= {version})") == 1, dep)
    return entries, controls, owned


def build_one(path, dest, base, edits, write):
    pkg = path.name.split("_")[0]
    require(digest(path) == PINS[pkg], f"package drift: {pkg}")
    before, ctrl, owned = inspect(path, pkg, OLD, base)
    changed = {"./" + k: v for k, v in edits.items() if k in owned}
    new = {"./" + k: v for k, v in edits.items() if k not in base and k != MAN_PATH and pkg == RUNTIME}
    control = {"./control": ctrl["./control"].replace(OLD.encode(), NEW.encode())}
    if changed or new:
        lines = ctrl["./md5sums"].splitlines()
        sums = {line.split(b"  ", 1)[1]: line.split(b"  ", 1)[0] for line in lines}
        for name, content in sorted({**changed, **new}.items()):
            key = name[2:].encode()
            require((key in sums) == (name in changed), f"unexpected checksum coverage {name}")
            sums[key] = hashlib.md5(content).hexdigest().encode()
        control["./md5sums"] = b"".join(md + b"  " + k + b"\n" for k, md in sums.items())
    if write:
        with dest.open("xb") as fp:
            fp.write(b"!<arch>\n")
            for h, data in members(path):
                if h.startswith(b"control"):
                    data = transform(data, control)
                if h.startswith(b"data") and (changed or new):
                    data = transform(data, changed, new)
                fp.write(h[:48] + str(len(data)).encode().ljust(10) + h[58:] + data + b"\n" * (len(data) % 2))
    after, _, _ = inspect(dest, pkg, NEW)
    for group, items in ((b"control.tar.zst", control), (b"data.tar.zst", changed)):
        for name, data in items.items():
            before[group, name] = (*before[group, name][:-1], sha(data))
    for name, data in new.items():
        for parent in PurePosixPath(name).parents:
            if str(parent) != ".":
                before.setdefault((b"data.tar.zst", "./" + str(parent)),
                                  (tarfile.DIRTYPE, 0, 0, "root", "root", 0o755, "", 0, sha(b"")))
        before[b"data.tar.zst", name] = (tarfile.REGTYPE, 0, 0, "root", "root", 0o644, "", 0, sha(data))
    require(before == after, f"unexpected package diff: {pkg}")
    print("Verified", dest.name, digest(dest), flush=True)
    return owned


def build(out, base, src, write, representative=False):
    require(MAN_PATH not in src and MAN_PATH not in base, "manual must come from docs/herizon.1")
    require(MAN_SOURCE.resolve() == MAN_SOURCE, "redirected manual")
    doc = MAN_SOURCE.read_bytes()
    edits = delta(base, src)
    edits[MAN_PATH] = manual(doc)
    revision = git("rev-parse", "HEAD").decode().strip()
    if write:
        out.mkdir(parents=True)
    records, owners = {}, set()
    for pkg in PINS:
        arch = "all" if pkg == RUNTIME else "amd64"
        path = ROOT.parent / "unsigned-rc3-5" / f"{pkg}_{OLD}_{arch}.deb"
        dest = out / path.name.replace(OLD, NEW)
        owned = build_one(path, dest, base, edits, write)
        require(not owners.intersection(owned), "multiple owners")
        owners.update(owned)
        records[dest.name] = digest(dest)
    required = base.keys() | {MAN_PATH}
    require(owners == required, f"unowned sources {required-owners}")
    require({p.name for p in out.glob("*.deb")} == records.keys(), "unexpected package set")
    hashes = {k: sha(v) for k, v in sorted(src.items())}
    hashes[MAN_PATH] = sha(edits[MAN_PATH])
    result = dict(manual=dict(source="docs/herizon.1", sha256=sha(doc), original=MAN_OLD_SHA,
                              installed=MAN_PATH, gzip_sha256=hashes[MAN_PATH]),
                  baseline=BASE, head=revision, private=True, representative=representative, version=NEW,
                  packages=records, inputs=PINS, builder=digest(Path(__file__)),
                  delta={k: hashes[k] for k in sorted(edits)}, source=hashes,
                  source_id=sha(json.dumps(hashes, sort_keys=True).encode()))
    require(MAN_SOURCE.read_bytes() == doc, "manual changed during build")
    manifest = out / "provenance.json"
    if write:
        if not representative:
            require(sources()[1] == src and git("rev-parse", "HEAD").decode().strip() == revision, "source changed during build")
        manifest.write_text(json.dumps(result, indent=2) + "\n", encoding="utf8")
    else:
        saved = json.loads(manifest.read_text())
        result["head"] = saved["head"]
        require(saved == result, "provenance differs")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["build", "verify"])
    parser.add_argument("label")
    args = parser.parse_args()
    build(work(args.label), *sources(), args.action == "build")
