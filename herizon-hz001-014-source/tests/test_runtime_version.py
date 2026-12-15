def test_runtime_version_reports_shipped_package_identity(tmp_path):
    from li.os_runtime import packaged_version
    path = tmp_path / 'runtime-version.json'
    path.write_text('{"version":"1.2.0~rc1"}')
    assert packaged_version(path) == '1.2.0~rc1'
    path.write_text('{"version":"unsafe\\nversion"}')
    assert packaged_version(path) == 'unpackaged-development'
