#!/usr/bin/env python3

"""Focused controls for the copied current-input PRECHECK contract."""

import importlib.util

import json

import ast

import hashlib

from pathlib import Path, PurePosixPath, PureWindowsPath

from types import SimpleNamespace



HERE = Path(__file__).resolve().parent

spec = importlib.util.spec_from_file_location("current_precheck_protocol_controls", HERE / "protocol.py")

protocol = importlib.util.module_from_spec(spec)

spec.loader.exec_module(protocol)





def must_refuse(fn, *args, **kwargs):

    try:

        fn(*args, **kwargs)

    except (protocol.Refusal, ValueError, TypeError):

        return

    raise AssertionError("invalid current-input contract was accepted")


def must_refuse_exact(fn, refusal_type, *args, **kwargs):

    if not isinstance(refusal_type, type) or not issubclass(refusal_type, BaseException):

        raise TypeError("exact refusal class must be an exception type")

    try:

        fn(*args, **kwargs)

    except refusal_type:

        return

    raise AssertionError("operation did not raise its exact refusal class")





def runtime_file(posix_path):

    path = PurePosixPath(posix_path)

    if path.parts[1] not in ("mnt",) or len(path.parts) < 3:

        raise AssertionError("unexpected fixed manifest path")

    drive = path.parts[2].upper()

    if drive not in ("D", "E"):

        raise AssertionError("unexpected fixed manifest drive")

    return Path(str(PureWindowsPath(drive + ":\\", *path.parts[3:])))





def source_posix(value):

    return str(value).replace("\\", "/")





def read_fixed_windows_file(path, expected_sha256, expected_bytes):

    path = Path(path)

    before = path.lstat()

    if not path.is_file() or path.is_symlink() or before.st_nlink != 1 or before.st_size != expected_bytes:

        raise AssertionError("fixed native-input control file type/size/link mismatch")

    data = path.read_bytes()

    after = path.lstat()

    stamp = lambda st: (st.st_dev, st.st_ino, st.st_size, st.st_nlink, st.st_mtime_ns, st.st_ctime_ns)

    if stamp(before) != stamp(after) or len(data) != expected_bytes or hashlib.sha256(data).hexdigest() != expected_sha256:

        raise AssertionError("fixed native-input control bytes changed or differ from pin")

    return data





def run():

    cli_source = (HERE / "guarded_apply.py").read_text(encoding="utf-8")

    cli_tree = ast.parse(cli_source)

    main_node = next(node for node in cli_tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "main")

    production_branch = next((node for node in ast.walk(main_node) if isinstance(node, ast.If) and isinstance(node.test, ast.UnaryOp)

        and isinstance(node.test.op, ast.Not) and isinstance(node.test.operand, ast.Name) and node.test.operand.id == "fixture"), None)

    if production_branch is None:

        raise AssertionError("copied CLI production PRECHECK branch is missing")

    branch_text = ast.get_source_segment(cli_source, production_branch) or ""

    if "args.mode!='PRECHECK_ONLY'" not in branch_text or "p.context(False,collect=False)" not in branch_text or "p.verify_current(ctx,held)" not in branch_text:

        raise AssertionError("copied CLI does not bind PRECHECK to current guarded context and verification")

    if any(token in branch_text for token in ("bootstrap_scratch", "Reservation(", "run_effect(", "res.write(")):

        raise AssertionError("copied CLI production PRECHECK branch reaches D write/effect scaffolding")

    if cli_source.index("if not fixture:") > cli_source.index("p.bootstrap_scratch()"):

        raise AssertionError("copied CLI performs D bootstrap before production PRECHECK dispatch")



    manifest_raw = protocol.stable_input_bytes(protocol.CURRENT_INPUT_MANIFEST,

        protocol.CURRENT_INPUT_MANIFEST_SHA256, protocol.CURRENT_INPUT_MANIFEST_BYTES, 2 * 1024 * 1024)

    manifest = protocol._json_no_duplicates(manifest_raw, "current signed189 manifest control")

    expected_paths = {k: source_posix(v) for k, v in protocol.current_input_paths().items()}

    input_bytes = {}

    for name, row in manifest["inputs"].items():

        if row["path"] != expected_paths[name]:

            raise AssertionError("actual manifest no longer matches fixed copied-protocol path: " + name)

        physical = runtime_file(row["path"])

        input_bytes[name] = protocol.stable_input_bytes(physical, row["sha256"], row["bytes"],

            64 * 1024 * 1024 if name == "payload_report" else 16 * 1024 * 1024)

    accepted = protocol.validate_current_input_manifest(manifest_raw,

        protocol.CURRENT_INPUT_MANIFEST_SHA256, expected_paths, input_bytes,

        expected_source_sha256=protocol.CURRENT_RECORD_SOURCE_SHA256,

        expected_root=protocol.CURRENT_EXPECTED_ROOT_PATH)

    if accepted != manifest:

        raise AssertionError("actual current-input manifest round trip changed")

    docs = {name: protocol._json_no_duplicates(data, name) for name, data in input_bytes.items()}

    binding = docs["root_binding"]

    frozen_helper = protocol.helper()

    helper_args = SimpleNamespace(expected_root_uuid=frozen_helper.EXPECTED_ROOT_UUID,

        expected_backing_image_path=frozen_helper.EXPECTED_IMAGE_PATH,

        expected_backing_image_bytes=frozen_helper.EXPECTED_IMAGE_BYTES)

    frozen_helper._validate_root_binding(binding, helper_args, protocol.CURRENT_EXPECTED_ROOT_PATH)

    invalid_binding = dict(binding, mount_uuid="0" * 36)

    must_refuse_exact(frozen_helper._validate_root_binding, frozen_helper.Refusal, invalid_binding, helper_args, protocol.CURRENT_EXPECTED_ROOT_PATH)

    owner = docs["owner_audit"]

    payload = docs["payload_report"]

    if (binding.get("schema"), binding.get("status"), binding.get("acceptance"), binding.get("rootfs_modified")) != (

        "herizon.manual-current-root-binding-observation.v1", "CURRENT_EXACT_D90456_ROOT_AND_BACKING_OBSERVED", "NOT_CHECKED", False):

        raise AssertionError("actual root binding is outside the closed read-only observation contract")

    if binding.get("root_path") != protocol.CURRENT_EXPECTED_ROOT_PATH or binding.get("current_root_identity") != protocol.CURRENT_EXPECTED_ROOT_ID:

        raise AssertionError("actual current root identity/path differs from fixed contract")

    if binding.get("historical_root_binding", {}).get("status") != "UNAVAILABLE":

        raise AssertionError("historical root binding was relabelled")

    if (owner.get("schema"), owner.get("status"), owner.get("acceptance"), owner.get("package_state_modified"), owner.get("builder_root_modified"), owner.get("package_archives_downloaded")) != (

        "herizon.manual-current-owner-observation.v2", "CURRENT_ROOT_SIGNED_COHORT_OWNER_STATE_MATCH", "NOT_CHECKED", False, False, False):

        raise AssertionError("actual owner record is outside the closed read-only observation contract")

    current = owner.get("current_observation", {})

    fresh = owner.get("freshD90456", {})

    if fresh.get("root") != protocol.CURRENT_EXPECTED_ROOT_PATH or fresh.get("missing_manual_owner_packages_observed") != 189 or fresh.get("manual_file_paths_listed_observed") != 3654:

        raise AssertionError("actual owner cohort/counts differ from the measured signed cohort")

    if current.get("strict_exact_plan_paths_present") != 0 or current.get("accepted_pre_restore_normalization_count") != 4 or current.get("plan_paths_accepted_pre_restore") != 4 or current.get("plan_paths_missing_or_different") != 3057 or current.get("owner_list_manual_path_count") != 3654 or len(current.get("owner_observations", {})) != 189:

        raise AssertionError("actual owner tree/list observation differs from the accepted four-path boundary")

    if owner.get("historical_owner_audit", {}).get("status") != "UNAVAILABLE":

        raise AssertionError("historical owner audit was relabelled")

    if (payload.get("schema"), payload.get("status"), payload.get("acceptance"), payload.get("manual_payload_restored"), payload.get("package_state_modified"), payload.get("builder_root_modified")) != (

        "herizon.manual-package-payload-readback.v1", "ARCHIVE_MANUAL_PAYLOAD_MATCHES_INSTALLED_LISTS", "NOT_CHECKED", False, False, False):

        raise AssertionError("actual payload record is outside the closed read-only observation contract")

    if payload.get("owner_audit_sha256") != protocol.sha(input_bytes["owner_audit"]) or payload.get("download_receipt_sha256") != protocol.CURRENT_DOWNLOAD_SHA256 or payload.get("coverage_sha256") != protocol.CURRENT_COVERAGE_SHA256 or payload.get("manual_payload_entry_count") != 3654 or payload.get("manual_payload_paths_match_installed_dpkg_lists") is not True:

        raise AssertionError("actual payload record no longer binds measured owner and signed acquisition inputs")

    if payload.get("historical_payload_report", {}).get("status") != "UNAVAILABLE" or payload.get("historical_owner_audit_sha256") != protocol.CURRENT_OLD_OWNER_SHA:

        raise AssertionError("historical payload or owner evidence was relabelled")

    download = docs["download_receipt"]

    coverage = docs["coverage"]

    if download.get("root") != protocol.CURRENT_EXPECTED_ROOT_PATH or download.get("dpkg_status_sha256") != protocol.helper().STATUS_SHA256 or download.get("dpkg_exclusion_config_sha256") != protocol.helper().DOCKER_CONFIG_SHA256:

        raise AssertionError("actual immutable download receipt is not bound to the fixed root/state")

    if coverage.get("root") != protocol.CURRENT_EXPECTED_ROOT_PATH or coverage.get("keyring_sha256") != protocol.helper().KEYRING_TARGET_SHA256 or coverage.get("archives_downloaded") != 0 or coverage.get("package_archives_downloaded") is not False:

        raise AssertionError("actual signed coverage is not bound to the fixed root/keyring/no-download scope")

    native_raw = read_fixed_windows_file(protocol.CURRENT_NATIVE_METADATA, protocol.CURRENT_NATIVE_METADATA_SHA256, protocol.CURRENT_NATIVE_METADATA_BYTES)

    availability_raw = read_fixed_windows_file(protocol.CURRENT_AVAILABILITY, protocol.CURRENT_AVAILABILITY_SHA256, protocol.CURRENT_AVAILABILITY_BYTES)

    native = protocol._json_no_duplicates(native_raw, "native signed metadata contract control")

    availability = protocol._json_no_duplicates(availability_raw, "native archive availability contract control")

    gen = protocol.current_collector()

    native_rows = {row["owner_key"]: row for row in availability["archives"]}

    if len(native_rows) != protocol.CURRENT_ARCHIVE_COUNT or len(download.get("archives", {})) != protocol.CURRENT_ARCHIVE_COUNT:

        raise AssertionError("actual signed/native archive evidence is not an exact 189-row map")

    for key, receipt_row in download["archives"].items():

        gen.validate_native_archive_row(native_rows[key], receipt_row["archive"], key)

    if len(native.get("rows", [])) != 6 or len(coverage.get("fresh_metadata", [])) != 3:

        raise AssertionError("actual signed input closure is missing one of its six exact metadata inputs")



    altered = dict(manifest)

    altered["unexpected"] = "reject"

    altered_raw = protocol.canonical(altered)

    must_refuse(protocol.validate_current_input_manifest, altered_raw, protocol.sha(altered_raw),

        expected_paths, input_bytes, protocol.CURRENT_RECORD_SOURCE_SHA256, protocol.CURRENT_EXPECTED_ROOT_PATH)

    wrong_root = dict(manifest, root_path="/wrong/root")

    wrong_root_raw = protocol.canonical(wrong_root)

    must_refuse(protocol.validate_current_input_manifest, wrong_root_raw, protocol.sha(wrong_root_raw),

        expected_paths, input_bytes, protocol.CURRENT_RECORD_SOURCE_SHA256, protocol.CURRENT_EXPECTED_ROOT_PATH)

    wrong_source = dict(manifest, record_source_sha256="0" * 64)

    wrong_source_raw = protocol.canonical(wrong_source)

    must_refuse(protocol.validate_current_input_manifest, wrong_source_raw, protocol.sha(wrong_source_raw),

        expected_paths, input_bytes, protocol.CURRENT_RECORD_SOURCE_SHA256, protocol.CURRENT_EXPECTED_ROOT_PATH)

    wrong_input = dict(input_bytes, root_binding=b"tampered")

    must_refuse(protocol.validate_current_input_manifest, manifest_raw, protocol.sha(manifest_raw),

        expected_paths, wrong_input, protocol.CURRENT_RECORD_SOURCE_SHA256, protocol.CURRENT_EXPECTED_ROOT_PATH)

    duplicate = manifest_raw.replace(b'"schema":', b'"schema":"duplicate","schema":', 1)

    must_refuse(protocol.validate_current_input_manifest, duplicate, protocol.sha(duplicate),

        expected_paths, input_bytes, protocol.CURRENT_RECORD_SOURCE_SHA256, protocol.CURRENT_EXPECTED_ROOT_PATH)



    helper = protocol.helper()

    plan = {"usr/share/man": {"type": "directory", "uid": 0, "gid": 0, "mode": 0o755, "size": 0},

            "usr/share/man/man1": {"type": "directory", "uid": 0, "gid": 0, "mode": 0o755, "size": 0}}

    baseline = {"usr/share/man": helper._expected_tree_row(plan["usr/share/man"]),

                "usr/share/man/man1": dict(helper._expected_tree_row(plan["usr/share/man/man1"]), mode=0o775),

                "usr/share/man/offplan": {"type": "directory", "uid": 0, "gid": 0, "mode": 0o755, "size": 0}}

    assert protocol.match_tree(plan, baseline, helper, allowed_baseline=baseline) == []

    changed = dict(baseline)

    changed["usr/share/man/offplan"] = dict(baseline["usr/share/man/offplan"], mode=0o700)

    must_refuse(protocol.match_tree, plan, changed, helper, allowed_baseline=baseline)

    must_refuse(protocol.match_tree, plan, baseline, helper)

    return {"status": "PASS_CURRENT_SIGNED189_INPUT_CONTRACT_CONTROLS", "actual_manifest": protocol.sha(manifest_raw),

            "actual_input_names": sorted(input_bytes), "actual_input_bytes": {k: len(v) for k, v in input_bytes.items()},

            "manifest_negative_cases": 5, "actual_record_schema_checks": 3, "actual_archive_rows_checked": protocol.CURRENT_ARCHIVE_COUNT,

            "offplan_cases": 3,

            "cli_readonly_dispatch_checks": 4, "frozen_helper_root_binding_checks": 2}





if __name__ == "__main__":

    print(json.dumps(run(), sort_keys=True, separators=(",", ":")))

