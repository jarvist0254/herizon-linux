import pytest


@pytest.mark.parametrize('installed,candidate,want', [
    ('1.2.0', '1.2.1', True), ('1.2.1', '1.2.0', False), ('1.2.0', '1.2.0', False),
    ('1.2.0~rc1', '1.2.0', True), ('1.2.0', '1.2.0~rc2', False),
    ('1.9', '1.10', True), ('1:1.0', '2.0', False), ('1.2-9', '1.2-10', True),
])
def test_only_debian_version_upgrades_are_available(installed, candidate, want):
    from li.update_service import available_update
    assert available_update(installed, candidate) is want


@pytest.mark.parametrize('version', ['--help', '1.0\nother', '', 'hello', '1.0;reboot', '1.0-', '1:2.0-foo:bar'])
def test_invalid_versions_are_refused(version):
    from li.update_service import available_update
    with pytest.raises(ValueError):
        available_update('1.0', version)


def test_wrong_architecture_update_is_refused():
    from li.update_service import validate_candidate
    with pytest.raises(ValueError):
        validate_candidate('1.0', '1.1', 'arm64')
