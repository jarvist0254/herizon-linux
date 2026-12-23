#!/usr/bin/env python3
"""Herizon developer CLI: current evidence, typed plans, and observed receipts."""
import argparse
import json
import os
import shlex
import sys
import base64
from pathlib import Path

source_root = Path(__file__).resolve().parent.parent
if (source_root / "li").is_dir():
    sys.path.insert(0, str(source_root))
elif Path("/opt/herizon/li").is_dir():
    sys.path.insert(0, "/opt/herizon")

from li.os_runtime import OfflineRuntime, VERSION, selftest


def render(result, as_json):
    if as_json:
        print(json.dumps(result, sort_keys=True, ensure_ascii=False))
        return
    print(f"Herizon {VERSION}: {result.get('state', result.get('release_track', 'beta'))}")
    if "citations" in result:
        print(result["message"])
        if result.get('answer'):
            print('Answer candidate:', result['answer'])
        elif result.get('answer_state') == 'ABSTAINED':
            print('Answer model abstained. Current source excerpts follow.')
        if result.get('model_state') == 'DEGRADED':
            print('Trained assistance unavailable; deterministic evidence remains usable.')
        for citation in result["citations"]:
            print(f"\n[{citation['path']}:{citation['start']}-{citation['end']}] sha256={citation['sha256']}")
            print(citation["text"])
    elif "execution" in result:
        for receipt in result["execution"]["receipts"]:
            print(f"{receipt['capability']} -> {receipt['target_ref']}: {receipt['verification']} / {receipt['effect_state']}")
        print(result["observed_text"])
        print("Receipt:", result["receipt_path"])
    elif "plan" in result:
        print(result["reason"])
        advice=result.get('head_advice',{})
        if advice.get('state')=='DEGRADED':
            print('Trained advice unavailable; deterministic intent controls remain active.')
        elif advice.get('predictions'):
            values=', '.join(name+'='+value['label']+' ('+value.get('decision','ADVISORY').lower()+')' for name,value in advice['predictions'].items())
            print('Trained advice, uncalibrated and advisory:',values)
        if result["plan"]:
            for step in result["plan"]["steps"]:
                print(f"{step['capability']} -> {step['target']}")
            print("To execute this inspection, add --execute to the intent command.")
        if result["fault"]:
            print(json.dumps(result["fault"]))
    else:
        print(json.dumps(result, indent=2, ensure_ascii=False))


def main(argv=None, _runtime=None):
    parser = argparse.ArgumentParser(description="Herizon Linux local assistant workflow")
    parser.add_argument("--json", action="store_true", help="Machine-readable output")
    parser.add_argument("--root", action="append", default=[], help="Explicit local document collection; repeatable")
    parser.add_argument("--state", default=os.environ.get("HERIZON_STATE", str(Path.home() / ".local/state/herizon")))
    parser.add_argument('--model-registry', default=os.environ.get('HERIZON_MODELS', '/opt/herizon/models/registry.json'))
    commands = parser.add_subparsers(dest="command")
    from li.work_cli import add_parser as add_work_parser
    add_work_parser(commands)
    commands.add_parser("status", help="Measured status and model availability")
    intent = commands.add_parser("intent", help="Preview a bounded read, optionally execute it")
    intent.add_argument("--execute", action="store_true")
    intent.add_argument("query", nargs="+")
    for name in ("rag", "ask"):
        query = commands.add_parser(name, help="Retrieve current local evidence with citations")
        query.add_argument("query", nargs="+")
    error = commands.add_parser("error", help="Explain a registered error code")
    error.add_argument("code")
    heads = commands.add_parser("heads", help="Inspect an explicitly selected trained advisory head")
    heads.add_argument("--models", help='Optional legacy training bundle; defaults to installed registry')
    heads.add_argument("--head", required=True)
    heads.add_argument("--context", default="")
    heads.add_argument("query", nargs="+")
    fill = commands.add_parser("autofill", help="Preview sourced local field suggestions")
    fill.add_argument("--models", help='Optional legacy training bundle; defaults to installed registry')
    fill.add_argument("--field", action="append", required=True)
    fill.add_argument("--qrag", action="store_true")
    fill.add_argument("query", nargs="+")
    for name, selected in [('analyze', None), ('diagnose', ['error', 'recovery']), ('compatibility', ['compatibility'])]:
        command = commands.add_parser(name, help='Advisory trained analysis; no authority or route admission')
        command.add_argument('--context', default='')
        command.add_argument('query', nargs='+')
        command.set_defaults(analysis_heads=selected)
    commands.add_parser("test", help="Behavioral offline self-tests")
    commands.add_parser("shell", help="Interactive offline command interface")
    assist = commands.add_parser("assist", help="Insertion-only local terminal assistance")
    assist_actions = assist.add_subparsers(dest="assist_action")
    assist_actions.add_parser("recover", help="Recover assistance in this active graphical login")
    assist_actions.add_parser("suggest", help="Read one command line from stdin and open the local chooser")
    readline = assist_actions.add_parser("readline", help=argparse.SUPPRESS)
    readline.add_argument("--cursor-bytes", type=int, required=True, help=argparse.SUPPRESS)
    search = commands.add_parser("search", help="Search the native core under the current owner scope")
    search.add_argument("--root-id", action="append", default=[],
                        help="Compatibility hint only: the native core answers from the owner's current scope; "
                             "a saved folder never selects an index")
    search.add_argument("--root-uri",
                        help="Narrow the native core search to this folder URI (same route as --folder); "
                             "it never registers or reads a selected-folder index")
    search.add_argument("--folder", help="Narrow the native core search to this folder URI or path")
    search.add_argument("--limit", type=int, default=50, help="Native core results to show")
    search.add_argument("query", nargs="*")
    scope = commands.add_parser("scope", help="Show the current native search owner scope and core state")
    scope.add_argument("--socket", default=None, help="Private core socket (default: the canonical path)")
    args = parser.parse_args(argv)
    try:
        if args.command == "work":
            from li.work_cli import run as run_work
            result, code = run_work(args, state=args.state)
            render(result, args.json)
            return code
        if args.command == "assist":
            return _run_assist(args)
        if args.command == "search":
            return _run_search(args, as_json=args.json)
        if args.command == "scope":
            return _run_scope(args, as_json=args.json)
        if args.command == "test":
            result = selftest(Path(args.state).expanduser())
            render(result, args.json)
            return 0 if result["state"] == "PASS" else 1
        # A default OS request must use the current native owner scope. The
        # selected-root runtime is an explicit compatibility/developer surface.
        if args.command in {"rag", "ask"} and not args.root and _runtime is None:
            if args.command == "rag":
                args.limit = 8
                return _run_core_search(args, as_json=args.json)
            from li.os_controller import CommandCenter
            client = CommandCenter(state_dir=Path(args.state).expanduser())
            try:
                result = client.request(" ".join(args.query))
            finally:
                client.close()
            result = {**result, "source": "native-assistance", "retrieval_scope": "current-owner-policy"}
            if args.json:
                _emit(result, True)
            else:
                print(result.get("answer") or result.get("message") or result.get("state", "unavailable"))
            return 0 if result.get("request_state") == "complete" and result.get("state") not in {
                "unavailable", "error", "refused", "cancelled", "busy"} else 2
        roots = [Path(p) for p in args.root]
        if not roots:
            shipped = Path("/opt/herizon/knowledge")
            roots = [shipped] if shipped.is_dir() else [source_root / "docs" / "offline"]
        if (_runtime is not None and _runtime.roots == tuple(dict.fromkeys(p.resolve() for p in roots))
                and _runtime.state == Path(args.state).expanduser().resolve()):
            runtime = _runtime
        else:
            runtime = OfflineRuntime(roots, Path(args.state))
        from li.os_assistant import OSAssistant
        assistant = getattr(runtime, 'assistant', None)
        if assistant is None or assistant.registry != Path(args.model_registry):
            assistant = runtime.assistant = OSAssistant(runtime, args.model_registry)
        if args.command in ("rag", "ask"):
            result = assistant.retrieve(" ".join(args.query), answer=args.command == 'ask')
            if args.command == "ask" and result["citations"]:
                result["suggested_inspection"] = runtime.prepare("read " + result["citations"][0]["path"]).public()
            code = 0 if result["citations"] else 2
        elif args.command == "intent":
            prepared, advice = assistant.intent(" ".join(args.query))
            result = runtime.execute(prepared) if args.execute else prepared.public()
            if not args.execute:
                result['head_advice'] = advice
            code = 0 if result["state"] in {"PREPARED", "VERIFIED"} else 2
        elif args.command == "error":
            from li.errors.codes import ERROR_CODES
            entry = ERROR_CODES.get(args.code)
            result = {"state": "AVAILABLE" if entry else "UNKNOWN", "code": args.code,
                      "explanation": str(entry) if entry else "No registered explanation for this code."}
            code = 0 if entry else 2
        elif args.command in {"heads", "autofill"}:
            if args.models:
                from head_training.semantic import Predictor
                predictor = Predictor(Path(args.models))
            else:
                predictor = None
            if args.command == "heads" and predictor:
                result = dict(state="ADVISORY", head=args.head,
                              prediction=predictor(args.head," ".join(args.query),args.context))
            elif args.command == 'heads':
                result = assistant.analyze(' '.join(args.query), args.context, [args.head])
            elif predictor:
                from li.assisted_heads import preview
                result = preview(runtime," ".join(args.query),args.field,predictor,args.qrag)
            else:
                result = assistant.autofill(' '.join(args.query), args.field, args.qrag)
            code = 2 if result.get('model_state', result['state']) == 'DEGRADED' else 0
        elif args.command in {'analyze', 'diagnose', 'compatibility'}:
            result = assistant.analyze(' '.join(args.query), args.context, args.analysis_heads)
            code = 0 if result['state'] == 'ADVISORY' else 2
        elif args.command == "shell":
            print("Herizon offline shell. Commands: status, ask, rag, intent, autofill --field <label>, diagnose, compatibility, analyze, test, exit.")
            while True:
                try:
                    line = input("herizon> ").strip()
                except (EOFError, KeyboardInterrupt):
                    break
                if line in {"exit", "quit"}:
                    break
                if line:
                    base = ["--state", args.state, '--model-registry', args.model_registry]
                    for root in args.root:
                        base.extend(["--root", str(root)])
                    try:
                        main(base + shlex.split(line), _runtime=runtime if args.root else None)
                    except (SystemExit, ValueError) as exc:
                        print("Command refused:", exc)
            return 0
        else:
            result, code = runtime.status(), 0
            result['heads']['models'] = assistant.status()
            result['heads']['trained_models_loaded'] = assistant.status()['trained_models_loaded']
            if assistant.status()['state'] == 'AVAILABLE':
                result['heads']['mode'] = 'trained_advisory_with_deterministic_controls'
            elif assistant.assets:
                result['heads']['mode'] = 'degraded_models_with_deterministic_controls'
        render(result, args.json)
        return code
    except Exception as exc:
        render({"state": "FAIL", "reason": str(exc), "operation": args.command or "status"}, args.json)
        return 1


def _runtime_dir() -> Path:
    value = os.environ.get("XDG_RUNTIME_DIR")
    if not value:
        raise OSError("A signed-in user runtime is required")
    return Path(value) / "herizon"


def _terminal_assistance():
    from li.os_assistance_client import AssistanceClient
    from li.terminal_assistance import TerminalAssistance

    from li.assistance_session import expected_session_token_from_env
    return TerminalAssistance(AssistanceClient(
        _runtime_dir(), expected_session_token=expected_session_token_from_env(os.environ)))


def _choose_current_suggestion(adapter):
    """Keep Qt alive while the confirmation-only chooser is open."""
    from li.terminal_assistance import chooser_display_available

    if not chooser_display_available():
        return None
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return adapter.choose_from_current()


def _run_assist(args):
    if args.assist_action == "recover":
        import subprocess
        from li.assistance_session import recover_graphical_session
        try:
            recover_graphical_session()
        except (OSError, ValueError, subprocess.SubprocessError):
            print("Assistance recovery could not be requested for this graphical login.")
            return 1
        print("Assistance recovery requested; check Chat or terminal assistance for readiness.")
        return 0
    from li.terminal_assistance import apply_selection, byte_cursor_to_character, character_cursor_to_byte

    adapter = _terminal_assistance()
    if args.assist_action == "readline":
        raw = sys.stdin.buffer.read(16_385)
        if len(raw) > 16_384 or any(byte < 32 or byte == 127 for byte in raw):
            print("cancelled")
            return 2
        try:
            line = raw.decode("utf-8", errors="strict")
            cursor = byte_cursor_to_character(raw, args.cursor_bytes)
        except (UnicodeDecodeError, ValueError):
            print("cancelled")
            return 2
        if len(line) > 4096 or any(127 <= ord(char) <= 159 for char in line):
            print("cancelled")
            return 2
        from li.terminal_assistance import local_readline_suggestions
        suggestion_set = local_readline_suggestions(line)
        if not suggestion_set.suggestions:
            suggestion_set = getattr(adapter, "suggest_readline", adapter.suggest)(line, cursor)
        if suggestion_set.state != "available" or not suggestion_set.suggestions:
            print("cancelled")
            return 2
        # Readline owns preview/cycling, so this path never imports a GUI.
        rows = []
        for item in suggestion_set.suggestions[:8]:
            text = item.text
            explanation = "; ".join(item.effects) or "Command suggestion"
            details = f"{explanation}; risk: {item.risk}; " + (
                "local fallback" if item.suggestion_id.startswith("local:") else
                "service suggestion" + ("; " + "; ".join(item.uncertainty) if item.uncertainty else ""))
            if len(text) > 4096 or len(details) > 4096 or any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in text + details):
                print("cancelled")
                return 2
            encoded = base64.b64encode(text.encode("utf-8")).decode("ascii")
            description = base64.b64encode(details.encode("utf-8")).decode("ascii")
            rows.append(f"candidate\t{encoded}\t{len(text)}\t{len(text.encode('utf-8'))}\t{description}")
        origin = base64.b64encode(raw).decode("ascii")
        print(f"candidates\t{origin}\t{args.cursor_bytes}\t{len(rows)}")
        print("\n".join(rows))
        return 0
    if args.assist_action != "suggest":
        print("Use `herizon assist suggest` or `herizon assist readline`.")
        return 2
    raw_line = sys.stdin.readline(4098)
    if len(raw_line) > 4097:
        print("Command line exceeds the local assistance limit.")
        return 2
    if raw_line.endswith("\n"):
        raw_line = raw_line[:-1]
        if raw_line.endswith("\r"):
            raw_line = raw_line[:-1]
    if "\n" in raw_line or "\r" in raw_line or "\0" in raw_line:
        print("Enter one command line at a time.")
        return 2
    suggestion_set = adapter.suggest(raw_line, len(raw_line))
    if suggestion_set.state != "available" or not suggestion_set.suggestions:
        print("No verified local suggestions are available.")
        return 2
    selection = _choose_current_suggestion(adapter)
    if selection is None:
        print("Suggestion cancelled; no command was inserted.")
        return 2
    print(apply_selection(raw_line, len(raw_line), selection).text)
    return 0


def _run_search(args, *, as_json=False):
    """Every search goes through the shared native core.

    A plain `herizon search <query>`, the desktop/file-manager launcher and the
    `--folder`/`--root-uri` narrowings are one surface: the owner's current scope,
    current file identities and an honest outage state. A folder choice narrows the
    core inside the owner's authority; it never selects or writes a second index.
    The older `--root-id` values travel to the core as non-authoritative hints only.
    Nothing here reads or writes the legacy per-user selected-folder manifest, so no
    normal caller or model-supplied argument can bypass owner roots, exclusions, the
    indexing pause or an outage.
    """
    folder = None
    if getattr(args, "folder", None):
        folder = _core_folder(args.folder)
    elif getattr(args, "root_uri", None) is not None:
        folder = _core_folder(args.root_uri)
    return _run_core_search(args, as_json=as_json, folder=folder,
                            root_ids=tuple(args.root_id or ()))


def _core_folder(value):
    from li.assistance_search import selected_uri_path
    # selected_uri_path is a pure canonical parser (no root lookup or grant); the
    # core's _requested_roots only honours plain str paths, so normalise to str.
    path = selected_uri_path(value) if "://" in value else value
    return str(path)


def _run_core_search(args, *, as_json=False, folder=None, root_ids=()):
    from li import os_core_settings as core_settings

    if not args.query:
        raise ValueError("Search needs a query")
    provider = core_settings.default_provider(getattr(args, "socket", None),
                                              page_limit=max(1, min(int(args.limit), 1000)))
    outage = None
    outcome = None
    try:
        outcome = provider.search(" ".join(args.query), root_paths=[folder] if folder else [],
                                  root_ids=root_ids, limit=args.limit)
    except core_settings.CoreUnavailable as unavailable:
        outage = unavailable
    except core_settings.SettingsError as refusal:
        result = {"state": "REFUSED", "code": refusal.code, "message": refusal.message,
                  "context": refusal.context, "results": []}
        _emit(result, as_json)
        return 3
    if outage is not None:
        # No fallback to an older index or a chat answer: the state says so.
        result = {"state": "UNAVAILABLE", "code": outage.code, "message": outage.message,
                  "cause": outage.cause_detail, "results": [], "scope": None}
        _emit(result, as_json)
        return 3
    scope = outcome.scope
    result = {
        "state": outcome.state.upper(),
        "query": outcome.query,
        "scope_mode": scope.mode,
        "policy_generation": scope.generation,
        "restricted_roots": list(scope.roots),
        "exclusions": list(scope.exclusions),
        "indexing_paused": scope.indexing_paused,
        "notices": list(outcome.notices),
        "coverage": outcome.coverage,
        "results": [dict(identity, summary=core_identity_summary(identity)) for identity in outcome.hits],
    }
    _emit(result, as_json)
    if not as_json:
        print(f"Scope: {'owner-restricted roots' if scope.restricted else 'full local namespace'} "
              f"(policy generation {scope.generation})"
              + (" · indexing paused" if scope.indexing_paused else ""))
        for note in outcome.notices:
            print("Note:", note)
        for identity in result["results"]:
            print(f"\n{identity['path']}\n  {identity['summary']}")
    return 0 if result["results"] else 2


def core_identity_summary(identity) -> str:
    from li import os_core_settings as core_settings
    return core_settings.identity_summary(identity)


def _run_scope(args, *, as_json=False):
    """The owner scope and core state, exactly as the service reports them."""
    from li import os_core_settings as core_settings

    provider = core_settings.default_provider(args.socket)
    availability = provider.availability()
    scope = availability.get("scope") or {}
    result = {
        "state": availability["state"].upper(),
        "detail": availability.get("detail"),
        "socket": provider.client.socket_path,
        "desktop_entry": core_settings.SEARCH_DESKTOP_ENTRY,
        "launcher": core_settings.SEARCH_LAUNCHER_PATH,
        "owner_policy": {
            "mode": scope.get("mode"),
            "restricted_roots": scope.get("roots", []),
            "exclusions": scope.get("exclusions", []),
            "indexing_paused": scope.get("indexing_paused"),
            "generation": scope.get("generation"),
            "scope_root_count": scope.get("scope_root_count"),
            "admin_groups": scope.get("admin_groups", []),
        } if scope else None,
        "owner_changes_via": {
            "polkit_action": core_settings.POLKIT_SETTINGS_ACTION,
            "helper": core_settings.SETTINGS_HELPER_PATH,
            "boundary": "an authorized owner change, never an ordinary client call",
        },
    }
    _emit(result, as_json)
    if not as_json:
        print(f"Native search core: {result['state']} — {availability.get('detail')}")
        if scope:
            print(f"Owner scope: {scope.get('mode')} (generation {scope.get('generation')})")
            for root in scope.get("roots", []):
                print(f"  root {root}")
            for excluded in scope.get("exclusions", []):
                print(f"  excluded {excluded}")
            print(f"  indexing paused: {bool(scope.get('indexing_paused'))}, "
                  f"locally mounted roots in scope: {scope.get('scope_root_count')}")
        else:
            print("Owner scope: unknown — the core did not answer, and nothing is being inferred locally.")
        print("Owner changes are confirmed through the system policy agent, not from this CLI.")
    return 0 if result["state"] != "UNAVAILABLE" else 3


def _emit(result, as_json):
    if as_json:
        print(json.dumps(result, ensure_ascii=False, sort_keys=True, default=str))
    else:
        print(result.get("message") or result.get("detail") or result["state"])


if __name__ == "__main__":
    sys.exit(main())
