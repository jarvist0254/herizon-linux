from pathlib import Path
import pytest


def test_installer_destructive_warning_contrasts_with_actual_stylesheet():
    pytest.importorskip('PySide6')
    from PySide6.QtGui import QColor, QPalette
    from PySide6.QtWidgets import QApplication, QLineEdit, QWidget
    from tests.test_desktop_bubble import _contrast
    app = QApplication.instance() or QApplication([])
    widget = QWidget()
    stylesheet = Path(__file__).parents[1] / 'os_image/installed/calamares/branding/herizon/stylesheet.qss'
    widget.setStyleSheet(stylesheet.read_text())
    widget.show()
    app.processEvents()
    widget.ensurePolished()
    # Offscreen Qt can leave a newly attached stylesheet widget with the
    # platform palette until its style is explicitly polished again.
    widget.style().unpolish(widget)
    widget.style().polish(widget)
    background = widget.palette().color(QPalette.Window)
    assert _contrast(QColor('red'), background) >= 4.5
    assert _contrast(widget.palette().color(QPalette.WindowText), background) >= 4.5
    field = QLineEdit(widget)
    field.ensurePolished()
    base = field.palette().color(QPalette.Base)
    placeholder = field.palette().color(QPalette.PlaceholderText)
    alpha = placeholder.alphaF()
    rendered = QColor(*[round(foreground * alpha + behind * (1 - alpha))
                        for foreground, behind in zip(placeholder.getRgb()[:3], base.getRgb()[:3])])
    assert _contrast(rendered, base) >= 4.5
    widget.close()


def finalize(root):
    from os_image.installed.installer_finalize import finalize_target
    return finalize_target(root)


def make_target(tmp_path):
    root = tmp_path / 'target'
    (root / 'etc').mkdir(parents=True)
    (root / 'etc/os-release').write_text('ID=herizon\n')
    (root / 'etc/passwd').write_text('root:x:0:0:root:/root:/bin/bash\nherizon:x:1000:1000:live:/home/herizon:/bin/bash\n')
    (root / 'etc/shadow').write_text('root:!:1:0:99999:7:::\nherizon:live-hash:1:0:99999:7:::\n')
    (root / 'etc/group').write_text('sudo:x:27:herizon\naudio:x:29:herizon\n')
    (root / 'etc/sudoers.d').mkdir()
    (root / 'etc/sudoers.d/herizon').write_text('herizon ALL=(ALL) NOPASSWD: ALL\n')
    (root / 'etc/lightdm/lightdm.conf.d').mkdir(parents=True)
    (root / 'etc/lightdm/lightdm.conf.d/50-herizon.conf').write_text('autologin-user=herizon\n')
    (root / 'etc/issue').write_text('Developer account: herizon / herizon\n')
    (root / 'etc/motd').write_text('Developer account: herizon / herizon\n')
    (root / 'usr/sbin').mkdir(parents=True)
    (root / 'usr/sbin/policy-rc.d').write_text('#!/bin/sh\nexit 101\n')
    (root / 'home/herizon/.config').mkdir(parents=True)
    (root / 'opt/herizon').mkdir(parents=True)
    (root / 'opt/herizon/model.fixture').write_text('retain shipped model')
    return root


def test_live_account_and_autologin_removed_but_payload_retained(tmp_path):
    root = make_target(tmp_path)
    finalize(root)
    assert 'herizon:' not in (root / 'etc/passwd').read_text()
    assert 'live-hash' not in (root / 'etc/shadow').read_text()
    assert (root / 'etc/group').read_text() == 'sudo:x:27:\naudio:x:29:\n'
    assert not (root / 'etc/sudoers.d/herizon').exists()
    assert not (root / 'etc/lightdm/lightdm.conf.d/50-herizon.conf').exists()
    assert not (root / 'home/herizon').exists()
    assert (root / 'opt/herizon/model.fixture').read_text() == 'retain shipped model'
    assert (root / 'etc/machine-id').read_bytes() == b''
    assert (root / 'etc/herizon/installed').exists()
    assert 'herizon / herizon' not in (root / 'etc/issue').read_text()
    assert not (root / 'usr/sbin/policy-rc.d').exists()


def test_refuses_live_root():
    with pytest.raises(ValueError):
        finalize(Path('/'))


def test_packaged_calamares_branding_has_required_slideshow_resource():
    import yaml
    folder = Path(__file__).parents[1] / 'os_image/installed/calamares/branding/herizon'
    branding = yaml.safe_load((folder / 'branding.desc').read_text())
    assert isinstance(branding.get('slideshow'), str) and branding['slideshow']
    assert (folder / branding['slideshow']).is_file()


def test_custom_calamares_instances_use_full_module_instance_keys():
    import yaml
    settings = Path(__file__).parents[1] / 'os_image/installed/calamares/settings.conf'
    config = yaml.safe_load(settings.read_text())
    queued = [name for phase in config['sequence'] for name in phase.get('exec', [])]
    for instance in config['instances']:
        assert instance['module'] + '@' + instance['id'] in queued
        assert instance['id'] not in queued


def test_refuses_foreign_root_without_changes(tmp_path):
    root = make_target(tmp_path)
    (root / 'etc/os-release').write_text('ID=debian\n')
    with pytest.raises(ValueError):
        finalize(root)
    assert (root / 'etc/sudoers.d/herizon').exists()


def test_standard_debian_os_release_symlink_is_accepted(tmp_path):
    root = make_target(tmp_path)
    (root / 'usr/lib').mkdir(parents=True)
    (root / 'usr/lib/os-release').write_text('ID=herizon\n')
    (root / 'etc/os-release').unlink()
    (root / 'etc/os-release').symlink_to(Path('../usr/lib/os-release'))
    finalize(root)
    assert (root / 'etc/herizon/installed').is_file()
    assert 'herizon:' not in (root / 'etc/passwd').read_text()


def test_external_os_release_symlink_is_refused_before_cleanup(tmp_path):
    root = make_target(tmp_path)
    outside = tmp_path / 'os-release'
    outside.write_text('ID=herizon\n')
    (root / 'etc/os-release').unlink()
    (root / 'etc/os-release').symlink_to(outside)
    before = (root / 'etc/passwd').read_bytes()
    with pytest.raises(ValueError, match='target identity'):
        finalize(root)
    assert (root / 'etc/passwd').read_bytes() == before
    assert (root / 'etc/sudoers.d/herizon').is_file()


def test_escape_symlink_is_refused_before_cleanup(tmp_path):
    root = make_target(tmp_path)
    (root / 'etc/sudoers.d/herizon').unlink()
    outside = tmp_path / 'outside'
    outside.write_text('keep')
    try:
        (root / 'etc/sudoers.d/herizon').symlink_to(outside)
    except OSError:
        pytest.skip('Host cannot create symlinks')
    with pytest.raises(ValueError):
        finalize(root)
    assert outside.read_text() == 'keep'
    assert 'herizon:' in (root / 'etc/passwd').read_text()


def test_bad_desktop_defaults_leave_target_unchanged(tmp_path):
    root = make_target(tmp_path)
    outside = tmp_path / 'private'
    outside.write_text('private data')
    (root / 'home/herizon/.config/escape').symlink_to(outside)
    before = (root / 'etc/passwd').read_bytes()
    with pytest.raises(ValueError):
        finalize(root)
    assert (root / 'etc/passwd').read_bytes() == before
    assert (root / 'etc/sudoers.d/herizon').exists()


def test_only_reviewed_desktop_defaults_can_seed_new_accounts(tmp_path):
    root=make_target(tmp_path)
    live=root/'home/herizon/.config'
    (live/'xfce4/xfconf/xfce-perchannel-xml').mkdir(parents=True)
    approved=live/'xfce4/xfconf/xfce-perchannel-xml/xsettings.xml'
    approved.write_text('<channel name="xsettings" version="1.0"/>')
    expected=approved.read_bytes()
    (live/'herizon').mkdir()
    (live/'herizon/assistance-preferences.json').write_text('{"root_ids":["private"]}')
    (live/'credentials.json').write_text('private token')
    finalize(root)
    assert (root/'etc/skel/.config/xfce4/xfconf/xfce-perchannel-xml/xsettings.xml').read_bytes()==expected
    assert not (root/'etc/skel/.config/herizon').exists()
    assert not (root/'etc/skel/.config/credentials.json').exists()


def test_existing_skeleton_configuration_is_preserved(tmp_path):
    root=make_target(tmp_path)
    relative='xfce4/xfconf/xfce-perchannel-xml/xsettings.xml'
    live=root/'home/herizon/.config'/relative
    live.parent.mkdir(parents=True)
    live.write_text('live default')
    existing=root/'etc/skel/.config'/relative
    existing.parent.mkdir(parents=True)
    existing.write_text('existing reviewed default')
    finalize(root)
    assert existing.read_text()=='existing reviewed default'


def test_dbus_identity_symlink_is_unlinked_without_following_it(tmp_path):
    root = make_target(tmp_path)
    (root / 'var/lib/dbus').mkdir(parents=True)
    outside = tmp_path / 'host-machine-id'
    outside.write_text('keep host identity')
    (root / 'var/lib/dbus/machine-id').symlink_to(outside)
    finalize(root)
    assert outside.read_text() == 'keep host identity'
    assert not (root / 'var/lib/dbus/machine-id').is_symlink()
