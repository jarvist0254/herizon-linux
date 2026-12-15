"""HZ-046 — Command RAG + terminal assistance (passive manifests, bounded probes).

Every rule in the brief gets a positive case *and* a discriminating negative control, so
a green run cannot be vacuous: the same constructor fed the value that must be refused
raises.

Offline and deterministic.  Nothing here executes a command: the probe tests inject a spy
runner, the inventory tests point ``build_inventory`` at ``tmp_path``, and the one test
that reads ``os.environ['PATH']`` only inspects the *string* (it is marked with
``skipif`` and guarded by a monkeypatched ``os.listdir`` tripwire).
"""
from __future__ import annotations

import ast
import dataclasses
import inspect
import os
import sys
import unicodedata
from fractions import Fraction
from pathlib import Path

import pytest

import li.cmdrag as cmdrag
from li.cmdrag import (
    COVERAGE_NOTICE,
    DEFAULT_FUZZY_CUTOFF,
    INVENTORY_MODEL_FIELDS,
    MAX_INVENTORY_ENTRIES,
    SAFE_PROBE_ALLOWLIST,
    SURFACE_EXACT,
    SURFACE_NEEDS_MANIFEST,
    SURFACE_UNSUPPORTED,
)
from li.cmdrag.complete import (
    Completion,
    CompletionError,
    CompletionResult,
    complete,
    fold_key,
)
from li.cmdrag.inventory import (
    FORBIDDEN_COMPLETENESS_FIELDS,
    CommandEntry,
    CoverageReport,
    Inventory,
    ShadowedEntry,
    SkippedRoot,
    build_inventory,
    default_is_executable,
    path_dirs_from_env,
)
from li.cmdrag.manifest import (
    VERSION_CONFLICTING,
    VERSION_NOT_OBSERVED,
    VERSION_OBSERVED,
    CommandManifest,
    HelpCapture,
    PassiveManifestError,
    build_manifest,
    digest_matches,
    manifests_by_name,
    parse_version,
)
from li.cmdrag.probes import (
    REFUSE_ALREADY_MANIFESTED,
    REFUSE_BUDGET_EXHAUSTED,
    REFUSE_DISABLED,
    REFUSE_NO_INVENTORY_ENTRY,
    REFUSE_NO_RUNNER,
    REFUSE_NOT_ALLOWLISTED,
    REFUSE_RUNNER_ERROR,
    REFUSE_UNSAFE_EXE_PATH,
    ProbeBatch,
    ProbeOutput,
    ProbePolicy,
    ProbePolicyError,
    ProbeRefusal,
    ProbeRequest,
    ProbeResult,
    is_absolute_exe_path,
    run_help_probes,
    truncate_to_bytes,
)
from li.cmdrag.surface import (
    CODE_NEEDS_MANIFEST,
    CODE_NOT_INSTALLED,
    CODE_PATH_MOVED,
    CODE_PROBE_NOT_MANIFEST,
    CODE_STALE_DIGEST,
    SurfaceDecision,
    SurfaceError,
    SurfaceReport,
    assert_no_success_claim,
    classify_command,
    classify_surface,
    probe_advisories,
)
from li.hz.availability import NON_SUCCESS_STATES, AvailabilityState
from li.hz.values import BusinessValueError

NOW = "2026-09-24T00:00:00+00:00"
LATER = "2026-09-24T00:05:00+00:00"


# --------------------------------------------------------------------------- fixtures


def capture(text: str, flag: str = "--help", captured_at: str = NOW) -> HelpCapture:
    return HelpCapture(flag=flag, text=text, captured_at=captured_at)


def make_manifest(
    name: str,
    exe_path: str,
    *,
    text: str | None = None,
    source: str = "captured:--help",
    observed_at: str = LATER,
    flag: str = "--help",
) -> CommandManifest:
    body = text if text is not None else f"{name} version 9.9.9\nusage: {name} [OPTION]\n"
    return build_manifest(
        name=name,
        exe_path=exe_path,
        source=source,
        observed_at=observed_at,
        help_captures=[capture(body, flag=flag)],
    )


def synthetic_inventory(names, *, exe_prefix: str = "/usr/bin", manifested=()) -> Inventory:
    """An inventory built in memory — no filesystem, no platform dependence."""
    filed = set(manifested)
    return Inventory(
        entries=tuple(
            CommandEntry(
                name=name,
                exe_path=f"{exe_prefix}/{name}",
                root=exe_prefix,
                origin="path",
                has_manifest=name in filed,
                entry_index=index,
            )
            for index, name in enumerate(names)
        ),
        path_dirs=(exe_prefix,),
    )


class SpyRunner:
    """Counts calls and returns scripted output; it never executes anything."""

    def __init__(self, *, text="usage: ok\n", exit_code=0, duration=0.01,
                 timed_out=False, error=None, raise_it=False, junk=False):
        self.calls: list[ProbeRequest] = []
        self.text = text
        self.exit_code = exit_code
        self.duration = duration
        self.timed_out = timed_out
        self.error = error
        self.raise_it = raise_it
        self.junk = junk

    @property
    def count(self) -> int:
        return len(self.calls)

    def __call__(self, request: ProbeRequest):
        self.calls.append(request)
        if self.raise_it:
            raise RuntimeError("simulated executor failure")
        if self.junk:
            return "not a ProbeOutput at all"
        return ProbeOutput(
            text=self.text,
            exit_code=self.exit_code,
            timed_out=self.timed_out,
            duration_seconds=self.duration,
            error=self.error,
        )


def bounded_policy(**overrides) -> ProbePolicy:
    defaults = dict(
        enabled=True,
        max_probes=4,
        per_probe_timeout_seconds=1.0,
        output_byte_cap=4096,
        total_output_byte_cap=16384,
    )
    defaults.update(overrides)
    return ProbePolicy(**defaults)


@pytest.fixture()
def bin_dir(tmp_path: Path) -> dict[str, Path]:
    """Two fake PATH directories and a declared extra root, holding only regular files."""
    first = tmp_path / "bin1"
    second = tmp_path / "bin2"
    extra = tmp_path / "extra-root"
    for root in (first, second, extra):
        root.mkdir()
    for name in ("git", "grep", "notes.txt"):
        (first / name).write_bytes(b"#!/bin/sh\n")
    (first / "subdir").mkdir()  # must never be enumerated as a command
    (second / "git").write_bytes(b"#!/bin/sh\n")  # shadowed by the first hit
    (extra / "tar").write_bytes(b"#!/bin/sh\n")
    (extra / "readme").write_bytes(b"text, not runnable\n")
    return {"first": first, "second": second, "extra": extra, "tmp": tmp_path}


def all_files(path: Path) -> bool:  # the predicate the tests inject, platform-independent
    return path.is_file()


def runnable_files(path: Path) -> bool:
    return path.is_file() and path.name not in {"readme", "notes.txt"}


# ------------------------------------------------- 1. passive manifests (never probe)


def test_manifest_carries_the_required_identity_fields_and_digest():
    record = make_manifest("git", "/usr/bin/git", text="git version 2.42.0\nusage: git\n")
    assert record.name == "git"
    assert record.version == "2.42.0"
    assert record.version_state == VERSION_OBSERVED
    assert record.exe_path == "/usr/bin/git"
    assert record.source == "captured:--help"
    assert record.observed_at == LATER
    assert record.digest.startswith("sha256:")
    assert record.schema_version == 1
    assert record.digest == make_manifest("git", "/usr/bin/git",
                                          text="git version 2.42.0\nusage: git\n").digest
    # negative control: one changed byte of help text moves the digest
    assert record.digest != make_manifest(
        "git", "/usr/bin/git", text="git version 2.42.1\nusage: git\n"
    ).digest


def test_manifest_version_is_read_from_captured_text_and_cannot_be_supplied():
    signature = inspect.signature(build_manifest)
    assert "version" not in signature.parameters
    assert not any(
        parameter.default is not inspect.Parameter.empty and callable(parameter.default)
        for parameter in signature.parameters.values()
    ), "a callable parameter would be a probe hook"
    assert not any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD for parameter in signature.parameters.values()
    ), "**kwargs would let a caller smuggle a runner in"
    with pytest.raises(TypeError):
        build_manifest(
            name="git", exe_path="/usr/bin/git", source="captured:--help",
            observed_at=LATER, help_captures=[capture("git 1.2")], version="9.9",
        )
    # and it is genuinely derived, not echoed
    record = build_manifest(
        name="git", exe_path="/usr/bin/git", source="captured:--help",
        observed_at=LATER, help_captures=[capture("git version 1.2.3\nusage\n")],
    )
    assert record.version == "1.2.3"


def test_building_a_manifest_executes_nothing_even_with_a_hostile_environment(monkeypatch):
    def tripwire(*args, **kwargs):
        raise AssertionError("manifest building executed something")

    for module, attribute in (
        (os, "system"), (os, "popen"), (os, "spawnv"), (os, "execv"),
    ):
        monkeypatch.setattr(module, attribute, tripwire, raising=False)
    monkeypatch.setitem(sys.modules, "subprocess", None)  # an import would fail outright
    record = make_manifest("ls", "/usr/bin/ls", text="ls (GNU coreutils) 9.4\nusage\n")
    assert record.version == "9.4"
    assert record.digest == make_manifest("ls", "/usr/bin/ls",
                                          text="ls (GNU coreutils) 9.4\nusage\n").digest


def test_cmdrag_source_has_no_execution_primitive_and_no_third_party_import():
    root = Path(cmdrag.__file__).resolve().parent
    sources = sorted(root.glob("*.py"))
    assert len(sources) == 6, [p.name for p in sources]
    stdlib = {
        "__future__", "abc", "ast", "collections", "contextlib", "dataclasses", "datetime",
        "difflib", "enum", "fractions", "hashlib", "json", "os", "pathlib", "re", "stat",
        "types", "unicodedata", "typing",
    }
    for path in sources:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    assert top in stdlib or top == "li", f"{path.name}: import {alias.name}"
                    assert top != "subprocess", f"{path.name} imports subprocess"
            elif isinstance(node, ast.ImportFrom):
                if node.level == 0 and node.module:
                    top = node.module.split(".")[0]
                    assert top in stdlib or top == "li", f"{path.name}: from {node.module}"
                    assert top != "subprocess", f"{path.name} imports subprocess"
            elif isinstance(node, ast.Attribute):
                owner = node.value
                if isinstance(owner, ast.Name) and owner.id in {"os", "subprocess"}:
                    assert node.attr not in {"system", "popen", "execv", "execve", "spawnv",
                                             "spawnl", "run", "Popen", "check_output"}, (
                        f"{path.name}: {owner.id}.{node.attr}"
                    )


@pytest.mark.parametrize(
    "text, expected",
    [
        ("git version 2.42.0\nusage: git add\n", "2.42.0"),
        ("GNU bash, version 5.2.15(1)-release\n", "5.2.15"),
        ("ls (GNU coreutils) 9.4\n", "9.4"),
        ("curl 8.4.0 (x86_64-pc-linux-gnu)\n", "8.4.0"),
        ("Docker version 24.0.7, build afdd53b\n", "24.0.7"),
    ],
)
def test_parse_version_reads_real_help_headlines(text, expected):
    assert parse_version([capture(text)]) == (expected, VERSION_OBSERVED)


def test_parse_version_refuses_to_guess_when_nothing_was_observed():
    version, state = parse_version([capture("Usage: thingy [-abc]\nOptions:\n  -a  all\n")])
    assert version == "" and state == VERSION_NOT_OBSERVED
    with pytest.raises(PassiveManifestError):
        CommandManifest(
            schema_version=1, name="thingy", exe_path="/usr/bin/thingy",
            source="captured:-h", observed_at=LATER, version="1.0", version_state=state,
            help_captures=[capture("Usage: thingy\n")],
        )


def test_parse_version_reports_conflict_instead_of_choosing():
    version, state = parse_version([capture("tool v1.4.0\nrelease v2.0.0\n")])
    assert version == "" and state == VERSION_CONFLICTING
    record = make_manifest("tool", "/usr/bin/tool", text="tool v1.4.0\nrelease v2.0.0\n")
    assert record.version_state == VERSION_CONFLICTING
    assert record.to_public_dict()["version"] == ""


def test_manifest_requires_captured_help_and_an_absolute_exe_path():
    with pytest.raises(PassiveManifestError):
        build_manifest(
            name="git", exe_path="/usr/bin/git", source="captured:--help",
            observed_at=LATER, help_captures=(),
        )
    with pytest.raises(PassiveManifestError):
        make_manifest("git", "git")                      # a bare name is not evidence
    with pytest.raises(PassiveManifestError):
        make_manifest("git", "/usr/bin/my git")          # whitespace in a manifest path
    with pytest.raises(PassiveManifestError):
        make_manifest("a/b", "/usr/bin/a/b")             # name is not a path
    with pytest.raises(PassiveManifestError):
        make_manifest("git", "/usr/bin/git", observed_at="yesterday")
    with pytest.raises(PassiveManifestError):
        # the record cannot be older than the evidence it files
        build_manifest(
            name="git", exe_path="/usr/bin/git", source="captured:--help",
            observed_at=NOW, help_captures=[capture("git 1.2", captured_at=LATER)],
        )


def test_manifest_source_must_be_a_passive_origin():
    for hostile in ("probe:--help", "executed at build time", "run:help", "manual note"):
        with pytest.raises(PassiveManifestError):
            make_manifest("git", "/usr/bin/git", source=hostile)
    assert make_manifest("git", "/usr/bin/git", source="package:coreutils").source == (
        "package:coreutils"
    )
    assert make_manifest("git", "/usr/bin/git", source="declared:fixture").version == "9.9.9"


def test_manifest_only_accepts_the_two_passive_help_flags():
    assert make_manifest("git", "/usr/bin/git", flag="-h").help_captures[0].flag == "-h"
    with pytest.raises(PassiveManifestError):
        capture("git version 1.2", flag="--version")


def test_manifests_by_name_rejects_a_silent_duplicate_and_a_mismatched_digest():
    indexed = manifests_by_name([make_manifest("git", "/usr/bin/git"),
                                 make_manifest("ls", "/usr/bin/ls")])
    assert set(indexed) == {"git", "ls"}
    with pytest.raises(PassiveManifestError):
        manifests_by_name([make_manifest("git", "/usr/bin/git"),
                           make_manifest("git", "/usr/bin/git")])
    record = indexed["git"]
    assert digest_matches(record, record.digest) is True
    assert digest_matches(record, "sha256:" + "0" * 64) is False


# ------------------------------------------------------------------- 2. inventory


def test_inventory_enumerates_path_then_the_declared_extra_root(bin_dir):
    inventory = build_inventory(
        path_dirs=[str(bin_dir["first"]), str(bin_dir["second"])],
        extra_roots=[str(bin_dir["extra"])],
        is_executable=runnable_files,
    )
    names = inventory.names()
    assert "git" in names and "grep" in names and "tar" in names
    assert "subdir" not in names, "a directory is not a command"
    assert "notes.txt" not in names and "readme" not in names, "predicate must be honoured"
    assert [e.origin for e in inventory.entries if e.name == "tar"] == ["extra"]
    assert inventory.entry_for("git").root == str(bin_dir["first"])
    # PATH order wins and the loser is recorded rather than dropped
    assert [s.name for s in inventory.shadowed] == ["git"]
    assert inventory.shadowed[0].kept_root == str(bin_dir["first"])
    assert len(inventory.entries) == 3


def test_inventory_marks_manifest_presence(bin_dir):
    git_manifest = make_manifest("git", str(bin_dir["first"] / "git"))
    inventory = build_inventory(
        path_dirs=[str(bin_dir["first"]), str(bin_dir["second"])],
        extra_roots=[str(bin_dir["extra"])],
        manifests={"git": git_manifest},
        is_executable=runnable_files,
    )
    assert inventory.entry_for("git").has_manifest is True
    assert inventory.entry_for("grep").has_manifest is False
    coverage = inventory.coverage()
    assert (coverage.manifested, coverage.total, coverage.unmanifested) == (1, 3, 2)
    with pytest.raises(ValueError):
        build_inventory(path_dirs=[str(bin_dir["first"])],
                        manifests={"other": git_manifest},
                        is_executable=all_files)


def test_coverage_ratio_is_below_one_when_any_command_is_unmanned(bin_dir):
    git_manifest = make_manifest("git", str(bin_dir["first"] / "git"))
    grep_manifest = make_manifest("grep", str(bin_dir["first"] / "grep"))
    inventory = build_inventory(
        path_dirs=[str(bin_dir["first"]), str(bin_dir["second"])],
        extra_roots=[str(bin_dir["extra"])],
        manifests={"git": git_manifest, "grep": grep_manifest},
        is_executable=runnable_files,
    )
    unmanned = [entry.name for entry in inventory.entries if not entry.has_manifest]
    assert unmanned == ["tar"], "the fixture must leave exactly one command unmanned"
    coverage = inventory.coverage()
    assert coverage.total == 3 and coverage.manifested == 2
    assert coverage.ratio == Fraction(2, 3)
    assert coverage.ratio < 1, "an unmanned command must pull coverage below 100%"
    assert coverage.is_partial is True
    with pytest.raises(BusinessValueError):
        coverage.percent_text()  # 66.6..% has no exact rendering; refusing beats rounding
    assert coverage.to_public_dict()["ratio_numerator"] == 2
    assert coverage.to_public_dict()["ratio_denominator"] == 3


def test_full_coverage_is_the_only_way_to_get_a_ratio_of_one():
    inventory = synthetic_inventory(["git"], manifested=["git"])
    assert inventory.coverage().ratio == Fraction(1)
    assert inventory.coverage().is_partial is False
    assert inventory.coverage().percent_text() == "100.00"


def test_empty_inventory_reports_zero_over_zero_and_is_still_partial():
    coverage = Inventory().coverage()
    assert coverage.total == 0 and coverage.manifested == 0
    assert coverage.ratio == Fraction(0) and coverage.is_partial is True
    assert coverage.percent_text() == "0.00"


def test_no_inventory_record_can_carry_an_every_command_claim():
    banned = FORBIDDEN_COMPLETENESS_FIELDS
    assert banned, "the negative list must not be empty"
    for model, fields in INVENTORY_MODEL_FIELDS.items():
        assert not (fields & banned), f"{model} exposes {fields & banned}"
    for name in banned:
        assert not hasattr(CoverageReport(total=1, manifested=0, roots_scanned=1,
                                          skipped_roots=0, shadowed=0, truncated=False), name)
        assert not hasattr(synthetic_inventory(["git"]), name)
    payload = synthetic_inventory(["git"]).coverage().to_public_dict()
    assert not (set(payload) & banned)


def test_coverage_notice_is_mandatory_and_states_the_partial_normal():
    coverage = synthetic_inventory(["git", "ls"]).coverage()
    assert coverage.notice == COVERAGE_NOTICE
    assert "not a claim" in COVERAGE_NOTICE and "normal state" in COVERAGE_NOTICE
    with pytest.raises(ValueError):
        CoverageReport(total=2, manifested=2, roots_scanned=1, skipped_roots=0,
                       shadowed=0, truncated=False, notice="every command is covered")
    with pytest.raises(ValueError):
        CoverageReport(total=1, manifested=2, roots_scanned=1, skipped_roots=0,
                       shadowed=0, truncated=False)


def test_inventory_reports_skipped_roots_instead_of_blaming_nothing(bin_dir):
    inventory = build_inventory(
        path_dirs=[str(bin_dir["first"]), str(bin_dir["tmp"] / "ghost"), "relative/bin"],
        extra_roots=[str(bin_dir["extra"])],
        is_executable=all_files,
    )
    reasons = {(skip.root, skip.reason) for skip in inventory.skipped_roots}
    assert (str(bin_dir["tmp"] / "ghost"), "MISSING") in reasons
    assert ("relative/bin", "NOT_ABSOLUTE") in reasons
    assert inventory.entry_for("git") is not None


def test_inventory_stops_at_its_entry_budget_and_says_so(bin_dir):
    inventory = build_inventory(
        path_dirs=[str(bin_dir["first"])], is_executable=all_files, max_entries=1
    )
    assert len(inventory.entries) == 1
    assert inventory.truncated is True
    assert inventory.coverage().truncated is True
    assert (str(bin_dir["first"]), "ENTRY_BUDGET") in {
        (skip.root, skip.reason) for skip in inventory.skipped_roots
    }
    with pytest.raises(ValueError):
        build_inventory(path_dirs=[str(bin_dir["first"])], max_entries=0)
    assert MAX_INVENTORY_ENTRIES > 0


def test_executable_predicate_is_platform_specific_and_reads_nothing(tmp_path):
    assert default_is_executable(tmp_path / "missing") is False
    (tmp_path / "adir").mkdir()
    assert default_is_executable(tmp_path / "adir") is False
    script = tmp_path / "tool"
    script.write_text("#!/bin/sh\n", encoding="utf-8")
    win_exe = tmp_path / "tool.exe"
    win_exe.write_bytes(b"MZ")
    if os.name == "nt":
        assert default_is_executable(win_exe) is True
        assert default_is_executable(script) is False
    else:
        assert default_is_executable(script) is False
        os.chmod(str(script), 0o111)
        assert default_is_executable(script) is True


@pytest.mark.skipif(
    not os.environ.get("PATH"), reason="guarded: no PATH to inspect in this environment"
)
def test_the_shape_of_the_real_path_string_is_readable_without_touching_a_directory(
    monkeypatch,
):
    def tripwire(*args, **kwargs):
        raise AssertionError("the PATH-shape test must not open a directory")

    monkeypatch.setattr(os, "listdir", tripwire)
    monkeypatch.setattr(os, "scandir", tripwire)
    raw = os.environ["PATH"]
    entries = path_dirs_from_env(raw)
    assert isinstance(entries, tuple) and entries
    assert all(isinstance(part, str) and part for part in entries)
    assert all(os.pathsep not in part for part in entries)
    assert len(entries) >= 1
    assert path_dirs_from_env("") == () and path_dirs_from_env(None) == ()


# ------------------------------------------------------------------- 3. completion


def test_prefix_completion_emits_exact_inventory_text_only():
    inventory = synthetic_inventory(["git", "grep", "gitk"])
    result = complete(inventory, "gi")
    assert result.texts() == ("git", "gitk")
    for candidate in result.completions:
        assert candidate.kind == "prefix"
        assert candidate.text in inventory.exact_names
        assert candidate.exact_command_text == candidate.text
    assert result.has_command_line_candidate is True
    assert result.to_public_dict()["exact_command"] == "git"


def test_completion_returns_stored_bytes_not_a_normalized_rendering():
    stored = "du\u0308fy"                      # NFD: d + u + combining diaeresis
    rendered = unicodedata.normalize("NFC", stored)  # the composed "display" form
    assert stored != rendered
    inventory = synthetic_inventory([stored, "dump"])
    result = complete(inventory, "d")
    assert stored in result.texts()
    assert rendered not in result.texts(), "a normalized copy is not command text"
    candidate = next(c for c in result.completions if c.text == stored)
    assert candidate.text.encode("utf-8") == stored.encode("utf-8")
    assert candidate.display == rendered          # display may normalize; text may not
    assert fold_key(stored) not in result.texts()


def test_completion_is_case_insensitive_in_matching_only():
    inventory = synthetic_inventory(["Git"])
    result = complete(inventory, "gi")
    assert result.texts() == ("Git",)          # exact stored case
    assert "git" not in result.texts()


def test_fuzzy_match_is_labelled_and_never_returned_as_command_text():
    inventory = synthetic_inventory(["git", "gityard"])
    result = complete(inventory, "gitt")
    assert result.completions, "the fuzzy tier must offer something close"
    assert all(candidate.kind == "fuzzy" for candidate in result.completions)
    for candidate in result.completions:
        assert candidate.text in inventory.exact_names
        assert candidate.exact_command_text is None, "close is not exact"
    assert result.exact_commands() == ()
    assert result.has_command_line_candidate is False
    assert result.to_public_dict()["exact_command"] is None
    # the prompt itself is never offered back as if it were an installed command
    assert "gitt" not in result.texts()


def test_a_close_but_not_near_enough_match_is_refused():
    inventory = synthetic_inventory(["git"])
    assert complete(inventory, "zzz").completions == ()
    assert complete(inventory, "gitx").exact_commands() == ()  # only ever fuzzy
    # turning the fuzzy tier off must not cost the operator the exact prefix tier (§5.1)
    assert complete(inventory, "gi", fuzzy=False).texts() == ("git",)
    assert complete(inventory, "gi", fuzzy=True).texts() == ("git",)
    with pytest.raises(CompletionError):
        complete(inventory, "zzz", cutoff=0.2)  # relaxing the bar is a guess, not a match
    # and a below-cutoff record cannot be hand-built either
    with pytest.raises(CompletionError):
        Completion(text="git", kind="fuzzy", score=0.31)
    with pytest.raises(CompletionError):
        Completion(text="git", kind="prefix", score=1.0)
    with pytest.raises(CompletionError):
        Completion(text="git", kind="substring")


def test_completion_refuses_a_result_whose_text_is_not_in_the_inventory():
    inventory = synthetic_inventory(["git"])
    with pytest.raises(CompletionError):
        CompletionResult(
            prompt="gi",
            ai_enabled=True,
            completions=(Completion(text="not-installed", kind="prefix"),),
            inventory_members=inventory.exact_names,
        )
    with pytest.raises(CompletionError):
        CompletionResult(
            prompt="gi",
            ai_enabled=True,
            completions=(Completion(text="gi" + "t", kind="prefix"),),
            inventory_members=frozenset(),
        )
    with pytest.raises(CompletionError):
        CompletionResult(
            prompt="gi", ai_enabled=True, completions=(),
            suggestion_state=AvailabilityState.AVAILABLE,
            inventory_members=inventory.exact_names,
        )


def test_ai_disabled_produces_identical_exact_completions():
    inventory = synthetic_inventory(["git", "grep", "gitk"])
    for prompt in ("gi", "gitt", "zzz", ""):
        with_ai = complete(inventory, prompt, ai_enabled=True)
        without_ai = complete(inventory, prompt, ai_enabled=False)
        assert with_ai.texts() == without_ai.texts(), prompt
        assert with_ai.exact_commands() == without_ai.exact_commands(), prompt
        assert with_ai.truncated == without_ai.truncated
    with_ai = complete(inventory, "gi", ai_enabled=True)
    without_ai = complete(inventory, "gi", ai_enabled=False)
    # the flag only changes the suggestion facet's honest labelling
    assert with_ai.suggestion_state is AvailabilityState.NOT_CHECKED
    assert without_ai.suggestion_state is AvailabilityState.DISABLED
    for result in (with_ai, without_ai):
        assert result.suggestions() == ()
        assert result.suggestion_state.value in NON_SUCCESS_STATES
        assert result.suggestion_fault().allowed is False
    with pytest.raises(CompletionError):
        CompletionResult(
            prompt="gi", ai_enabled=False, completions=(),
            suggestion_state=AvailabilityState.NOT_CHECKED,
            inventory_members=inventory.exact_names,
        )


def test_completion_bounds_the_result_and_flags_the_truncation():
    inventory = synthetic_inventory(["git", "gitk", "gitweb", "gitdaemon"])
    result = complete(inventory, "git", limit=2)
    assert len(result.completions) == 2
    assert result.truncated is True
    assert complete(inventory, "git", limit=10).truncated is False
    with pytest.raises(CompletionError):
        complete(inventory, "git", limit=0)
    with pytest.raises(CompletionError):
        complete(inventory, "git", limit=10_000)
    with pytest.raises(CompletionError):
        complete(inventory, ["git"])  # type: ignore[arg-type]
    with pytest.raises(CompletionError):
        complete("not an inventory", "git")  # type: ignore[arg-type]


def test_an_empty_inventory_completes_to_nothing_rather_than_erroring():
    """A guard against the difflib edge: ``get_close_matches(n=0)`` raises ValueError."""
    empty = Inventory()
    assert complete(empty, "").texts() == ()
    assert complete(empty, "git").texts() == ()
    assert complete(empty, "git", limit=1).completions == ()
    assert classify_surface(empty, {}).decisions == ()
    batch = run_help_probes(empty, policy=ProbePolicy(), runner=None)
    assert batch.requested == 0 and batch.executed == 0 and batch.refusals == ()


def test_duplicate_candidates_are_refused():
    inventory = synthetic_inventory(["git"])
    with pytest.raises(CompletionError):
        CompletionResult(
            prompt="gi", ai_enabled=True,
            completions=(Completion(text="git", kind="prefix"),
                         Completion(text="git", kind="prefix")),
            inventory_members=inventory.exact_names,
        )


# ------------------------------------------------------------------------ 4. probes


def test_zero_probes_run_when_disabled():
    spy = SpyRunner()
    inventory = synthetic_inventory(["git", "ls", "cat"])
    batch = run_help_probes(
        inventory,
        policy=bounded_policy(enabled=False, max_probes=0, per_probe_timeout_seconds=0.0,
                              output_byte_cap=0, total_output_byte_cap=0),
        runner=spy,
    )
    assert spy.count == 0
    assert batch.executed == 0 and batch.results == ()
    assert batch.requested == 3 and len(batch.refusals) == 3
    assert {refusal.code for refusal in batch.refusals} == {REFUSE_DISABLED}


def test_enabling_probes_without_a_bound_is_refused():
    with pytest.raises(ProbePolicyError):
        bounded_policy(max_probes=0)
    with pytest.raises(ProbePolicyError):
        bounded_policy(per_probe_timeout_seconds=0.0)
    with pytest.raises(ProbePolicyError):
        bounded_policy(output_byte_cap=0)
    with pytest.raises(ProbePolicyError):
        bounded_policy(total_output_byte_cap=0)
    with pytest.raises(ProbePolicyError):
        bounded_policy(max_probes=10_000)
    with pytest.raises(ProbePolicyError):
        bounded_policy(per_probe_timeout_seconds=600.0)
    with pytest.raises(ProbePolicyError):
        bounded_policy(flags=("--version",))
    with pytest.raises(ProbePolicyError):
        bounded_policy(allowlist=["git"])


def test_probe_budget_holds_against_an_adversarial_inventory():
    names = [f"cmd{i}" for i in range(900)]
    inventory = synthetic_inventory(names)
    spy = SpyRunner(text="usage\n")
    batch = run_help_probes(
        inventory,
        policy=bounded_policy(max_probes=5, allowlist=frozenset(names)),
        runner=spy,
    )
    assert spy.count == 5, "the bound must be measured in executions, not in intentions"
    assert batch.executed == 5
    assert len(batch.refusals) == 895
    assert {refusal.code for refusal in batch.refusals} == {REFUSE_BUDGET_EXHAUSTED}
    assert batch.requested == 900 == batch.executed + len(batch.refusals)
    # negative control: a batch that overran the budget cannot be constructed
    with pytest.raises(ProbePolicyError):
        ProbeBatch(policy=bounded_policy(max_probes=2), results=batch.results,
                   refusals=(), requested=5)
    with pytest.raises(ProbePolicyError):
        ProbeBatch(policy=bounded_policy(), results=(), refusals=(), requested=7)


def test_total_output_budget_is_enforced_before_the_next_call():
    spy = SpyRunner(text="x" * 400)
    inventory = synthetic_inventory(["git", "ls", "cat"])
    batch = run_help_probes(
        inventory,
        policy=bounded_policy(max_probes=10, output_byte_cap=512, total_output_byte_cap=900),
        runner=spy,
    )
    assert spy.count == 1, "another 512-byte probe would not fit in the 400 bytes left"
    assert batch.executed == 1 and batch.output_bytes == 400
    assert batch.refusal_codes()["ls"] == REFUSE_BUDGET_EXHAUSTED
    assert batch.refusal_codes()["cat"] == REFUSE_BUDGET_EXHAUSTED
    assert batch.requested == 3 == batch.executed + len(batch.refusals)


def test_over_cap_output_is_truncated_and_flagged_not_accepted():
    hostile = "usage: thingy\n" + ("A" * 5000)
    spy = SpyRunner(text=hostile)
    batch = run_help_probes(
        synthetic_inventory(["thingy-not-listed"], ),
        policy=bounded_policy(allowlist=frozenset({"thingy-not-listed"}), output_byte_cap=64),
        runner=spy,
    )
    assert batch.executed == 1
    result = batch.results[0]
    assert result.truncated is True
    assert result.flagged is True
    assert result.accepted is False
    assert result.byte_size <= 64 < result.reported_bytes
    assert len(result.text.encode("utf-8")) == result.byte_size
    assert batch.accepted_names() == ()
    # a truncated probe still consumed budget, so it must remain visible in the record
    assert batch.executed == 1 and batch.requested == 1 == batch.executed
    assert batch.to_public_dict()["results"][0]["truncated"] is True


def test_truncation_never_splits_a_codepoint_or_counts_dropped_bytes():
    kept, size, truncated = truncate_to_bytes("é" * 10, 5)   # 2 bytes per character
    assert truncated is True
    assert size == 4 and kept == "é" * 2, "a split codepoint is corruption, not truncation"
    assert size <= 5
    whole, size, truncated = truncate_to_bytes("abc", 64)
    assert (whole, size, truncated) == ("abc", 3, False)


def test_per_probe_timeout_bound_is_passed_down_and_re_checked():
    spy = SpyRunner(text="usage\n", duration=9.0)
    batch = run_help_probes(
        synthetic_inventory(["git"]),
        policy=bounded_policy(per_probe_timeout_seconds=1.5),
        runner=spy,
    )
    assert spy.calls[0].timeout_seconds == 1.5
    assert spy.calls[0].byte_cap == 4096
    assert spy.calls[0].flag in ("--help", "-h")
    result = batch.results[0]
    assert result.over_time_bound is True and result.timed_out is True
    assert result.accepted is False, "a probe that outstayed its bound is not evidence"
    assert batch.accepted_names() == ()


def test_a_misbehaving_runner_is_refused_and_the_run_survives():
    crashed = run_help_probes(
        synthetic_inventory(["git"]), policy=bounded_policy(),
        runner=SpyRunner(raise_it=True),
    )
    assert crashed.executed == 0 and crashed.refusal_codes()["git"] == REFUSE_RUNNER_ERROR
    junky = run_help_probes(
        synthetic_inventory(["git"]), policy=bounded_policy(),
        runner=SpyRunner(junk=True),
    )
    assert junky.refusal_codes()["git"] == REFUSE_RUNNER_ERROR
    errored = run_help_probes(
        synthetic_inventory(["git"]), policy=bounded_policy(),
        runner=SpyRunner(error="exec format error"),
    )
    assert errored.refusal_codes()["git"] == REFUSE_RUNNER_ERROR
    assert crashed.executed + len(crashed.refusals) == crashed.requested


def test_every_refusal_reason_is_recorded():
    inventory = synthetic_inventory(["git", "ls", "rm"], exe_prefix="/usr/bin")
    hostile = Inventory(
        entries=(CommandEntry(name="git", exe_path="relative/git", root=".",
                              origin="path", has_manifest=False, entry_index=0),),
    )
    spy = SpyRunner()
    batch = run_help_probes(
        inventory,
        policy=bounded_policy(max_probes=4),
        runner=spy,
        names=["git", "rm", "ghost"],
        manifests={"ls": make_manifest("ls", "/usr/bin/ls")},
    )
    codes = batch.refusal_codes()
    assert codes["rm"] == REFUSE_NOT_ALLOWLISTED
    assert codes["ghost"] == REFUSE_NO_INVENTORY_ENTRY
    assert codes.get("git") is None and spy.count == 1
    no_runner = run_help_probes(
        inventory, policy=bounded_policy(), runner=None, names=["git"]
    )
    assert no_runner.refusal_codes()["git"] == REFUSE_NO_RUNNER
    unsafe = run_help_probes(hostile, policy=bounded_policy(), runner=spy, names=["git"])
    assert unsafe.refusal_codes()["git"] == REFUSE_UNSAFE_EXE_PATH
    assert is_absolute_exe_path("/usr/bin/git") is True
    assert is_absolute_exe_path("relative/git") is False
    assert is_absolute_exe_path("C:\\Windows\\git.exe") is True
    assert is_absolute_exe_path("/usr/bin/git\x00") is False


def test_an_already_manifested_command_is_not_probed():
    spy = SpyRunner()
    batch = run_help_probes(
        synthetic_inventory(["git"], manifested=["git"]),
        policy=bounded_policy(),
        runner=spy,
        manifests={"git": make_manifest("git", "/usr/bin/git")},
    )
    assert spy.count == 0
    assert batch.refusal_codes()["git"] == REFUSE_ALREADY_MANIFESTED


def test_a_successful_probe_is_recorded_as_accepted():
    spy = SpyRunner(text="git version 2.42.0\nusage: git\n", exit_code=0)
    batch = run_help_probes(synthetic_inventory(["git"]), policy=bounded_policy(),
                            runner=spy)
    assert batch.accepted_names() == ("git",)
    assert batch.results[0].accepted is True and batch.results[0].truncated is False
    assert batch.to_public_dict()["executed"] == 1


def test_probe_accounting_is_exact_and_its_defaults_are_inert():
    policy = ProbePolicy()
    assert policy.enabled is False and policy.max_probes == 0
    batch = run_help_probes(synthetic_inventory(["git"]), policy=policy, runner=SpyRunner())
    assert batch.executed == 0 and batch.requested == 1 and len(batch.refusals) == 1
    with pytest.raises(ProbePolicyError):
        ProbeRefusal(name="git", code="BECAUSE_I_SAID_SO", detail="x")
    with pytest.raises(ProbePolicyError):
        ProbeRequest(name="git", exe_path="/usr/bin/git", flag="--version",
                     timeout_seconds=1.0, byte_cap=100)
    with pytest.raises(ProbePolicyError):
        ProbeRequest(name="git", exe_path="git", flag="-h",
                     timeout_seconds=1.0, byte_cap=100)


def test_probe_result_cannot_admit_a_flagged_run():
    with pytest.raises(ProbePolicyError):
        ProbeResult(name="git", exe_path="/usr/bin/git", flag="--help", exit_code=0,
                    text="usage", reported_bytes=999, byte_size=5, truncated=True,
                    timed_out=False, over_time_bound=False, accepted=True)
    with pytest.raises(ProbePolicyError):
        ProbeResult(name="git", exe_path="/usr/bin/git", flag="--help", exit_code=1,
                    text="usage", reported_bytes=5, byte_size=5, truncated=False,
                    timed_out=False, over_time_bound=False, accepted=True)
    with pytest.raises(ProbePolicyError):
        ProbeResult(name="git", exe_path="/usr/bin/git", flag="--help", exit_code=0,
                    text="usage", reported_bytes=5, byte_size=6, truncated=False,
                    timed_out=False, over_time_bound=False, accepted=False)


# ------------------------------------------------------------------------ 5. surface


def test_path_presence_alone_never_marks_a_command_supported():
    inventory = synthetic_inventory(["git", "ls"])
    report = classify_surface(inventory, {})
    for name in ("git", "ls"):
        decision = report.decision_for(name)
        assert decision.classification == SURFACE_NEEDS_MANIFEST
        assert decision.state is AvailabilityState.NOT_CHECKED
        assert decision.command_text is None
        assert decision.allowed is False
    assert report.exact_commands() == ()
    assert report.summary() == {SURFACE_EXACT: 0, SURFACE_NEEDS_MANIFEST: 2,
                                SURFACE_UNSUPPORTED: 0}
    # negative control: the inventory's own has_manifest flag is not the authority
    claimed = synthetic_inventory(["git"], manifested=["git"])
    assert classify_surface(claimed, {}).decision_for("git").classification == (
        SURFACE_NEEDS_MANIFEST
    )


def test_a_verified_manifest_is_the_only_route_to_an_exact_decision():
    inventory = synthetic_inventory(["git"])
    manifests = {"git": make_manifest("git", "/usr/bin/git")}
    decision = classify_command("git", inventory=inventory, manifests=manifests)
    assert decision.classification == SURFACE_EXACT
    assert decision.command_text == "git"
    assert decision.exe_path == "/usr/bin/git"
    assert decision.manifest_digest == manifests["git"].digest
    assert decision.allowed is True and decision.fault() is None
    assert "exact" in decision.render()


def test_absent_manifest_is_not_checked_and_cannot_be_rendered_as_success():
    decision = classify_command("git", inventory=synthetic_inventory(["git"]), manifests={})
    assert decision.state is AvailabilityState.NOT_CHECKED
    assert decision.state.value in NON_SUCCESS_STATES
    line = decision.render()
    assert "NOT_CHECKED" in line
    for token in ("supported", "ready", "available", "works", "can run"):
        assert token not in line.lower()
    assert decision.to_public_dict()["allowed"] is False
    assert decision.to_public_dict()["command_text"] is None
    fault = decision.fault()
    assert fault is not None and fault.allowed is False and fault.safe_to_retry is False
    with pytest.raises(SurfaceError):
        SurfaceDecision(name="git", classification=SURFACE_NEEDS_MANIFEST,
                        state=AvailabilityState.NOT_CHECKED, command_text="git",
                        code=CODE_NEEDS_MANIFEST, reason="nothing was captured")
    with pytest.raises(SurfaceError):
        SurfaceDecision(name="git", classification=SURFACE_EXACT,
                        state=AvailabilityState.NOT_CHECKED, command_text="git")
    with pytest.raises(SurfaceError):
        SurfaceDecision(name="git", classification=SURFACE_NEEDS_MANIFEST,
                        state=AvailabilityState.UNAVAILABLE, code="X", reason="y")
    with pytest.raises(SurfaceError):
        assert_no_success_claim(AvailabilityState.NOT_CHECKED, "this command is supported")
    with pytest.raises(SurfaceError):
        assert_no_success_claim(AvailabilityState.UNAVAILABLE, "ready to run")
    assert assert_no_success_claim(AvailabilityState.AVAILABLE, "supported") == "supported"


def test_a_manifest_that_no_longer_matches_the_installed_command_is_unsupported():
    inventory = synthetic_inventory(["git"])
    moved = make_manifest("git", "/opt/other/git")
    decision = classify_command("git", inventory=inventory, manifests={"git": moved})
    assert decision.classification == SURFACE_UNSUPPORTED
    assert decision.code == CODE_PATH_MOVED
    assert decision.command_text is None and decision.allowed is False

    manifest = make_manifest("git", "/usr/bin/git")
    stale = classify_command(
        "git", inventory=inventory, manifests={"git": manifest},
        expected_digest="sha256:" + "1" * 64,
    )
    assert stale.classification == SURFACE_UNSUPPORTED and stale.code == CODE_STALE_DIGEST
    rendered = stale.render()
    assert "unsupported" in rendered and "UNAVAILABLE" in rendered
    assert "git" in rendered and "/usr/bin/git" not in rendered

    ghostly = classify_command(
        "ghost", inventory=inventory, manifests={"ghost": make_manifest("ghost", "/usr/bin/ghost")}
    )
    assert ghostly.classification == SURFACE_UNSUPPORTED and ghostly.code == CODE_NOT_INSTALLED

    missing = classify_command("ghost", inventory=inventory, manifests={})
    assert missing.classification == SURFACE_UNSUPPORTED
    assert missing.code == CODE_NOT_INSTALLED


def test_probe_output_never_promotes_a_command_out_of_needs_manifest():
    inventory = synthetic_inventory(["git"])
    manifests: dict[str, CommandManifest] = {}
    spy = SpyRunner(text="git version 2.42.0\nusage: git\n")
    batch = run_help_probes(inventory, policy=bounded_policy(), runner=spy)
    assert batch.accepted_names() == ("git",)
    report = classify_surface(inventory, manifests, probe_batch=batch)
    decision = report.decision_for("git")
    assert decision.classification == SURFACE_NEEDS_MANIFEST
    assert decision.state is AvailabilityState.NOT_CHECKED
    assert report.exact_commands() == ()
    advisories = probe_advisories(batch)
    assert [a.name for a in advisories] == ["git"]
    assert advisories[0].code == CODE_PROBE_NOT_MANIFEST
    assert advisories[0].command_text is None
    assert all(decision.state.value in NON_SUCCESS_STATES for decision in advisories)


def test_surface_report_carries_counts_and_the_partial_notice():
    inventory = synthetic_inventory(["git", "ls", "grep"])
    manifests = {"git": make_manifest("git", "/usr/bin/git")}
    rebuilt = build_inventory_from(inventory, manifests)
    report = classify_surface(rebuilt, manifests)
    assert report.notice == COVERAGE_NOTICE
    assert report.coverage_total == 3 and report.coverage_manifested == 1
    assert report.summary()[SURFACE_EXACT] == 1
    payload = report.to_public_dict()
    assert payload["coverage"] == {"total": 3, "manifested": 1, "needs_manifest": 2,
                                   "unsupported": 0}
    # negative control: more exact rows than manifests is arithmetically impossible here
    with pytest.raises(SurfaceError):
        SurfaceReport(decisions=report.decisions, coverage_total=3,
                      coverage_manifested=0, notice=COVERAGE_NOTICE)
    with pytest.raises(SurfaceError):
        SurfaceReport(decisions=report.decisions, coverage_total=3,
                      coverage_manifested=1, notice="")


def build_inventory_from(inventory: Inventory, manifests) -> Inventory:
    """Re-mark the same entries with manifest presence (inventory is a value object)."""
    return Inventory(
        entries=tuple(
            dataclasses.replace(entry, has_manifest=entry.name in manifests)
            for entry in inventory.entries
        ),
        path_dirs=inventory.path_dirs,
    )


def test_surface_classification_table_is_closed():
    from li.cmdrag.surface import SURFACE_CLASSIFICATIONS, SURFACE_STATE_TABLE

    assert set(SURFACE_CLASSIFICATIONS) == {
        SURFACE_EXACT, SURFACE_NEEDS_MANIFEST, SURFACE_UNSUPPORTED
    }
    assert SURFACE_STATE_TABLE[SURFACE_NEEDS_MANIFEST] is AvailabilityState.NOT_CHECKED
    assert SURFACE_STATE_TABLE[SURFACE_UNSUPPORTED] is AvailabilityState.UNAVAILABLE
    # a garbage expected digest must demote, never promote
    demoted = classify_command(
        "git", inventory=synthetic_inventory(["git"]),
        manifests={"git": make_manifest("git", "/usr/bin/git")},
        expected_digest=123,  # type: ignore[arg-type]
    )
    assert demoted.classification == SURFACE_UNSUPPORTED
    with pytest.raises(SurfaceError):
        classify_command("", inventory=synthetic_inventory(["git"]), manifests={})
    with pytest.raises(SurfaceError):
        classify_surface("not an inventory", {})  # type: ignore[arg-type]


# ---------------------------------------------------------------- 6. lane invariants


def test_package_reuses_the_hz_lane_vocabulary_and_exports_its_engine():
    assert cmdrag.AvailabilityState is AvailabilityState
    for name in ("build_manifest", "build_inventory", "complete", "run_help_probes",
                 "classify_surface"):
        assert callable(getattr(cmdrag, name))
    assert "NOT_CHECKED" in cmdrag.NON_SUCCESS_STATES


def test_qrag_endpoint_client_is_still_the_client_and_stays_untouched():
    client = __import__("li.qrag_client", fromlist=["discover"])
    assert callable(client.discover) and callable(client.status)
    # cmdrag must not have been wired into the client (no fork, no back-import)
    source = Path(client.__file__).read_text(encoding="utf-8")
    assert "cmdrag" not in source


def test_nothing_outside_tmp_path_is_written(bin_dir, tmp_path):
    """The engine is read-only: no file appears, and no package source changes."""
    watched = Path(cmdrag.__file__).resolve().parent
    files_before = sorted(p.name for p in tmp_path.rglob("*") if p.is_file())
    sources_before = {
        path: (path.stat().st_mtime_ns, path.stat().st_size) for path in watched.glob("*.py")
    }
    inventory = build_inventory(
        path_dirs=[str(bin_dir["first"])], extra_roots=[str(bin_dir["extra"])],
        manifests={"git": make_manifest("git", str(bin_dir["first"] / "git"))},
        is_executable=all_files,
    )
    complete(inventory, "gi")
    run_help_probes(inventory, policy=ProbePolicy(), runner=SpyRunner())
    classify_surface(inventory, {"git": make_manifest("git", str(bin_dir["first"] / "git"))})
    assert sorted(p.name for p in tmp_path.rglob("*") if p.is_file()) == files_before
    sources_after = {
        path: (path.stat().st_mtime_ns, path.stat().st_size) for path in watched.glob("*.py")
    }
    assert sources_before == sources_after
