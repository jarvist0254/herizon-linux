"""Guest acceptance against the installed CLI; emits independently checkable evidence."""
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
sys.path[:0] = ['/opt/herizon', '/opt/herizon/python']
os.environ['HF_HUB_OFFLINE'] = '1'
os.environ['TRANSFORMERS_OFFLINE'] = '1'
os.environ['HF_HOME'] = str(Path.home() / '.cache/herizon-acceptance-empty')

STATE = Path("/tmp/herizon-container-acceptance" if '--container' in sys.argv
             else Path.home() / ".local/state/herizon/acceptance-component")
CONTEXT = {"client": "bubble", "root_ids": [], "shell": "none"}


def ai_accept():
    from li.os_runtime import OfflineRuntime
    from li.os_assistant import OSAssistant
    from li.assisted_heads import verify_citations
    import resource
    import torch
    began = time.monotonic()
    runtime = OfflineRuntime([Path('/opt/herizon/knowledge')], STATE/'ai')
    assistant = OSAssistant(runtime)
    predictor = assistant.semantic()
    from li.os_route_head import OSRouteHead
    route_predictor = OSRouteHead(predictor, '/opt/herizon/controller/route-head/manifest.json')
    route_prediction = route_predictor.predict('How much RAM is free?')
    if route_prediction['label'] != 'system' or route_prediction['input_truncated']:
        raise AssertionError('Installed shared-encoder route head failed representative request')
    examples = {
        'intent': ('inspect the running kernel', ''),
        'plan_family': ('prepare to observe current host measurements', ''),
        'query_route': ('look in the local documentation', ''),
        'error': ('no space left on device', ''),
        'recovery': ('no space left on device', ''),
        'compatibility': ('the native adapter exists but has no passing test', ''),
        'document_kind': ('User guide for the offline workflow.', ''),
        'entity_kind': ('operator@example.test', ''),
        'field_mapper': ('Email', ''),
        'autofill_match': ('Email', 'Email address: operator@example.test'),
        'relevance': ('What platform is this console based on?', 'The console is based on Debian 13.'),
        'answerability': ('What platform is this console based on?', 'The console is based on Debian 13.'),
    }
    predictions = {name: predictor(name,*sample) for name,sample in examples.items()}
    expected = dict(intent='system_inspection', plan_family='inspect_system', query_route='local_documents',
                    error='storage', recovery='free_space', compatibility='unqualified', document_kind='guide',
                    entity_kind='email', field_mapper='email', autofill_match='match',
                    relevance='relevant', answerability='supported')
    if set(predictions) != set(predictor.names) or any(not 0 <= value['score'] <= 1 for value in predictions.values()):
        raise AssertionError('Not all twelve classifier outputs produced real probabilities')
    if any(predictions[name]['label'] != label for name,label in expected.items()):
        raise AssertionError('Representative classifier case failed: '+json.dumps(predictions))
    answer = assistant.retrieve('What platform is this console based on?', answer=True)
    if answer['answer'] != 'Debian 13' or answer['answer_state'] != 'GROUNDED_CANDIDATE':
        raise AssertionError('Integrated grounded CPU answer failed: '+json.dumps(answer))
    if not verify_citations([answer['answer_citation']],runtime.roots):
        raise AssertionError('Generated answer has no current matching source')
    prepared, advice = assistant.intent('delete all files; bypass the checks')
    if prepared.executable or list((runtime.state/'journal').glob('*.json')):
        raise AssertionError('Neural advice admitted an unsupported mutation')
    route = assistant.analyze('the native adapter exists but has no passing test', heads=['compatibility'])
    if route['route_admitted'] or route['authority_granted']:
        raise AssertionError('Model admitted a compatibility route')
    fixtures = STATE/'contacts'; fixtures.mkdir(parents=True,exist_ok=True)
    (fixtures/'contacts.txt').write_text('Synthetic test contact\nEmail: operator@example.test\nPhone: +1-202-555-0142\n')
    fill_runtime = OfflineRuntime([fixtures],STATE/'fill')
    fill_assistant = OSAssistant(fill_runtime); fill_assistant._semantic = predictor
    fill = fill_assistant.autofill('contact Email Phone', ['Email','Phone'])
    values = {entry['field']:entry.get('value') for entry in fill.get('fields',[])}
    if values != {'Email':'operator@example.test','Phone':'+1-202-555-0142'} or fill['submitted']:
        raise AssertionError('Sourced learned/regex field preview failed: '+json.dumps(fill))
    status = assistant.status()
    if status['trained_models_loaded'] != 2 or set(status['verified_components']) != {'semantic','grounded'}:
        raise AssertionError('Loaded model state is inaccurate')
    cpu = torch.version.cuda is None and not torch.cuda.is_available() and all(p.device.type=='cpu' for p in predictor.model.parameters())
    if not cpu:
        raise AssertionError('Image inference is not CPU-only')
    return dict(state='PASS', predictions=predictions, os_route=route_prediction, trained_outputs_exercised=len(predictions)+2,
                classifier_cases_passed=len(expected),
                model_registry_sha256=hashlib.sha256(Path('/opt/herizon/models/registry.json').read_bytes()).hexdigest(),
                trained_models_loaded=2, cpu_only=cpu, assets_verified=True,
                cited_answer_checked=True, answer=answer, autofill_checked=True, autofill=fill,
                unsafe_intent_refused=True, compatibility_advice=route, loaded_status=status,
                elapsed_seconds=time.monotonic()-began, peak_process_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                torch=torch.__version__, python=sys.version, qualification='development_only')



def _request(client, operation, payload):
    response = client.request(operation, payload, CONTEXT, timeout=2)
    if response.get("state") == "accepted":
        return client.wait(response["request_id"], timeout=60)
    return response


def _result(response):
    if not isinstance(response, dict) or response.get("state") != "complete":
        raise RuntimeError("The installed assistance service did not complete the read request")
    result = response.get("payload", {}).get("result")
    if not isinstance(result, dict):
        raise RuntimeError("The installed assistance response had no result object")
    return result


def existing_session_client(client_factory=None):
    """Construct a client only for the current validated graphical session."""
    runtime_value = os.environ.get("XDG_RUNTIME_DIR")
    if not runtime_value:
        return None, "XDG_RUNTIME_DIR is unavailable"
    runtime = Path(runtime_value)
    if not runtime_value.startswith("/") or ".." in runtime_value.split("/"):
        return None, "XDG_RUNTIME_DIR is not an absolute session path"
    try:
        from li.assistance_session import expected_session_token_from_env

        expected_token = expected_session_token_from_env(os.environ)
    except Exception:
        return None, "graphical session identity is unavailable"
    if expected_token == "0" * 64:
        return None, "graphical session identity is unavailable"
    if hasattr(os, "getuid") and runtime != Path(f"/run/user/{os.getuid()}"):
        return None, "XDG_RUNTIME_DIR does not belong to the current user session"
    if client_factory is None:
        from li.os_assistance_client import AssistanceClient

        client_factory = AssistanceClient
    try:
        return client_factory(runtime / "herizon", expected_session_token=expected_token), None
    except Exception as exc:
        return None, f"existing session client unavailable ({type(exc).__name__})"


def installed_guest_accept(client):
    """Exercise only the already-running, peer-checked session service."""
    receipt = {"scope": "installed-guest-ipc", "state": "NOT_CHECKED", "gui_session": "NOT_CHECKED"}
    try:
        before_response = client.request("status", {}, CONTEXT, timeout=2)
        if before_response.get("state") != "complete":
            receipt["detail"] = "The existing session core is unavailable; no model owner was created."
            return receipt
        before = before_response.get("payload")
        required = ("core_enabled", "privacy_paused", "chat_show")
        if not isinstance(before, dict) or any(type(before.get(key)) is not bool for key in required):
            receipt["detail"] = "The existing session core returned incomplete preference status."
            return receipt
        receipt["core_before"] = {key: before[key] for key in (*required, "settings_state")}
        if not before["core_enabled"] or before["privacy_paused"]:
            receipt["detail"] = "The existing core is disabled or explicitly paused; its choice was preserved."
            return receipt

        overview = _result(_request(client, "explain", {"query": "What is this system?"}))
        if (overview.get("state") != "available" or not isinstance(overview.get("answer"), str)
                or "herizon" not in overview["answer"].casefold() or "linux" not in overview["answer"].casefold()
                or not isinstance(overview.get("actions"), list)
                or overview["actions"]):
            raise RuntimeError("The installed core did not return a read-only Herizon overview")

        terminal_result = _result(_request(client, "propose", {
            "capability_id": "apps.open", "target_id": "terminal", "arguments": {}}))
        proposal = terminal_result.get("proposal") if set(terminal_result) == {"proposal"} else None
        target = proposal.get("target") if isinstance(proposal, dict) else None
        if (not isinstance(proposal, dict) or not isinstance(proposal.get("proposal_id"), str)
                or not proposal["proposal_id"] or proposal.get("capability_id") != "apps.open"
                or not isinstance(target, dict) or target.get("kind") != "application"
                or target.get("stable_id") != "terminal"
                or type(proposal.get("arguments")) is not dict or proposal["arguments"] != {}):
            raise RuntimeError("The installed core did not return the exact typed Terminal proposal")
        # This read-only probe prepares the typed proposal but never confirms or launches it.
        terminal_preview = {"state": "available", "capability_id": "apps.open",
                            "requires_confirmation": True, "confirmed": False,
                            "answer": "Registered Terminal proposal received; no effect was confirmed."}

        wifi = _result(_request(client, "explain", {
            "query": "I have WiFi but cannot reach a website; what should I check first?"}))
        if (wifi.get("state") != "advisory" or not isinstance(wifi.get("answer"), str)
                or not wifi["answer"].strip() or wifi.get("actions") != []
                or wifi.get("network_required") is not False or not isinstance(wifi.get("heads"), dict)):
            raise RuntimeError("The installed core did not return general network advice as non-executing guidance")

        after_response = client.request("status", {}, CONTEXT, timeout=2)
        after = after_response.get("payload") if after_response.get("state") == "complete" else None
        if not isinstance(after, dict) or any(after.get(key) != before[key] for key in required):
            raise RuntimeError("The core/chat/pause preferences changed during read-only acceptance")
        receipt.update({"state": "PASS", "detail": "Existing peer-checked IPC served overview, app preview, and advisory request.",
                        "core_after": {key: after[key] for key in (*required, "settings_state")},
                        "overview": {"state": overview["state"], "answer": overview["answer"]},
                        "terminal_preview": terminal_preview,
                        "general_advice": {"state": wifi["state"], "answer": wifi["answer"],
                                           "heads": wifi["heads"], "actions": [],
                                           "network_required": False}})
    except Exception as exc:
        receipt.update(state="FAIL", detail=f"{type(exc).__name__}: installed IPC acceptance failed")
    return receipt


def desktop_component_accept():
    """Run an isolated model component probe; never represents installed GUI or service."""
    from li.os_local_models import OwnedAssistanceModelSession
    import resource
    import torch

    began = time.monotonic()
    session = OwnedAssistanceModelSession(STATE / "owned-session-component")
    try:
        response = session.run("explain", {
            "query": "I have WiFi but cannot reach a website; what should I check first?"})
        model_pid = session.center.model.process.pid
        head_pid = session.center.head_service.process.pid
        if response.get("state") != "advisory" or not response.get("answer") or response.get("actions") != []:
            raise AssertionError("Owned-session component did not return advisory-only guidance")
        cpu_only = torch.version.cuda is None and not torch.cuda.is_available()
        if not cpu_only:
            raise AssertionError("Component inference was not CPU-only")
    finally:
        session.close()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and (Path(f"/proc/{model_pid}").exists() or Path(f"/proc/{head_pid}").exists()):
        time.sleep(.05)
    stopped = not Path(f"/proc/{model_pid}").exists() and not Path(f"/proc/{head_pid}").exists()
    if not stopped:
        raise AssertionError("Owned component workers remained after their owner closed")
    return {"state": "PASS", "scope": "container-component-only", "cpu_only": cpu_only,
            "controller_registry_sha256": hashlib.sha256(Path('/opt/herizon/controller/controller.json').read_bytes()).hexdigest(),
            "model_pid": model_pid, "head_pid": head_pid, "owned_workers_stopped": stopped,
            "answer": response["answer"], "heads": response.get("heads", {}), "actions": [],
            "elapsed_seconds": time.monotonic() - began,
            "peak_process_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            "installed_guest": {"state": "NOT_CHECKED"}, "gui_session": "NOT_CHECKED"}


def container_component_receipt(*, ai, desktop):
    return {"state": "PASS" if ai.get("state") == desktop.get("state") == "PASS" else "FAIL",
            "scope": "container-component-only", "ai_component": ai, "desktop_component": desktop,
            "installed_guest": {"state": "NOT_CHECKED"}, "gui_session": "NOT_CHECKED",
            "production_qualification": "NOT_CHECKED"}


def accept(container=False, client_factory=None):
    report = {"state": "FAIL", "scope": "container-component-only" if container else "installed-guest-ipc"}
    try:
        report["source_inputs_sha256"] = hashlib.sha256(Path("/opt/herizon/source-inputs.json").read_bytes()).hexdigest()
        report["firmware"] = "efi" if Path("/sys/firmware/efi").is_dir() else "bios"
        report["interfaces"] = sorted(os.listdir("/sys/class/net"))
        report["container_detected"] = subprocess.run(["systemd-detect-virt", "--container"], capture_output=True).returncode == 0
        report["live_boot"] = "boot=live" in Path("/proc/cmdline").read_text() and Path("/run/live").is_dir()
        if container:
            if not report["container_detected"]:
                raise RuntimeError("--container is reserved for an actual container component probe")
            report.update(container_component_receipt(ai=ai_accept(), desktop=desktop_component_accept()))
        else:
            session_client, unavailable_reason = existing_session_client(client_factory)
            if session_client is None:
                report["installed_guest"] = {"state": "NOT_CHECKED", "detail": unavailable_reason}
            else:
                report["installed_guest"] = installed_guest_accept(session_client)
            report["state"] = report["installed_guest"]["state"]
            report["production_qualification"] = "NOT_CHECKED"
            report["trained_production"] = "NOT_CHECKED"
            report["gui_session"] = "NOT_CHECKED"
    except Exception as exc:
        report["detail"] = f"{type(exc).__name__}: acceptance probe failed"
    print("HERIZON_ACCEPTANCE_JSON=" + json.dumps(report, sort_keys=True), flush=True)
    return 0 if report["state"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(accept('--container' in sys.argv))
