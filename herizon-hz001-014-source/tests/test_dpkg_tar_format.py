import io
import lzma
import tarfile

from os_image.installed.package_system import _deb


def _read_ar(path):
    raw = path.read_bytes()
    assert raw.startswith(b'!<arch>\n')
    chunks = {}
    offset = 8
    while offset < len(raw):
        header = raw[offset:offset + 60]
        assert len(header) == 60
        name = header[:16].decode('ascii').strip().rstrip('/')
        size = int(header[48:58].decode('ascii').strip())
        chunks[name] = raw[offset + 60:offset + 60 + size]
        offset += 60 + size + (size % 2)
    return chunks


def _raw_tar_typeflags(tar_bytes):
    raw = lzma.decompress(tar_bytes)
    flags = []
    offset = 0
    while offset + 512 <= len(raw):
        block = raw[offset:offset + 512]
        if block == b'\0' * 512:
            break
        flag = block[156:157]
        size_text = block[124:136].rstrip(b'\0 ').strip() or b'0'
        size = int(size_text, 8)
        flags.append(flag)
        offset += 512 + ((size + 511) // 512) * 512
    return flags


def test_deb_tar_uses_dpkg_supported_headers_and_preserves_long_notice_payload(tmp_path):
    long_path = (
        'usr/share/doc/herizon-development-tools/uv/THIRD-PARTY/'
        'components/registry.npmjs.org/example-package-with-long-name/'
        'subdirectory/NOTICE'
    )
    assert len(long_path.encode('utf-8')) > 100
    large_payload = (b'license-and-notice-bytes\n' * 100_000) + b'end\n'
    package = tmp_path / 'herizon-development-tools_1.2.0_amd64.deb'
    _deb(
        package,
        'herizon-development-tools',
        '1.2.0',
        {
            long_path: (large_payload, 0o644),
            'usr/bin/uv': (b'\x7fELF' + b'U' * 4096, 0o755),
        },
        'libc6 (>= 2.36)',
        architecture='amd64',
    )

    chunks = _read_ar(package)
    assert set(chunks) == {'debian-binary', 'control.tar.xz', 'data.tar.xz'}
    assert chunks['debian-binary'] == b'2.0\n'

    for chunk_name in ('control.tar.xz', 'data.tar.xz'):
        assert b'x' not in _raw_tar_typeflags(chunks[chunk_name]), (
            f'{chunk_name} contains POSIX PAX per-file header type x, rejected by target dpkg'
        )
        assert b'g' not in _raw_tar_typeflags(chunks[chunk_name]), (
            f'{chunk_name} contains POSIX PAX global header type g'
        )

    with tarfile.open(fileobj=io.BytesIO(chunks['data.tar.xz']), mode='r:xz') as archive:
        members = {member.name: member for member in archive.getmembers() if member.isfile()}
        assert members[long_path].mode == 0o644
        assert members[long_path].size == len(large_payload)
        assert archive.extractfile(members[long_path]).read() == large_payload
        assert members['usr/bin/uv'].mode == 0o755
        assert archive.extractfile(members['usr/bin/uv']).read() == b'\x7fELF' + b'U' * 4096
        for member in archive.getmembers():
            assert member.uid == 0 and member.gid == 0
            assert member.mtime == 0
            assert member.uname == 'root' and member.gname == 'root'