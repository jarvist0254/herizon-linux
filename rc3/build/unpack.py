"""Read only known regular QA artifacts from an offline guest trial."""
from pathlib import Path
import re,sys,tarfile
base=Path(__file__).resolve().parents[1]
tag,kind=sys.argv[1:3]
assert re.fullmatch('[a-z0-9-]+',tag) and kind in ('gui','pty','live','voice','proof','logs')
name=kind+'-'+tag
dest=base/'evidence'/tag
dest.mkdir(exist_ok=True)
with tarfile.open(base/'work'/(name+'.tar.gz')) as t:
    for m in t:
        if m.isdir() and m.name==name:continue
        assert m.isfile() and m.size<16*1024*1024
        assert m.name==name+'.log' or re.fullmatch(name+r'/[a-zA-Z0-9_-]+[.](?:png|json|jsonl|txt|log|py|md)',m.name),m.name
        path=dest/m.name
        path.parent.mkdir(exist_ok=True)
        assert path.resolve().is_relative_to(dest.resolve()) and not path.is_symlink()
        path.write_bytes(t.extractfile(m).read())
