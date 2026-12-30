"""Compare a live or installed private VM to the pinned ISO, packages and source."""
import base64,hashlib,json,re,sys
from build_chat import digest,ROOT,NEW,work,PINS
from lab import request
from remaster_chat import payload


def verify(vm,label):
    assert re.fullmatch('clean[a-z0-9-]+',vm)
    wd=ROOT/'work'/vm
    out=work(label)
    proof=json.loads((out/'iso-proof.json').read_text())
    assert json.loads((wd/'iso.json').read_text())==proof
    assert digest(out/'provenance.json')==proof['provenance']
    receipt=json.loads((out/'provenance.json').read_text())
    assert not receipt['representative'] and receipt['private'] and receipt['version']==NEW
    assert len(receipt['packages'])==len(PINS)
    pins=payload(receipt)['payload/ready.sha256']
    assert len(pins.splitlines())>=len(receipt['source'])
    tools={
        '/opt/herizon/controller/Qwen3-0.6B-Q8_0.gguf':'9465e63a22add5354d9bb4b99e90117043c7124007664907259bd16d043bb031',
        '/opt/herizon/llama/llama-server':'9ac2c04fae76a17c64dc410f151a792062029f20a18fedec55632c4db865b2c4'
    }
    pins+=b''.join((h+'  '+p+'\n').encode() for p,h in tools.items())
    rc,data=request(vm,'send',path='/p0/verify.sha256',data=base64.b64encode(pins).decode())
    assert rc==0 and int(data)==len(pins)
    dest=ROOT/'evidence'/vm
    dest.mkdir(exist_ok=True)
    (dest/'verify.sha256').write_bytes(pins)
    cmd=r"""set -euo pipefail
cd /
date --utc --iso-8601=seconds
id
findmnt -n -o SOURCE,FSTYPE /
lsblk -o NAME,SIZE,RO,TYPE,FSTYPE,MOUNTPOINTS
ip -br link
test -z "$(ls /sys/class/net | grep -vx lo || true)"
test ! -e /opt/herizon/noca/computer_controller
test -x /usr/local/bin/herizon
test -x /usr/bin/herizon
test -r /usr/share/man/man1/herizon.1.gz
dpkg-query -S /usr/local/bin/herizon /usr/bin/herizon /usr/share/man/man1/herizon.1.gz /opt/herizon/li/rc_dialogue.py
packages=(herizon-runtime herizon-system herizon-development-tools herizon-cybersecurity-tools)
versions=$(dpkg-query -W -f='${Package} ${Version} ${db:Status-Status}\n' "${packages[@]}")
printf '%s\n' "$versions"
test "$(printf '%s\n' "$versions" | grep -Fc ' 1.2.4.1~rc.3-16 installed')" = 4
verified=$(dpkg --verify "${packages[@]}")
if test -n "$verified"; then printf '%s\n' "$verified"; exit 1; fi
test -z "$(dpkg --audit)"
sha256sum --strict -c /p0/verify.sha256
sha256sum /opt/herizon/controller/controller.json /opt/herizon/models/registry.json /opt/herizon/llama/llama-server /opt/herizon/controller/Qwen3-0.6B-Q8_0.gguf /usr/local/bin/herizon /usr/bin/herizon
cat /opt/herizon/controller/controller.json
cat /opt/herizon/models/registry.json
echo RUNTIME_VERIFIED
"""
    rc,data=request(vm,'admin',cmd=cmd,timeout=180)
    (dest/'installed.log').write_bytes(data)
    clean=(rc==0 and data.rstrip().endswith(b'RUNTIME_VERIFIED')
           and data.count(b': OK\n')==len(pins.splitlines()))
    record=dict(vm=vm,iso=proof,head=receipt['head'],source_id=receipt['source_id'],
        total=len(pins.splitlines()),matched=data.count(b': OK\n'),ok=clean,
        transcript=hashlib.sha256(data).hexdigest())
    (dest/'installed.json').write_text(json.dumps(record,indent=2))
    print(json.dumps(record))
    if not clean:
        sys.stdout.buffer.write(data[-1200:])
        raise SystemExit(1)

if __name__=='__main__':
    verify(*sys.argv[1:])
