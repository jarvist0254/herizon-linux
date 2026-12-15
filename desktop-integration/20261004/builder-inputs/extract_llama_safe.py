import pathlib
import sys
import tarfile

archive = pathlib.Path(sys.argv[1])
target = pathlib.Path(sys.argv[2])
root_name = "llama-b11387"
if target.exists():
    raise SystemExit(f"target already exists: {target}")
target.parent.mkdir(parents=True, exist_ok=True)
seen = set()
with tarfile.open(archive, "r:gz") as bundle:
    members = bundle.getmembers()
    if not members:
        raise SystemExit("runtime archive is empty")
    for member in members:
        path = pathlib.PurePosixPath(member.name)
        if (path.is_absolute() or ".." in path.parts or not path.parts
                or path.parts[0] != root_name or member.name in seen):
            raise SystemExit(f"unsafe or duplicate archive path: {member.name}")
        seen.add(member.name)
        if member.issym() or member.islnk():
            link = pathlib.PurePosixPath(member.linkname)
            if link.is_absolute():
                raise SystemExit(f"absolute archive link: {member.name}")
            combined = list(path.parent.parts)
            for part in link.parts:
                if part == "..":
                    if len(combined) <= 1:
                        raise SystemExit(f"archive link escapes runtime: {member.name}")
                    combined.pop()
                elif part not in ("", "."):
                    combined.append(part)
            if not combined or combined[0] != root_name:
                raise SystemExit(f"archive link escapes runtime: {member.name}")
        elif not (member.isfile() or member.isdir()):
            raise SystemExit(f"unsupported archive member: {member.name}")
    bundle.extractall(target.parent, members=members, filter="data")
extracted = target.parent / root_name
if not (extracted / "llama-server").is_file():
    raise SystemExit("llama-server executable missing from archive")
extracted.rename(target)
print(f"Extracted {len(members)} validated archive members to {target}")
