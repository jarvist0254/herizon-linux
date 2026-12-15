import pytest
from PySide6.QtCore import QByteArray
from PySide6.QtDBus import QDBusObjectPath, QDBusVariant

from li.os_assistance_protocol import DeviceView, TargetIdentity
from li.storage_assistance import StorageAdapter, UDisksBackend


def _view(device_id="disk-a", *, filesystem="ext4", mounts=(), system=False,
          digest="a" * 64, stable_id="/org/freedesktop/UDisks2/block_devices/sda1",
          uuid="1234-ABCD"):
    return DeviceView(
        device_id,
        TargetIdentity("block", stable_id, "Archive drive", digest),
        "Archive", filesystem, uuid, True, tuple(mounts), system,
    )


class FakeBackend:
    def __init__(self, views):
        self.views = {view.device_id: view for view in views}
        self.calls = []
        self.related_ids = {}

    def list_devices(self):
        return list(self.views.values())

    def resolve(self, device_id):
        if device_id not in self.views:
            raise LookupError("device unavailable")
        return self.views[device_id]

    def related_devices(self, device_id):
        members = self.related_ids.get(device_id, (device_id,))
        return [self.views[item] for item in members if item in self.views]

    def eject_postcondition(self, device_id):
        return not self.related_devices(device_id)

    def can_eject(self, device_id):
        return True

    def mount(self, device_id):
        self.calls.append(("mount", device_id))
        view = self.resolve(device_id)
        self.views[device_id] = _view(
            device_id, filesystem=view.filesystem, mounts=("/run/media/user/Archive",),
            digest=view.identity.identity_digest, stable_id=view.identity.stable_id,
        )

    def unmount(self, device_id):
        self.calls.append(("unmount", device_id))
        view = self.resolve(device_id)
        self.views[device_id] = _view(
            device_id, filesystem=view.filesystem, mounts=(),
            digest=view.identity.identity_digest, stable_id=view.identity.stable_id,
        )

    def eject(self, device_id):
        self.calls.append(("eject", device_id))
        if hasattr(self, "eject_group"):
            for member in self.eject_group:
                self.views.pop(member, None)
        else:
            self.views.pop(device_id, None)


class RegisteredBroker:
    """A registered-action callback; the effect is never called before dispatch."""
    def __init__(self, *, allow=True, invoke=True):
        self.allow = allow
        self.invoke = invoke
        self.proposals = []

    def dispatch_storage(self, proposal, effect):
        self.proposals.append(proposal)
        if not self.allow:
            raise PermissionError("storage action not registered or authorized")
        if self.invoke:
            return effect()
        return None


def test_precise_data_device_proposal_is_bound_and_postcondition_observed():
    backend = FakeBackend([_view(), _view("disk-b", stable_id="/org/freedesktop/UDisks2/block_devices/sdb1")])
    broker = RegisteredBroker()
    adapter = StorageAdapter(backend, broker)

    devices = adapter.list_devices()
    assert [device.device_id for device in devices] == ["disk-a", "disk-b"]
    proposal = adapter.propose_mount("disk-b")
    assert proposal.target.stable_id.endswith("sdb1")
    assert proposal.arguments["mount_point"] is None
    receipt = adapter.execute(proposal.proposal_id)
    assert receipt.state == "observed"
    assert receipt.after["devices"][0]["mount_points"] == ["/run/media/user/Archive"]
    assert backend.calls == [("mount", "disk-b")]
    assert broker.proposals == [proposal]


@pytest.mark.parametrize(
    "replacement",
    [
        {"digest": "b" * 64},
        {"filesystem": "vfat"},
        {"uuid": "REPLACED-UUID"},
        {"system": True},
    ],
)
def test_mount_does_not_report_observed_after_identity_or_safety_state_changes(replacement):
    class ReplacedAfterMountBackend(FakeBackend):
        def mount(self, device_id):
            self.calls.append(("mount", device_id))
            current = self.resolve(device_id)
            fields = {
                "filesystem": current.filesystem,
                "mounts": ("/run/media/user/Replacement",),
                "digest": current.identity.identity_digest,
                "stable_id": current.identity.stable_id,
                "uuid": current.uuid,
            }
            fields.update(replacement)
            self.views[device_id] = _view(device_id, **fields)

    backend = ReplacedAfterMountBackend([_view()])
    adapter = StorageAdapter(backend, RegisteredBroker())
    receipt = adapter.execute(adapter.propose_mount("disk-a").proposal_id)
    assert receipt.state in {"failed", "uncertain"}
    assert backend.calls == [("mount", "disk-a")]


@pytest.mark.parametrize("view,reason", [
    (_view(system=True, mounts=("/",)), "(?i)system"),
    (_view(filesystem="crypto_LUKS"), "(?i)unsupported"),
    (_view(filesystem=None), "(?i)unsupported"),
    (_view(mounts=("/run/media/user/Archive",)), "(?i)mounted"),
])
def test_unsafe_or_already_mounted_devices_are_refused(view, reason):
    with pytest.raises(ValueError, match=reason):
        StorageAdapter.validate_device(view)


def test_model_cannot_select_mount_point_or_device_by_label():
    backend = FakeBackend([_view(), _view("disk-b")])
    adapter = StorageAdapter(backend, RegisteredBroker())
    with pytest.raises(ValueError, match="mount point"):
        adapter.propose_mount("disk-a", "/tmp/model-chosen")
    assert len(adapter.list_devices()) == 2
    # An opaque ID is mandatory; a label is never resolved as an identifier.
    with pytest.raises(LookupError):
        adapter.propose_mount("Archive")


def test_changed_identity_and_expired_or_invalidated_proposals_never_dispatch():
    now = [100.0]
    backend = FakeBackend([_view()])
    broker = RegisteredBroker()
    adapter = StorageAdapter(backend, broker, clock=lambda: now[0])
    proposal = adapter.propose_mount("disk-a")
    backend.views["disk-a"] = _view(digest="b" * 64)
    receipt = adapter.execute(proposal.proposal_id)
    assert receipt.state in {"failed", "uncertain"}
    assert backend.calls == []
    assert not broker.proposals

    fresh = adapter.propose_mount("disk-a")
    now[0] += 61
    assert adapter.execute(fresh.proposal_id).state in {"failed", "uncertain"}
    assert backend.calls == []
    current = adapter.propose_mount("disk-a")
    adapter.invalidate_proposals()
    assert adapter.execute(current.proposal_id).state in {"failed", "uncertain"}
    assert backend.calls == []


def test_broker_denial_and_missing_registered_callback_fail_closed():
    backend = FakeBackend([_view()])
    denied = StorageAdapter(backend, RegisteredBroker(allow=False))
    receipt = denied.execute(denied.propose_mount("disk-a").proposal_id)
    assert receipt.state in {"failed", "uncertain"}
    assert backend.calls == []

    missing = StorageAdapter(backend, object())
    proposal = missing.propose_mount("disk-a")
    receipt = missing.execute(proposal.proposal_id)
    assert receipt.state in {"failed", "uncertain"}
    assert backend.calls == []


def test_registered_action_without_effect_is_failed_never_observed_success():
    backend = FakeBackend([_view()])
    adapter = StorageAdapter(backend, RegisteredBroker(invoke=False))
    receipt = adapter.execute(adapter.propose_mount("disk-a").proposal_id)
    assert receipt.state == "failed"
    assert backend.calls == []


def test_eject_unmounts_every_affected_filesystem_before_eject():
    first = _view("part-a", mounts=("/run/media/user/A",), stable_id="/block_devices/sdc1")
    second = _view("part-b", mounts=("/run/media/user/B",), stable_id="/block_devices/sdc2")
    backend = FakeBackend([first, second])
    backend.eject_group = ("part-a", "part-b")
    backend.related_ids = {"part-a": ("part-a", "part-b"), "part-b": ("part-a", "part-b")}
    adapter = StorageAdapter(backend, RegisteredBroker())
    receipt = adapter.execute(adapter.propose_eject("part-a").proposal_id)
    assert receipt.state == "observed"
    assert backend.calls == [("unmount", "part-a"), ("unmount", "part-b"), ("eject", "part-a")]


def test_busy_sibling_prevents_drive_eject():
    first = _view("part-a", mounts=("/run/media/user/A",), stable_id="/block_devices/sdc1")
    second = _view("part-b", mounts=("/run/media/user/B",), stable_id="/block_devices/sdc2")

    class BusyBackend(FakeBackend):
        def unmount(self, device_id):
            self.calls.append(("unmount", device_id))
            if device_id == "part-a":
                super().unmount(device_id)
            else:
                raise OSError("busy")

    backend = BusyBackend([first, second])
    backend.related_ids = {"part-a": ("part-a", "part-b"), "part-b": ("part-a", "part-b")}
    adapter = StorageAdapter(backend, RegisteredBroker())
    receipt = adapter.execute(adapter.propose_eject("part-a").proposal_id)
    assert receipt.state in {"failed", "uncertain"}
    assert ("eject", "part-a") not in backend.calls


def test_unmount_without_absent_mount_postcondition_prevents_drive_eject():
    class StuckBackend(FakeBackend):
        def unmount(self, device_id):
            self.calls.append(("unmount", device_id))

    view = _view("part-a", mounts=("/run/media/user/A",), stable_id="/block_devices/sdc1")
    backend = StuckBackend([view])
    adapter = StorageAdapter(backend, RegisteredBroker())
    receipt = adapter.execute(adapter.propose_eject("part-a").proposal_id)
    assert receipt.state == "uncertain"
    assert backend.calls == [("unmount", "part-a")]
    assert ("eject", "part-a") not in backend.calls


def test_non_ejectable_drive_is_refused_before_unmount():
    view = _view("part-a", mounts=("/run/media/user/A",), stable_id="/block_devices/sdc1")
    backend = FakeBackend([view])
    backend.can_eject = lambda _device_id: False
    adapter = StorageAdapter(backend, RegisteredBroker())
    with pytest.raises(ValueError, match="cannot be safely ejected"):
        adapter.propose_eject("part-a")
    assert backend.calls == []


def test_eject_missing_target_with_sibling_still_present_is_not_observed():
    first = _view("part-a", stable_id="/block_devices/sdc1")
    second = _view("part-b", stable_id="/block_devices/sdc2")
    backend = FakeBackend([first, second])
    backend.related_ids = {"part-a": ("part-a", "part-b"), "part-b": ("part-a", "part-b")}
    adapter = StorageAdapter(backend, RegisteredBroker())
    proposal = adapter.propose_eject("part-a")
    backend.eject_group = ("part-a",)
    receipt = adapter.execute(proposal.proposal_id)
    assert receipt.state == "uncertain"


def test_eject_does_not_proceed_when_a_planned_child_disappears_before_final_check():
    class VanishingChildBackend(FakeBackend):
        def __init__(self, views):
            super().__init__(views)
            self.part_b_resolves = 0

        def resolve(self, device_id):
            if device_id == "part-b":
                self.part_b_resolves += 1
                # Proposal-time resolution is 0; execution preflight is 1;
                # eject snapshot is 2; child iteration is 3; final check is 4.
                if self.part_b_resolves == 4:
                    self.views.pop("part-b", None)
            return super().resolve(device_id)

    first = _view("part-a", stable_id="/block_devices/sdc1")
    second = _view("part-b", stable_id="/block_devices/sdc2")
    backend = VanishingChildBackend([first, second])
    backend.related_ids = {"part-a": ("part-a", "part-b"), "part-b": ("part-a", "part-b")}
    backend.eject_group = ("part-a",)
    adapter = StorageAdapter(backend, RegisteredBroker())
    receipt = adapter.execute(adapter.propose_eject("part-a").proposal_id)
    assert receipt.state in {"failed", "uncertain"}
    assert ("eject", "part-a") not in backend.calls


def test_eject_accepts_unmounted_stale_block_objects_after_drive_reports_media_unavailable():
    class MediaUnavailableBackend(FakeBackend):
        def eject(self, device_id):
            self.calls.append(("eject", device_id))

        def eject_postcondition(self, device_id):
            return True

    first = _view("part-a", stable_id="/block_devices/sdc1")
    second = _view("part-b", stable_id="/block_devices/sdc2")
    backend = MediaUnavailableBackend([first, second])
    backend.related_ids = {"part-a": ("part-a", "part-b"), "part-b": ("part-a", "part-b")}
    adapter = StorageAdapter(backend, RegisteredBroker())
    receipt = adapter.execute(adapter.propose_eject("part-a").proposal_id)
    assert receipt.state == "observed"
    assert backend.calls == [("eject", "part-a")]


def test_udisks_backend_uses_object_manager_and_binds_drive_and_mount_state():
    block_a = QDBusObjectPath("/org/freedesktop/UDisks2/block_devices/sda1")
    drive = QDBusObjectPath("/org/freedesktop/UDisks2/drives/USB_DISK_01")
    objects = {
        block_a: {
            "org.freedesktop.UDisks2.Block": {
                "Device": QDBusVariant(QByteArray(b"/dev/sda1\x00")), "PreferredDevice": b"/dev/sda1\x00",
                "IdUUID": QDBusVariant("1234-ABCD"), "IdType": "ext4", "IdLabel": "Archive",
                "Drive": drive, "Major": 8, "Minor": 1, "CryptoBackingDevice": "/",
            },
            "org.freedesktop.UDisks2.Filesystem": {"MountPoints": [QByteArray(b"/run/media/test/Archive\x00")]},
        },
        drive: {"org.freedesktop.UDisks2.Drive": {
            "Serial": "USB-ONE", "Removable": True, "Ejectable": True, "MediaAvailable": True,
        }},
    }

    class Transport:
        def __init__(self): self.calls = []
        def get_managed_objects(self):
            self.calls.append("GetManagedObjects")
            return objects
        def call(self, path, interface, method, options):
            self.calls.append((path, interface, method, options))
            return [b"/run/media/test/Archive\x00"]

    transport = Transport()
    protection = StorageAdapterProtection()
    backend = UDisksBackend(transport=transport, protection=protection)
    before = backend.list_devices()[0]
    assert transport.calls == ["GetManagedObjects"]
    assert before.mount_points == ("/run/media/test/Archive",)
    assert backend.eject_postcondition(before.device_id) is False
    objects[block_a]["org.freedesktop.UDisks2.Filesystem"]["MountPoints"] = []
    unmounted = backend.list_devices()[0]
    assert unmounted.mount_points == ()
    assert before.identity.identity_digest == unmounted.identity.identity_digest
    objects[drive]["org.freedesktop.UDisks2.Drive"]["Serial"] = "USB-TWO"
    after = backend.list_devices()[0]
    assert before.identity.identity_digest != after.identity.identity_digest
    backend.mount(before.device_id)
    assert transport.calls[-1][2] == "Mount"
    protection.protected.add("8:1")
    assert backend.list_devices()[0].system_or_boot is True
    objects[drive]["org.freedesktop.UDisks2.Drive"]["MediaAvailable"] = False
    assert backend.eject_postcondition(before.device_id) is True


class StorageAdapterProtection:
    """No protected paths in the isolated object-manager fixture."""
    def __init__(self):
        self.protected = set()
    def protected_devices(self):
        return set(self.protected)
    def protected_mounts(self):
        return set()


def test_device_validation_requires_resolved_identity():
    view = _view(digest="")
    with pytest.raises(ValueError, match="identity"):
        StorageAdapter.validate_device(view)


def test_changed_target_object_path_is_refused_even_with_unchanged_digest():
    class RetargetedBackend(FakeBackend):
        def mount(self, device_id):
            self.calls.append(("mount", device_id))
            current = self.resolve(device_id)
            self.views[device_id] = _view(
                device_id,
                mounts=("/run/media/user/Archive",),
                digest=current.identity.identity_digest,
                stable_id="/org/freedesktop/UDisks2/block_devices/sdb99",
            )

    backend = RetargetedBackend([_view()])
    adapter = StorageAdapter(backend, RegisteredBroker())
    receipt = adapter.execute(adapter.propose_mount("disk-a").proposal_id)
    assert receipt.state == "uncertain"
    assert backend.calls == [("mount", "disk-a")]


def test_device_that_disappears_before_execute_is_uncertain_with_no_effect():
    mount_backend = FakeBackend([_view()])
    mount_broker = RegisteredBroker()
    mount_adapter = StorageAdapter(mount_backend, mount_broker)
    mount_proposal = mount_adapter.propose_mount("disk-a")
    mount_backend.views.pop("disk-a", None)
    mount_receipt = mount_adapter.execute(mount_proposal.proposal_id)
    assert mount_receipt.state in {"failed", "uncertain"}
    assert mount_backend.calls == []
    assert mount_broker.proposals == []

    first = _view("part-a", stable_id="/block_devices/sdc1")
    second = _view("part-b", stable_id="/block_devices/sdc2")
    eject_backend = FakeBackend([first, second])
    eject_backend.related_ids = {"part-a": ("part-a", "part-b"), "part-b": ("part-a", "part-b")}
    eject_broker = RegisteredBroker()
    eject_adapter = StorageAdapter(eject_backend, eject_broker)
    eject_proposal = eject_adapter.propose_eject("part-a")
    eject_backend.views.clear()
    eject_receipt = eject_adapter.execute(eject_proposal.proposal_id)
    assert eject_receipt.state in {"failed", "uncertain"}
    assert eject_backend.calls == []
    assert eject_broker.proposals == []


def test_eject_refuses_a_system_partition_sibling_on_the_same_drive():
    first = _view("part-a", stable_id="/block_devices/sdc1")
    system = _view("part-b", stable_id="/block_devices/sdc2", system=True)
    backend = FakeBackend([first, system])
    backend.related_ids = {"part-a": ("part-a", "part-b"), "part-b": ("part-a", "part-b")}
    adapter = StorageAdapter(backend, RegisteredBroker())

    with pytest.raises(ValueError, match="(?i)manual administration"):
        adapter.propose_eject("part-a")
    assert backend.calls == []


def test_eject_target_identity_change_before_execute_is_refused():
    first = _view("part-a", stable_id="/block_devices/sdc1")
    second = _view("part-b", stable_id="/block_devices/sdc2")
    backend = FakeBackend([first, second])
    backend.related_ids = {"part-a": ("part-a", "part-b"), "part-b": ("part-a", "part-b")}
    adapter = StorageAdapter(backend, RegisteredBroker())
    proposal = adapter.propose_eject("part-a")

    backend.views["part-a"] = _view("part-a", stable_id="/block_devices/sdc1", digest="c" * 64)

    receipt = adapter.execute(proposal.proposal_id)
    assert receipt.state in {"failed", "uncertain"}
    assert backend.calls == []


def test_udisks_crypto_and_drive_level_protection_marks_system_devices():
    drive_path = "/org/freedesktop/UDisks2/drives/USB_DISK_01"
    a_path = "/org/freedesktop/UDisks2/block_devices/sda1"
    b_path = "/org/freedesktop/UDisks2/block_devices/sda2"
    crypto_drive_path = "/org/freedesktop/UDisks2/drives/USB_ENC_01"
    crypto_path = "/org/freedesktop/UDisks2/block_devices/sdb1"
    objects = {
        QDBusObjectPath(a_path): {
            "org.freedesktop.UDisks2.Block": {
                "Device": QDBusVariant(QByteArray(b"/dev/sda1\x00")), "PreferredDevice": b"/dev/sda1\x00",
                "IdUUID": QDBusVariant("ABCD-EF01"), "IdType": "vfat", "IdLabel": "Boot",
                "Drive": QDBusObjectPath(drive_path), "Major": 8, "Minor": 1, "CryptoBackingDevice": "/",
            },
            "org.freedesktop.UDisks2.Filesystem": {"MountPoints": [QByteArray(b"/boot/efi\x00")]},
        },
        QDBusObjectPath(b_path): {
            "org.freedesktop.UDisks2.Block": {
                "Device": QDBusVariant(QByteArray(b"/dev/sda2\x00")), "PreferredDevice": b"/dev/sda2\x00",
                "IdUUID": QDBusVariant("1234-5678"), "IdType": "ext4", "IdLabel": "Data",
                "Drive": QDBusObjectPath(drive_path), "Major": 8, "Minor": 2, "CryptoBackingDevice": "/",
            },
            "org.freedesktop.UDisks2.Filesystem": {"MountPoints": []},
        },
        QDBusObjectPath(crypto_path): {
            "org.freedesktop.UDisks2.Block": {
                "Device": QDBusVariant(QByteArray(b"/dev/sdb1\x00")), "PreferredDevice": b"/dev/sdb1\x00",
                "IdUUID": QDBusVariant("LUKS-0001"), "IdType": "crypto_LUKS", "IdLabel": "",
                "Drive": QDBusObjectPath(crypto_drive_path), "Major": 8, "Minor": 16, "CryptoBackingDevice": "/dev/sdb1",
            },
        },
        QDBusObjectPath(drive_path): {"org.freedesktop.UDisks2.Drive": {
            "Serial": "USB-ONE", "Removable": True, "Ejectable": True, "MediaAvailable": True,
        }},
        QDBusObjectPath(crypto_drive_path): {"org.freedesktop.UDisks2.Drive": {
            "Serial": "ENC-ONE", "Removable": True, "Ejectable": True, "MediaAvailable": True,
        }},
    }

    class Transport:
        def get_managed_objects(self):
            return objects

    protection = StorageAdapterProtection()
    backend = UDisksBackend(transport=Transport(), protection=protection)
    views = {view.identity.stable_id: view for view in backend.list_devices()}

    assert views[b_path].system_or_boot is False
    assert views[crypto_path].system_or_boot is True
    assert views[crypto_path].filesystem == "crypto_LUKS"
    with pytest.raises(ValueError, match="(?i)manual"):
        StorageAdapter.validate_device(views[crypto_path])

    protection.protected.add("8:1")
    protected_views = {view.identity.stable_id: view for view in backend.list_devices()}
    assert protected_views[a_path].system_or_boot is True
    assert protected_views[b_path].system_or_boot is True


@pytest.mark.parametrize("critical_mount", ["/", "/boot", "/boot/efi"])
def test_eject_refuses_a_child_mounted_at_a_protected_location_even_when_flag_unset(critical_mount):
    first = _view("part-a", stable_id="/block_devices/sdc1")
    critical = _view("part-b", mounts=(critical_mount,), stable_id="/block_devices/sdc2")
    backend = FakeBackend([first, critical])
    backend.related_ids = {"part-a": ("part-a", "part-b"), "part-b": ("part-a", "part-b")}
    adapter = StorageAdapter(backend, RegisteredBroker())

    with pytest.raises(ValueError, match="(?i)manual administration"):
        adapter.propose_eject("part-a")
    assert backend.calls == []


def test_eject_execute_refuses_when_a_child_gained_a_protected_mount_after_proposal():
    first = _view("part-a", stable_id="/block_devices/sdc1")
    second = _view("part-b", stable_id="/block_devices/sdc2")
    backend = FakeBackend([first, second])
    backend.related_ids = {"part-a": ("part-a", "part-b"), "part-b": ("part-a", "part-b")}
    adapter = StorageAdapter(backend, RegisteredBroker())
    proposal = adapter.propose_eject("part-a")

    backend.views["part-b"] = _view("part-b", mounts=("/",), stable_id="/block_devices/sdc2")

    receipt = adapter.execute(proposal.proposal_id)
    assert receipt.state in {"failed", "uncertain"}
    assert backend.calls == []


def test_execute_mount_refuses_a_device_mounted_at_a_protected_location():
    backend = FakeBackend([_view(mounts=("/",), system=False)])
    adapter = StorageAdapter(backend, RegisteredBroker())
    with pytest.raises(ValueError, match="(?i)manual administration"):
        adapter.propose_mount("disk-a")
    assert backend.calls == []


_UDISKS_BLOCK_A = "/org/freedesktop/UDisks2/block_devices/sda1"
_UDISKS_DRIVE = "/org/freedesktop/UDisks2/drives/USB_DISK_02"


def _udisks_objects():
    return {
        _UDISKS_BLOCK_A: {
            "org.freedesktop.UDisks2.Block": {
                "Device": b"/dev/sda1\x00", "IdUUID": "1234-ABCD", "IdType": "ext4", "IdLabel": "Archive",
                "Drive": _UDISKS_DRIVE, "Major": 8, "Minor": 1, "CryptoBackingDevice": "/",
            },
            "org.freedesktop.UDisks2.Filesystem": {"MountPoints": []},
        },
        _UDISKS_DRIVE: {"org.freedesktop.UDisks2.Drive": {
            "Serial": "USB-TWO", "Model": "Stick", "Vendor": "ACME",
            "Removable": True, "Ejectable": True, "MediaAvailable": True,
        }},
    }


class _UdisksTransport:
    def __init__(self, objects=None):
        self.objects = _udisks_objects() if objects is None else objects
        self.calls = []

    def get_managed_objects(self):
        self.calls.append("GetManagedObjects")
        return self.objects

    def call(self, path, interface, method, options):
        self.calls.append((path, interface, method))
        return None


@pytest.mark.parametrize("forged_id", [
    "Archive", "disk-a", "/dev/sda1", "udisks-zz", "udisks-" + "z" * 32, "udisks-" + "0" * 31,
    "udisks-" + "0" * 32 + "0", "", "nope", None, 7,
])
def test_udisks_device_id_must_be_an_exact_opaque_handle(forged_id):
    transport = _UdisksTransport()
    backend = UDisksBackend(transport=transport, protection=StorageAdapterProtection())

    with pytest.raises(LookupError):
        backend._path(forged_id)
    with pytest.raises(LookupError):
        backend.resolve(forged_id)
    assert [call for call in transport.calls if isinstance(call, tuple)] == []


def test_udisks_effect_paths_use_the_interface_of_the_recorded_target():
    transport = _UdisksTransport()
    backend = UDisksBackend(transport=transport, protection=StorageAdapterProtection())
    device_id = backend.list_devices()[0].device_id

    backend.mount(device_id)
    assert transport.calls[-1] == (_UDISKS_BLOCK_A, "org.freedesktop.UDisks2.Filesystem", "Mount")
    backend.unmount(device_id)
    assert transport.calls[-1] == (_UDISKS_BLOCK_A, "org.freedesktop.UDisks2.Filesystem", "Unmount")
    backend.eject(device_id)
    assert transport.calls[-1] == (_UDISKS_DRIVE, "org.freedesktop.UDisks2.Drive", "Eject")


def test_udisks_eject_is_refused_for_a_drive_without_the_ejectable_flag():
    objects = _udisks_objects()
    objects[_UDISKS_DRIVE]["org.freedesktop.UDisks2.Drive"]["Ejectable"] = False
    transport = _UdisksTransport(objects)
    backend = UDisksBackend(transport=transport, protection=StorageAdapterProtection())
    device_id = backend.list_devices()[0].device_id

    assert backend.can_eject(device_id) is False
    with pytest.raises(Exception):
        backend.eject(device_id)
    assert [call for call in transport.calls if isinstance(call, tuple)] == []


def test_udisks_objects_outside_the_udisks_tree_are_never_inventoried_or_called():
    hostile_path = "/org/freedesktop/Hostile/Block"
    objects = _udisks_objects()
    objects[hostile_path] = {
        "org.freedesktop.UDisks2.Block": {
            "Device": b"/dev/sda1\x00", "IdUUID": "1234-ABCD", "IdType": "ext4", "IdLabel": "Archive",
            "Drive": _UDISKS_DRIVE, "Major": 8, "Minor": 1, "CryptoBackingDevice": "/",
        },
        "org.freedesktop.UDisks2.Filesystem": {"MountPoints": [b"/boot\x00"]},
    }
    transport = _UdisksTransport(objects)
    backend = UDisksBackend(transport=transport, protection=StorageAdapterProtection())
    device_id = backend.list_devices()[0].device_id

    assert device_id.startswith("udisks-") and len(device_id) == len("udisks-") + 32
    backend.mount(device_id)
    backend.eject(device_id)
    for call in transport.calls:
        if isinstance(call, tuple):
            assert call[0] in (_UDISKS_BLOCK_A, _UDISKS_DRIVE)
            assert hostile_path not in call[0]
