#!/usr/bin/env python3
"""Herizon developer CLI: current evidence, typed plans, and observed receipts."""
import argparse
import json
import os
import shlex
import sys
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
    print(f"Herizon {VERSION}: {result.get('state', result.get('release_track', 'developer'))}")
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
    parser = argparse.ArgumentParser(description="Herizon offline developer workflow")
    parser.add_argument("--json", action="store_true", help="Machine-readable output")
    parser.add_argument("--root", action="append", default=[], help="Explicit local document collection; repeatable")
    parser.add_argument("--state", default=os.environ.get("HERIZON_STATE", str(Path.home() / ".local/state/herizon")))
    parser.add_argument('--model-registry', default=os.environ.get('HERIZON_MODELS', '/opt/herizon/models/registry.json'))
    commands = parser.add_subparsers(dest="command")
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
    args = parser.parse_args(argv)
    try:
        if args.command == "test":
            result = selftest(Path(args.state).expanduser())
            render(result, args.json)
            return 0 if result["state"] == "PASS" else 1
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
                    for root in roots:
                        base.extend(["--root", str(root)])
                    try:
                        main(base + shlex.split(line), _runtime=runtime)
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


if __name__ == "__main__":
    sys.exit(main())
