"""HZ-049/HZ-052 durable pure-logic tests (must pass with VirtualBox absent).

Covers ``li/image/vm/{vbox,lab,hardware}.py``:
command construction, VM naming guard, path jail, resource caps, NAT-only,
refusal of destructive verbs (including against the three real pre-existing
``<inaccessible>`` UUIDs measured on the host 2026-09-24 — those entries are
never touched), digest-gate stop logic, and NOT_CHECKED-never-PASS rendering.

No network, no VBoxManage, no subprocess in this file.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from li.image.vm import Verdict
from li.image.vm import hardware as hw
from li.image.vm import lab as lab
from li.image.vm import vbox as vb

# The three pre-existing <inaccessible> UUIDs measured on the host today
# (raw: VBoxManage list vms, 2026-09-24).  Embedded as literals so the tests
# run with VirtualBox absent; they exist to prove the guard refuses them.
FOREIGN_UUIDS = (
    "{3aadd6c7-7c06-4c92-8816-6abfb95a5bdb}",
    "{4c63861d-d9ef-47f4-a032-fc04d0d581ee}",
    "{0b1a8743-ff14-4de2-a591-65709c467100}",
)

JAIL = "J:/vm-jail" if os.name == "nt" else "/vm-jail-nonexistent"


class FakeRunner:
    """Records argv, returns scripted results; never executes anything."""

    def __init__(self, results=None):
        self.calls: list[list[str]] = []
        self._results = results or []

    def __call__(self, argv):
        argv = [str(a) for a in argv]
        self.calls.append(argv)
        if self._results:
            r = self._results.pop(0)
        else:
            r = vb.CommandResult(tuple(argv), 0, "", "")
        return r


def _res(rc=0, stdout="", stderr=""):
    return vb.CommandResult(("x",), rc, stdout, stderr)


# ---------------------------------------------------------------------------
# command construction (pure builders)
# ---------------------------------------------------------------------------


def test_build_createvm_argv_exact():
    argv = vb.build_createvm("hz049-d13", "Debian_64", JAIL, JAIL)
    assert argv == [
        "createvm", "--name", "hz049-d13", "--ostype", "Debian_64",
        "--register", "--basefolder", vb.check_lab_path(JAIL, JAIL),
    ]


def test_build_createhd_argv_and_suffix():
    argv = vb.build_createhd("hz049-d13", 12288, JAIL)
    expected = vb.check_lab_path("hz049-d13", JAIL) + ".vdi"
    assert argv == ["createmedium", "disk", "--filename", expected,
                    "--size", "12288", "--format", "VDI"]


def test_build_modifyvm_caps_and_nic():
    argv = vb.build_modifyvm("hz049-a", {"memory": 2048, "cpus": 2, "nic1": "nat",
                                         "boot1": "dvd", "boot2": "disk"})
    assert argv[:2] == ["modifyvm", "hz049-a"]
    assert "--memory" in argv and "2048" in argv
    assert "--nic1" in argv and "nat" in argv


def test_build_startvm_headless_only():
    assert vb.build_startvm("hz049-a") == ["startvm", "hz049-a", "--type", "headless"]
    with pytest.raises(vb.VBoxSafetyError):
        vb.build_startvm("hz049-a", mode="gui")


def test_build_controlvm_screenshot_path_jailed():
    argv = vb.build_controlvm("hz049-a", "screenshotpng", ["hz049-shot.png"], JAIL)
    assert argv == ["controlvm", "hz049-a", "screenshotpng",
                    vb.check_lab_path("hz049-shot.png", JAIL)]
    with pytest.raises(vb.VBoxSafetyError):
        vb.build_controlvm("hz049-a", "screenshotpng", ["C:/Users/user/x.png"], JAIL)


def test_build_storage_attach_medium_inside_jail():
    argv = vb.build_storage_attach("hz049-a", "IDE", 1, 0, "dvd",
                                   JAIL + "/debian.iso", JAIL)
    assert "--medium" in argv and argv[-1] == vb.check_lab_path(JAIL + "/debian.iso", JAIL)
    # detach is allowed and needs no jail path
    argv = vb.build_storage_attach("hz049-a", "IDE", 1, 0, "dvd", "none", JAIL)
    assert argv[-1] == "none"
    with pytest.raises(vb.VBoxSafetyError):
        vb.build_storage_attach("hz049-a", "IDE", 1, 0, "dvd",
                                "C:/Windows/x.iso", JAIL)


def test_list_commands_builders():
    assert vb.build_list_vms() == ["list", "vms"]
    assert vb.build_list_hdds() == ["list", "hdds"]


# ---------------------------------------------------------------------------
# naming guard
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad", [
    "MyVM", "vb-1", "hz049", "hz049-", "hz049-evil/../x", "hz049 space",
    "hz049-;rm", "{3aadd6c7-7c06-4c92-8816-6abfb95a5bdb}",
])
def test_vm_name_rejected(bad):
    with pytest.raises(vb.VBoxSafetyError):
        vb.check_vm_name(bad)


def test_vm_name_accepted():
    assert vb.check_vm_name("hz049-d13") == "hz049-d13"
    assert vb.check_vm_name("hz049-probe_2") == "hz049-probe_2"


def test_modifyvm_refuses_foreign_vm():
    with pytest.raises(vb.VBoxSafetyError):
        vb.build_modifyvm("Windows 10", {"memory": 512})


# ---------------------------------------------------------------------------
# path jail
# ---------------------------------------------------------------------------


def test_jail_allows_inside_and_root_itself(tmp_path):
    root = str(tmp_path / "vm-lab")
    Path(root).mkdir()
    assert vb.check_lab_path(root + "/a.vdi", root)
    assert vb.check_lab_path("a.vdi", root)  # relative resolves inside


@pytest.mark.parametrize("bad", [
    "C:\\Users\\user\\VirtualBox VMs\\disk.vdi",
    "../outside.vdi",
    "vm-lab/../../Windows/escape.vdi",
    "\\\\server\\share\\x.vdi",
    "//server/share/x.vdi",
])
def test_jail_refuses_escape(tmp_path, bad):
    root = tmp_path / "vm-lab"
    root.mkdir()
    with pytest.raises(vb.VBoxSafetyError):
        vb.check_lab_path(bad, str(root))


def test_jail_absolute_outside_refused_even_under_drive(tmp_path):
    root = tmp_path / "vm-lab"
    root.mkdir()
    outside = str(tmp_path.parent / "elsewhere.vdi")
    with pytest.raises(vb.VBoxSafetyError):
        vb.check_lab_path(outside, str(root))


def test_jail_case_sensitivity_is_platform_honest(tmp_path):
    import os

    root = tmp_path / "vm-lab"
    root.mkdir()
    alt = vb.check_lab_path(str(root), str(root))
    if os.name == "nt":
        # same root, different case must be accepted on Windows
        assert vb.check_lab_path(alt.upper(), str(root))
    else:
        # POSIX paths are case-sensitive: the upper-cased name is a *different*
        # path and must be refused, never absorbed into the jail.
        with pytest.raises(vb.VBoxSafetyError):
            vb.check_lab_path(alt.upper(), str(root))


def test_jail_refuses_windows_paths_on_posix_and_traversal_always(tmp_path):
    import os

    root = tmp_path / "vm-lab"
    root.mkdir()
    if os.sep != "\\":
        # Windows-style values cannot smuggle into the jail on a POSIX host
        with pytest.raises(vb.VBoxSafetyError):
            vb.check_lab_path("C:\\Users\\user\\x.vdi", str(root))
        with pytest.raises(vb.VBoxSafetyError):
            vb.check_lab_path("C:/Windows/x.vdi", str(root))


def test_jail_rejects_nul(tmp_path):
    with pytest.raises(vb.VBoxSafetyError):
        vb.check_lab_path("a\x00b.vdi", str(tmp_path))


# ---------------------------------------------------------------------------
# resource caps
# ---------------------------------------------------------------------------


def test_memory_cap():
    assert vb.check_memory_mb(4096) == 4096
    with pytest.raises(vb.VBoxSafetyError):
        vb.check_memory_mb(8192)
    with pytest.raises(vb.VBoxSafetyError):
        vb.check_memory_mb(0)


def test_cpu_cap():
    assert vb.check_cpus(2) == 2
    with pytest.raises(vb.VBoxSafetyError):
        vb.check_cpus(4)


def test_disk_cap():
    assert vb.check_disk_mb(15 * 1024) == 15 * 1024
    with pytest.raises(vb.VBoxSafetyError):
        vb.check_disk_mb(16 * 1024)


def test_modifyvm_builder_enforces_caps():
    with pytest.raises(vb.VBoxSafetyError):
        vb.build_modifyvm("hz049-a", {"memory": 8192})
    with pytest.raises(vb.VBoxSafetyError):
        vb.build_modifyvm("hz049-a", {"cpus": 8})
    with pytest.raises(vb.VBoxSafetyError):
        vb.build_modifyvm("hz049-a", {"--totally-unknown": "x"})


def test_nic_nat_only():
    assert vb.check_nic_attachment("nat") == "nat"
    for bad in ("bridged", "hostonly", "internal", "BridgedAdapter"):
        with pytest.raises(vb.VBoxSafetyError):
            vb.check_nic_attachment(bad)
    with pytest.raises(vb.VBoxSafetyError):
        vb.build_modifyvm("hz049-a", {"nic1": "bridged"})


# ---------------------------------------------------------------------------
# destructive-verb refusal (including the real foreign UUIDs)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("uuid", FOREIGN_UUIDS)
def test_deletevm_of_foreign_uuid_refused(uuid):
    with pytest.raises(vb.VBoxSafetyError):
        vb.assert_non_destructive(["deletevm", uuid, "--delete"])
    with pytest.raises(vb.VBoxSafetyError):
        vb.VBox(FakeRunner(), JAIL).run(["deletevm", uuid])


@pytest.mark.parametrize("uuid", FOREIGN_UUIDS)
def test_unregistervm_and_closemedium_refused(uuid):
    for argv in (
        ["unregistervm", uuid],
        ["unregistervm", "somevm", "--delete"],
        ["closemedium", "disk", uuid],
        ["closemedium", "dvd", uuid],
    ):
        with pytest.raises(vb.VBoxSafetyError):
            vb.assert_non_destructive(argv)


def test_snapshot_and_discard_refused_on_any_vm():
    for argv in (["snapshot", "hz049-a", "takesnapshot", "s1"],
                 ["discardstate", "hz049-a"]):
        with pytest.raises(vb.VBoxSafetyError):
            vb.assert_non_destructive(argv)


def test_vbox_run_revalidates_hand_assembled_argv():
    """Even argv not produced by builders cannot smuggle a foreign path or a
    destructive verb through VBox.run()."""
    runner = FakeRunner()
    box = vb.VBox(runner, JAIL)
    with pytest.raises(vb.VBoxSafetyError):
        box.run(["createmedium", "disk", "--filename", "C:/Windows/evil.vdi",
                 "--size", "1000"])
    with pytest.raises(vb.VBoxSafetyError):
        box.run(["modifyvm", "other-vm", "--memory", "8192"])
    with pytest.raises(vb.VBoxSafetyError):
        box.run(["modifyvm", "hz049-a", "--nic1", "hostonly"])
    assert runner.calls == []  # nothing reached the runner


def test_vbox_run_forwards_clean_argv():
    runner = FakeRunner([_res(stdout="OK")])
    box = vb.VBox(runner, JAIL)
    out = box.run(["list", "vms"])
    assert out.stdout == "OK"
    assert runner.calls == [["list", "vms"]]


def test_controlvm_reset_refused():
    with pytest.raises(vb.VBoxSafetyError):
        vb.build_controlvm("hz049-a", "reset")
    with pytest.raises(vb.VBoxSafetyError):
        vb.VBox(FakeRunner(), JAIL).run(["controlvm", "hz049-a", "reset"])


# ---------------------------------------------------------------------------
# digest gate (HZ-049: mismatch means STOP, never boot)
# ---------------------------------------------------------------------------

LISTING = """
<pre>
<a href="../">Parent Directory</a>
<a href="debian-13.2.0-amd64-netinst.iso">debian-13.2.0-amd..</a>
<a href="debian-13.2.0-amd64-DVD-1.iso">debian-13.2.0-amd..</a>
<a href="SHA256SUMS">SHA256SUMS</a>
<a href="SHA512SUMS">SHA512SUMS</a>
</pre>
"""

SUMS = (
    "d" * 64 + "  debian-13.2.0-amd64-DVD-1.iso\n"
    + "a" * 64 + "  debian-13.2.0-amd64-netinst.iso\n"
    + "b" * 64 + " *debian-testing.iso\n"
)


def test_parse_listing_links():
    names = lab.parse_listing_links(LISTING)
    assert "debian-13.2.0-amd64-netinst.iso" in names
    assert "../" not in names and not any(n.startswith(".") for n in names)


def test_select_netinst_prefers_netinst():
    assert lab.select_netinst_iso(
        ["debian-13.2.0-amd64-DVD-1.iso", "debian-13.2.0-amd64-netinst.iso"]
    ) == "debian-13.2.0-amd64-netinst.iso"
    assert lab.select_netinst_iso(["debian-12.0.0-amd64-netinst.iso"]) is None


def test_published_digest_lookup():
    assert lab.published_digest(SUMS, "debian-13.2.0-amd64-netinst.iso") == "a" * 64
    assert lab.published_digest(SUMS, "debian-13.2.0-amd64-DVD-1.iso") == "d" * 64
    assert lab.published_digest(SUMS, "missing.iso") is None


def test_digest_gate_stop_on_mismatch(tmp_path):
    iso = tmp_path / "debian-13.2.0-amd64-netinst.iso"
    iso.write_bytes(b"payload")
    import hashlib

    real = hashlib.sha256(b"payload").hexdigest()
    assert lab.verify_iso_digest(iso, "f" * 64) is Verdict.FAIL
    assert lab.verify_iso_digest(iso, real) is Verdict.PASS
    assert lab.verify_iso_digest(iso, None) is Verdict.NOT_CHECKED
    assert lab.boot_allowed(Verdict.PASS) is True
    assert lab.boot_allowed(Verdict.FAIL) is False
    assert lab.boot_allowed(Verdict.NOT_CHECKED) is False


def test_pin_iso_uses_injected_fetch():
    calls = []

    def fake_fetch(url):
        calls.append(url)
        if url.endswith("SHA256SUMS"):
            return SUMS.encode()
        return LISTING.encode()

    url, digest = lab.pin_iso(fake_fetch)
    assert url == lab.DEBIAN_13_NETINST_DIR + "debian-13.2.0-amd64-netinst.iso"
    assert digest == "a" * 64
    assert len(calls) == 2  # listing + sums, from the same directory


# ---------------------------------------------------------------------------
# plan argv passes the generic run-time validator (builders <-> assert_safe)
# ---------------------------------------------------------------------------


def test_lab_plan_argv_passes_generic_guard(tmp_path):
    root = tmp_path / "vm-lab"
    root.mkdir()
    iso = root / "debian-13.2.0-amd64-netinst.iso"
    iso.write_bytes(b"")
    plan = lab.LabPlan(vm_name="hz049-d13", ostype="Debian_64", memory_mb=2048,
                       cpus=2, disk_mb=12288,
                       iso_name="debian-13.2.0-amd64-netinst.iso")
    for argv in lab.plan_argv(plan, iso, root):
        vb.assert_safe_command(argv, str(root))  # must not raise


def test_lab_plan_argv_rejects_oversize_memory(tmp_path):
    root = tmp_path / "vm-lab"
    root.mkdir()
    plan = lab.LabPlan(vm_name="hz049-big", ostype="Debian_64", memory_mb=8192,
                       cpus=2, disk_mb=12288, iso_name="x.iso")
    with pytest.raises(vb.VBoxSafetyError):
        lab.plan_argv(plan, root / "x.iso", root)


# ---------------------------------------------------------------------------
# BootLab end-to-end with fake runner: fail-fast + raw evidence
# ---------------------------------------------------------------------------


def test_bootlab_fail_fast_records_raw(tmp_path):
    root = tmp_path / "vm-lab"
    raw = tmp_path / "raw"
    (root).mkdir()
    iso = root / "debian-13.2.0-amd64-netinst.iso"
    iso.write_bytes(b"")
    runner = FakeRunner([_res(), _res(rc=1, stderr="VBOX_E_FAIL")])
    box = vb.VBox(runner, str(root))
    labobj = lab.BootLab(box, raw, root)
    plan = lab.LabPlan(vm_name="hz049-d13", ostype="Debian_64", memory_mb=2048,
                       cpus=2, disk_mb=12288, iso_name=iso.name)
    recs = labobj.create_lab_vm(plan, iso)
    assert len(recs) == 2  # stopped at first failure
    assert recs[1].returncode == 1
    text = Path(recs[1].evidence_file).read_text(encoding="utf-8")
    assert "VBOX_E_FAIL" in text and "returncode 1" in text


# ---------------------------------------------------------------------------
# NOT_CHECKED-never-PASS rendering (observations + hardware passport)
# ---------------------------------------------------------------------------


def test_overall_verdict_never_pass_with_gaps():
    obs = [lab.Observation("boot", Verdict.PASS)]
    assert lab.overall_verdict(obs) is Verdict.NOT_CHECKED
    assert lab.overall_verdict([]) is Verdict.NOT_CHECKED
    full = [lab.Observation(c, Verdict.PASS) for c in lab.HZ049_OBSERVATIONS]
    assert lab.overall_verdict(full) is Verdict.PASS
    broken = full + [lab.Observation("recovery", Verdict.FAIL)]
    assert lab.overall_verdict(broken) is Verdict.FAIL


def test_render_observations_keeps_not_checked_literal():
    table = lab.render_observations([lab.Observation("install", Verdict.NOT_CHECKED)])
    assert "NOT_CHECKED" in table
    assert "PASS" not in table.split("install")[1].split("|")[1]


def test_grade_observation_requires_file_and_pattern(tmp_path):
    obs = lab.grade_observation("boot", tmp_path, evidence_file=None, raw_pattern=None)
    assert obs.verdict is Verdict.NOT_CHECKED
    missing = tmp_path / "nope.txt"
    obs = lab.grade_observation("boot", tmp_path, evidence_file=str(missing),
                                raw_pattern="grub")
    assert obs.verdict is Verdict.NOT_CHECKED
    hit = tmp_path / "raw.txt"
    hit.write_text("welcome to grub rescue>", encoding="utf-8")
    obs = lab.grade_observation("boot", tmp_path, evidence_file=str(hit),
                                raw_pattern="grub")
    assert obs.verdict is Verdict.PASS
    absent = tmp_path / "raw2.txt"
    absent.write_text("nothing useful", encoding="utf-8")
    obs = lab.grade_observation("recovery", tmp_path, evidence_file=str(absent),
                                raw_pattern="grub")
    assert obs.verdict is Verdict.NOT_CHECKED


# ---------------------------------------------------------------------------
# hardware passport
# ---------------------------------------------------------------------------


def _probe(argv, rc=0, stdout="", stderr=""):
    return hw.HardwareProbe(tuple(str(a) for a in argv), rc, stdout, stderr)


def test_vm_never_certifies_physical():
    assert hw.VM_GRAPHICS_CERTIFIES_PHYSICAL is False


def test_headline_not_checked_unless_designated_spare():
    rows = [hw.PassportRow("gpu", Verdict.PASS, "nvidia-smi", note="observed")]
    assert hw.headline_verdict(rows, designated_spare=False) is Verdict.NOT_CHECKED
    assert hw.headline_verdict(rows, designated_spare=True) is Verdict.PASS


def test_headline_not_checked_with_gaps_even_on_spare():
    rows = [
        hw.PassportRow("gpu", Verdict.PASS, "c"),
        hw.PassportRow("mic", Verdict.NOT_CHECKED, "c"),
    ]
    assert hw.headline_verdict(rows, designated_spare=True) is Verdict.NOT_CHECKED
    rows2 = rows + [hw.PassportRow("net", Verdict.FAIL, "c")]
    assert hw.headline_verdict(rows2, designated_spare=True) is Verdict.FAIL
    assert hw.headline_verdict([], designated_spare=True) is Verdict.NOT_CHECKED


def test_interactive_checks_are_not_checked_with_closing_procedure():
    rows = hw.interactive_rows()
    ids = {r.check_id for r in rows}
    assert {"microphone_capture", "suspend_resume",
            "mixed_dpi_unplug_reconnect"} <= ids
    for r in rows:
        assert r.verdict is Verdict.NOT_CHECKED
        assert "Physical" in r.note  # closing procedure recorded


def test_grade_probe_token_logic(tmp_path):
    p = _probe(["nvidia-smi"], rc=0, stdout="name\nNVIDIA GeForce RTX 5070 Ti, 591.86, 16303 MiB\n")
    ev = tmp_path / "gpu.txt"
    r = hw.grade_probe("gpu", p, ev, ["RTX 5070 Ti", "591.86"])
    assert r.verdict is Verdict.PASS
    r = hw.grade_probe("gpu", p, ev, ["RTX 4090"])
    assert r.verdict is Verdict.FAIL
    r = hw.grade_probe("gpu", _probe(["x"], rc=1, stderr="boom"), ev)
    assert r.verdict is Verdict.FAIL
    r = hw.grade_probe("inv", p, ev)
    assert r.verdict is Verdict.PARTIAL  # inventory-only never PASS


def test_render_rows_preserves_not_checked():
    table = hw.render_rows([hw.PassportRow("mic", Verdict.NOT_CHECKED, "cmd", note="n")])
    assert "| mic | NOT_CHECKED |" in table


def test_collect_passport_with_injected_runner(tmp_path):
    seen: list[list[str]] = []

    def runner(argv):
        seen.append(list(argv))
        return _probe(argv, rc=0, stdout="ok")

    rows = hw.collect_passport(runner, tmp_path, {"gpu": ("nope",)})
    gpu = next(r for r in rows if r.check_id == "gpu")
    assert gpu.verdict is Verdict.FAIL  # token absent -> honest FAIL, not PASS
    assert len(seen) == len(hw.OBSERVABLE_COMMANDS)
    # every observable command executed exactly once; interactive ones never:
    assert all("SetSuspendState" not in " ".join(c) for c in seen)
    # raw evidence written per command
    assert (tmp_path / "hz052-gpu.txt").is_file()


def test_dpi_builder_is_powershell_one_shot():
    argv = hw.build_dpi_query()
    assert argv[0] == "powershell" and "-NonInteractive" in argv
    assert "GetDpiForMonitor" in argv[-1]
