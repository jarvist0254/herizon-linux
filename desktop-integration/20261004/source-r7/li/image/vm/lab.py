"""HZ-049 orchestration: disposable Debian-13 VM boot lab.

Qwen lane · stdlib only · Python 3.10 and 3.12.

Pipeline (each side effect injected so the durable logic is unit-testable
without VirtualBox or network):

1. **Pin** — pick the smallest suitable Debian 13 ``netinst`` amd64 ISO from
   the live ``current`` directory listing on cdimage.debian.org.
2. **Digest gate** — the published ``SHA256SUMS`` line for that exact file is
   the only trusted value; after download we recompute the digest.  A mismatch
   (or a missing published line) means *STOP*: ``boot_allowed`` is False and
   no VM may touch the image.
3. **Disposable media** — a fresh VDI inside the jail, capped by the
   :mod:`li.image.vm.vbox` envelope.
4. **VM + headless boot attempt** — through the guarded :class:`VBox` façade.
5. **Observations** — one row per sub-check named by HZ-049 (boot, install,
   reboot, offline first boot, account creation, recovery).  A row may only
   be PASS/FAIL when its raw evidence file exists and contains the recorded
   success/failure text; anything else is NOT_CHECKED.  Rendering never
   promotes NOT_CHECKED to PASS (see :func:`render_observations`).
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Sequence

from . import Verdict
from . import vbox as vb

# --------------------------------------------------------------------------
# ISO pinning (pure text processing — the network fetch is injected)
# --------------------------------------------------------------------------

DEBIAN_13_NETINST_DIR = "https://cdimage.debian.org/debian-cd/current/amd64/iso-cd/"
_NETINST_RE = re.compile(r"^(debian-13(?:\.\d+)*-amd64-netinst\.iso)$")
_HREF_RE = re.compile(r'href="(?P<href>[^"?#]+)"')
_SHA_LINE_RE = re.compile(r"^(?P<digest>[0-9a-fA-F]{64})\s+\*?(?P<name>[^\r\n]+?)\s*$")


class DigestMismatchError(RuntimeError):
    """Computed digest != published digest — the ISO must not be booted."""


def parse_listing_links(html: str) -> list[str]:
    """All plain file names from an Apache-style directory listing (no parents)."""
    names: list[str] = []
    for m in _HREF_RE.finditer(html):
        href = m.group("href")
        if href.endswith("/") or href.startswith((".", "/", "#")) or "?" in href:
            continue
        name = href.rsplit("/", 1)[-1]
        if name:
            names.append(name)
    return names


def select_netinst_iso(names: Sequence[str]) -> Optional[str]:
    """Smallest suitable Debian 13 amd64 netinst ISO in the listing (there is
    normally exactly one).  Returns None when no candidate exists."""
    candidates = sorted({n for n in names if _NETINST_RE.match(n)})
    return candidates[0] if candidates else None


def published_digest(sha256sums_text: str, iso_name: str) -> Optional[str]:
    """The published SHA-256 for *iso_name*, or None if not listed."""
    for line in sha256sums_text.splitlines():
        m = _SHA_LINE_RE.match(line.strip())
        if m and m.group("name").rsplit("/", 1)[-1] == iso_name:
            return m.group("digest").lower()
    return None


def verify_iso_digest(iso_path: Path, published: Optional[str]) -> Verdict:
    """Compute the local SHA-256 and compare with the published one.

    Returns PASS/FAIL (digest verdict), never raises for a mismatch — the
    caller must consult :func:`boot_allowed` before touching VirtualBox.
    """
    if not published or not re.match(r"^[0-9a-f]{64}$", published.lower()):
        return Verdict.NOT_CHECKED
    digest = sha256_file(iso_path)
    return Verdict.PASS if digest == published.lower() else Verdict.FAIL


def sha256_file(path: Path, chunk: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            block = fh.read(chunk)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


def boot_allowed(digest_verdict: Verdict) -> bool:
    """Gate: only an *exactly matched* published digest lets a boot proceed."""
    return digest_verdict is Verdict.PASS


# --------------------------------------------------------------------------
# Raw evidence writer
# --------------------------------------------------------------------------


def write_raw_log(raw_dir: Path, name: str, text: str) -> Path:
    raw_dir.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", name)
    if not safe.endswith(".txt"):
        safe += ".txt"
    path = raw_dir / safe
    path.write_text(text, encoding="utf-8")
    return path


# --------------------------------------------------------------------------
# Observation records
# --------------------------------------------------------------------------

#: Sub-observations named by HZ-049, in causal order.
HZ049_OBSERVATIONS: tuple[str, ...] = (
    "boot",
    "install",
    "reboot",
    "offline_first_boot",
    "account_creation",
    "recovery",
)


@dataclass(frozen=True)
class Observation:
    check_id: str
    verdict: Verdict
    evidence_file: Optional[str] = None
    raw_pattern: Optional[str] = None  # text that must appear in the evidence
    note: str = ""


def grade_observation(
    check_id: str,
    raw_dir: Path,
    *,
    evidence_file: Optional[str],
    raw_pattern: Optional[str],
    note: str = "",
) -> Observation:
    """Verdict strictly from saved raw text — never from inference.

    No evidence file, an unreadable file, or missing pattern ⇒ NOT_CHECKED.
    """
    if evidence_file is None or raw_pattern is None:
        return Observation(check_id, Verdict.NOT_CHECKED, evidence_file, raw_pattern,
                           note or "raw evidence not captured")
    path = Path(evidence_file)
    if not path.is_file():
        return Observation(check_id, Verdict.NOT_CHECKED, evidence_file, raw_pattern,
                           note or "evidence file does not exist")
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return Observation(check_id, Verdict.NOT_CHECKED, evidence_file, raw_pattern,
                           f"evidence unreadable: {exc}")
    if raw_pattern in text:
        return Observation(check_id, Verdict.PASS, evidence_file, raw_pattern, note)
    return Observation(check_id, Verdict.NOT_CHECKED, evidence_file, raw_pattern,
                       note or "pattern not present in raw evidence")


def render_observations(observations: Sequence[Observation]) -> str:
    """Markdown table; NOT_CHECKED is rendered as NOT_CHECKED (never PASS)."""
    lines = [
        "| observation | verdict | evidence (raw) | pattern | note |",
        "|---|---|---|---|---|",
    ]
    for obs in observations:
        lines.append(
            f"| {obs.check_id} | {obs.verdict.value} | "
            f"{obs.evidence_file or '—'} | `{obs.raw_pattern or '—'}` | {obs.note} |"
        )
    return "\n".join(lines)


def overall_verdict(observations: Sequence[Observation]) -> Verdict:
    """PASS only when *every* HZ-049 sub-observation exists and is PASS.  A
    partial set of PASS rows is NOT_CHECKED overall — a missing observation
    can never be absorbed into a PASS (never-PASS-promotion rule)."""
    if not observations:
        return Verdict.NOT_CHECKED
    verdicts = [o.verdict for o in observations]
    if any(v is Verdict.FAIL for v in verdicts):
        return Verdict.FAIL
    passed = {o.check_id for o in observations if o.verdict is Verdict.PASS}
    if set(HZ049_OBSERVATIONS) <= passed:
        return Verdict.PASS
    return Verdict.NOT_CHECKED


# --------------------------------------------------------------------------
# VM plan (pure) and execution (injected VBox façade)
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class LabPlan:
    vm_name: str
    ostype: str
    memory_mb: int
    cpus: int
    disk_mb: int
    iso_name: str
    sata_controller: str = "SATA"
    ide_controller: str = "IDE"


DEFAULT_LAB_PLAN = LabPlan(
    vm_name="hz049-d13",
    ostype="Debian_64",
    memory_mb=2048,
    cpus=2,
    disk_mb=12 * 1024,  # 12 GB <= 15 GB cap
    iso_name="debian-13.2.0-amd64-netinst.iso",  # replaced by pinned listing name
)


def plan_argv(plan: LabPlan, iso_path: Path, lab_root: Path) -> list[list[str]]:
    """Ordered VBoxManage argv for the disposable lab (pure; fully guarded)."""
    vdi = Path(str(lab_root / (plan.vm_name + ".vdi")))
    return [
        vb.build_createhd(plan.vm_name, plan.disk_mb, lab_root),
        vb.build_createvm(plan.vm_name, plan.ostype, lab_root, lab_root),
        vb.build_modifyvm(
            plan.vm_name,
            {
                "memory": plan.memory_mb,
                "cpus": plan.cpus,
                "nic1": "nat",
                "boot1": "dvd",
                "boot2": "disk",
                "boot3": "none",
                "boot4": "none",
            },
        ),
        vb.build_storagectl(plan.vm_name, plan.sata_controller, "sata"),
        vb.build_storagectl(plan.vm_name, plan.ide_controller, "ide"),
        vb.build_storage_attach(plan.vm_name, plan.sata_controller, 0, 0, "disk",
                                vdi, lab_root),
        vb.build_storage_attach(plan.vm_name, plan.ide_controller, 1, 0, "dvd",
                                iso_path, lab_root),
        vb.build_showvminfo(plan.vm_name),
    ]


@dataclass
class StepRecord:
    argv: list[str]
    returncode: Optional[int]
    evidence_file: str
    error: str = ""


Fetcher = Callable[[str], bytes]  # url -> body


def pin_iso(fetch: Fetcher, base_url: str = DEBIAN_13_NETINST_DIR) -> tuple[str, str]:
    """Return (iso_url, published_sha256) using only the live listing +
    SHA256SUMS from the same directory.  Raises when either is absent."""
    listing = fetch(base_url).decode("utf-8", errors="replace")
    iso = select_netinst_iso(parse_listing_links(listing))
    if iso is None:
        raise LookupError(f"no Debian 13 amd64 netinst ISO in listing {base_url}")
    sums = fetch(base_url.rstrip("/") + "/SHA256SUMS").decode("utf-8", errors="replace")
    digest = published_digest(sums, iso)
    if digest is None:
        raise LookupError(f"{iso} has no published SHA-256 line in SHA256SUMS")
    return base_url + iso, digest


def download_iso(url: str, dest_dir: Path, fetch: Fetcher,
                 lab_root: Path = vb.DEFAULT_LAB_ROOT) -> Path:
    name = url.rsplit("/", 1)[-1]
    if not re.match(r"^[A-Za-z0-9._-]+$", name):
        raise ValueError(f"unexpected ISO file name: {name!r}")
    dest = Path(vb.check_lab_path(dest_dir, lab_root)) / name
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("wb") as fh:
        fh.write(fetch(url))
    return dest


class BootLab:
    """Executes the plan with an injected guarded :class:`~li.image.vm.vbox.VBox`."""

    def __init__(self, machine: vb.VBox, raw_dir: Path, lab_root: Path) -> None:
        self.machine = machine
        self.raw_dir = raw_dir
        self.lab_root = lab_root
        self.steps: list[StepRecord] = []

    def execute_step(self, argv: Sequence[str], label: str) -> StepRecord:
        result = self.machine.run(argv)
        path = write_raw_log(self.raw_dir, label, result.as_text())
        record = StepRecord(
            argv=[str(a) for a in argv],
            returncode=result.returncode,
            evidence_file=str(path),
            error="" if result.ok else (result.stderr or result.stdout).strip(),
        )
        self.steps.append(record)
        return record

    def create_lab_vm(self, plan: LabPlan, iso_path: Path) -> list[StepRecord]:
        records: list[StepRecord] = []
        for index, argv in enumerate(plan_argv(plan, iso_path, self.lab_root)):
            record = self.execute_step(argv, f"plan-{index:02d}-{argv[0]}")
            records.append(record)
            if record.returncode != 0:
                break  # fail fast; remaining observations stay NOT_CHECKED
        return records

    def start_and_capture(self, plan: LabPlan, screenshot_path: Path,
                          label: str) -> list[StepRecord]:
        return [
            self.execute_step(vb.build_startvm(plan.vm_name), label + "-startvm"),
            self.execute_step(
                vb.build_controlvm(plan.vm_name, "screenshotpng",
                                   [str(screenshot_path)], self.lab_root),
                label + "-screenshotpng",
            ),
            self.execute_step(vb.build_showvminfo(plan.vm_name), label + "-showvminfo"),
        ]

    def shutdown(self, plan: LabPlan) -> StepRecord:
        return self.execute_step(
            vb.build_controlvm(plan.vm_name, "acpipowerbutton"), "shutdown-acpipowerbutton"
        )
