"""Optional NVIDIA NOCA v0.0.1 controller checks for a disposable desktop."""
from pathlib import Path
import hashlib
import http.client
import json
import os
import platform
import secrets
import signal
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import time

VERSION = "0.0.1"
CONTROLLER = Path("/opt/herizon/noca/computer_controller")
CONTROLLER_SHA256 = "8ac100c672e52164c02c8782bdba5d19b28b869a6874d28a39f707e1d63be100"
MODULE = Path(__file__).resolve()
TOOLS = tuple(Path("/usr/bin") / name for name in (
    "bwrap", "xvfb-run", "Xvfb", "xauth", "dbus-run-session", "openssl", "python3",
))
FIELDS = ("Destination", "Subject", "Notes")
FIXTURE_VALUES = ("Public library", "Planning meeting", "Bring agenda")
OPERATIONS = ("status", "capabilities", "diagnostics", "test", "editor", "cancel")
EDITOR = Path("/usr/bin/mousepad")
EDITOR_TITLE = "Untitled 1 - Mousepad"
EDITOR_MENUS = ("File", "Edit", "Search", "View", "Document", "Help")
TIMEOUT_SECONDS = 18
PORT = 8000
RESPONSE_BYTES = 512 * 1024
_guard = threading.Lock()
_active = None


def _result(ok, state, answer, **facts):
    if not ok and state in ('backend_error', 'unavailable', 'timeout', 'isolation_unavailable', 'version_mismatch'):
        answer += ' No desktop action was sent. Continue manually or use /noca diagnostics.'
    return dict(ok=ok, state=state, answer=answer, backend="nvidia_noca_computer_controller",
                version=VERSION, **facts)


def _availability():
    if sys.platform != "linux" or platform.machine() != "x86_64":
        return "NVIDIA NOCA test requires Linux x86-64."
    if not CONTROLLER.exists():
        return "The optional NVIDIA NOCA v0.0.1 controller is missing."
    try:
        for path in (CONTROLLER, *CONTROLLER.parents):
            mode = path.lstat()
            expected = stat.S_ISREG if path == CONTROLLER else stat.S_ISDIR
            if mode.st_uid != 0 or mode.st_mode & 0o022 or not expected(mode.st_mode):
                return "The optional NOCA controller path must be root-owned and protected."
        if not os.access(CONTROLLER, os.X_OK):
            return "The optional NOCA controller is not executable."
    except OSError:
        return "The optional NOCA controller path is unreadable."
    missing = [p.name for p in TOOLS if not os.access(p, os.X_OK)]
    if missing:
        return "NOCA sandbox dependencies are missing: " + ", ".join(missing) + "."
    return None


def _editor_available():
    try:
        for path in (EDITOR, *EDITOR.parents):
            info = path.lstat()
            expected = stat.S_ISREG if path == EDITOR else stat.S_ISDIR
            if info.st_uid != 0 or info.st_mode & 0o022 or not expected(info.st_mode):
                return False
        return os.access(EDITOR, os.X_OK)
    except OSError:
        return False


def _editor_result(receipt, elapsed_ms):
    if (not isinstance(receipt, dict) or set(receipt) != {"provider", "application", "menus"}
            or receipt["provider"] != "linux_atspi" or receipt["application"] != "mousepad"
            or not isinstance(receipt["menus"], list)):
        return _result(False, "backend_error", "Unexpected NOCA editor response.")
    menus = receipt["menus"]
    if len(menus) < 3 or menus != [name for name in EDITOR_MENUS if name in menus]:
        return _result(False, "backend_error", "NOCA could not verify the editor menus.")
    return _result(True, "observed",
                   "NVIDIA NOCA found these enabled menus in a fresh, isolated Mousepad window: "
                   + ", ".join(menus) + ". No documents were opened or desktop windows accessed.",
                   elapsed_ms=elapsed_ms, **receipt)


def _command(*, editor=False):
    args = [
        str(TOOLS[0]), "--unshare-all", "--unshare-user", "--uid", "65534", "--gid", "65534", "--die-with-parent", "--new-session", "--cap-drop", "ALL",
        "--clearenv", "--ro-bind", "/usr", "/usr", "--symlink", "usr/bin", "/bin",
        "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib64", "/lib64",
        "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--chmod", "1777", "/tmp",
        "--ro-bind", str(MODULE), "/adapter.py", "--ro-bind", str(CONTROLLER), "/controller",
        "--setenv", "HOME", "/tmp", "--setenv", "PATH", "/usr/bin:/bin",
        "--setenv", "LANG", "C.UTF-8", "--setenv", "NO_AT_BRIDGE", "0",
        "--chdir", "/tmp",
    ]
    for path in ("/etc/passwd", "/etc/group", "/etc/alternatives", "/etc/machine-id", "/etc/fonts", "/etc/ld.so.cache"):
        args.extend(("--ro-bind-try", path, path))
    return args + ["/usr/bin/xvfb-run", "-a", "-s", "-screen 0 800x600x24 -nolisten tcp",
                   "/usr/bin/dbus-run-session", "--", "/usr/bin/python3", "-I", "/adapter.py",
                   "--editor-worker" if editor else "--worker"]


def _stop(process):
    if process.poll() is None:
        # The only process group this adapter signals is one it owns.
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()


def _run(*, editor=False):
    global _active
    started = time.monotonic()
    problem = _availability()
    if problem:
        return _result(False, "unavailable", problem)
    if editor and not _editor_available():
        return _result(False, "unavailable", "A protected installation of Mousepad is required.")
    try:
        with CONTROLLER.open("rb") as stream:
            compatible = hashlib.file_digest(stream, "sha256").hexdigest() == CONTROLLER_SHA256
    except OSError:
        return _result(False, "unavailable", "The optional NOCA controller could not be read.")
    if not compatible:
        return _result(False, "version_mismatch", "The optional NOCA controller does not match the verified v0.0.1 binary.")

    with _guard:
        if _active is not None:
            return _result(False, "busy", "A NOCA operation is already running here.")
        try:
            process = subprocess.Popen(_command(editor=editor), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL, start_new_session=True,
                                       env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"})
        except OSError:
            return _result(False, "unavailable", "The NOCA isolation launcher could not start.")
        cancel = threading.Event()
        _active = process, cancel
    try:
        output, _ = process.communicate(timeout=TIMEOUT_SECONDS)
        if cancel.is_set():
            return _result(False, "cancelled", "The isolated NOCA operation was cancelled.")
        if len(output) > 4096:
            return _result(False, "backend_error", "NOCA returned an oversized response.")
        lines = output.splitlines()
        if b"HERIZON_NOCA_WORKER_READY" not in lines:
            return _result(False, "isolation_unavailable", "The isolated NOCA desktop did not start. Check local user namespaces and desktop dependencies.")
        receipts = [line.removeprefix(b"HERIZON_NOCA_RECEIPT ") for line in lines
                    if line.startswith(b"HERIZON_NOCA_RECEIPT ")]
        if process.returncode or len(receipts) != 1:
            return _result(False, "backend_error", "NOCA could not verify the isolated desktop.")
        receipt = json.loads(receipts[0])
        if editor:
            return _editor_result(receipt, round((time.monotonic() - started) * 1000))
        if receipt != {"fields": list(FIELDS), "provider": "linux_atspi", "verified_values": len(FIXTURE_VALUES)}:
            return _result(False, "backend_error", "NOCA returned an unexpected fixture observation.")
        return _result(True, "passed", "NVIDIA NOCA filled and verified three synthetic fields in an isolated GTK test window.",
                       provider="linux_atspi", field_count=len(FIELDS),
                       elapsed_ms=round((time.monotonic() - started) * 1000))
    except subprocess.TimeoutExpired:
        return _result(False, "timeout", "The isolated NVIDIA NOCA operation timed out.")
    except KeyboardInterrupt:
        return _result(False, "cancelled", "The isolated NOCA operation was cancelled.")
    except (OSError, ValueError):
        return _result(False, "backend_error", "NOCA did not return a valid observation.")
    finally:
        with _guard:
            _stop(process)
            _active = None


def query(args: str) -> dict:
    """Report capabilities or observe this adapter's own throwaway test window."""
    if not isinstance(args, str) or len(args) > 32 or len(args.splitlines()) > 1:
        return _result(False, "invalid", "Use /noca status, capabilities, diagnostics, test, editor, or cancel.")
    action = args.strip().casefold() or "status"
    if action not in OPERATIONS:
        return _result(False, "invalid", "Use /noca status, capabilities, diagnostics, test, editor, or cancel.")
    if action == "editor":
        return _run(editor=True)
    if action == "test":
        return _run()
    if action == "cancel":
        with _guard:
            if _active is None:
                return _result(False, "idle", "No NOCA test is running here.")
            process, cancelled = _active
            cancelled.set()
            _stop(process)
            return _result(True, "cancelled", "The isolated NOCA operation was cancelled.")
    problem = _availability()
    if not problem:
        try:
            with CONTROLLER.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != CONTROLLER_SHA256:
                    problem = "The controller differs from the verified NVIDIA NOCA v0.0.1 binary."
        except OSError:
            problem = "Could not read the optional NVIDIA NOCA controller."
    with _guard:
        running = _active is not None
    status = problem or ("Controller v0.0.1 SHA-256 verified. " +
                         ("A check is in progress here." if running else
                          "No test running here. Use /noca test to check the live backend."))
    status += (" Use /noca editor to inspect menus in a new, isolated Mousepad window."
               if not problem and _editor_available() else
               " /noca editor requires the verified controller and a protected Mousepad installation.")
    desktop = (" Herizon handles your desktop separately. Try “what window is active?” "
               "(/desktop active) or “open the text editor” (/desktop editor). "
               "Opening an app requires your review.")
    if action == "capabilities":
        return _result(True, "capabilities", status +
                       " The NVIDIA NOCA adapter can inspect, fill and verify fields through Linux "
                       "accessibility in a disposable test desktop only. It cannot control your open windows. "
                       "Use /noca status, /noca diagnostics, /noca test or /noca cancel." + desktop,
                       operations=list(OPERATIONS), test_prerequisites_present=problem is None,
                       reason=problem, running=running)
    if action == "diagnostics":
        status += " Tests require Bubblewrap user, PID and network isolation, Xvfb and AT-SPI. No GPU is required."
    return _result(not problem, "unavailable" if problem else "candidate",
                   status + desktop, running=running)


def _fixture():
    import gi
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk

    window = Gtk.Window(title="Herizon NOCA self-test: disposable form")
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    window.add(box)
    for name in FIELDS:
        label = Gtk.Label(label=name)
        box.add(label)
        entry = Gtk.Entry()
        entry.get_accessible().set_name(name)
        box.add(entry)
    window.show_all()
    Gtk.main()


def _get_json(path, context, token, data=None):
    # HTTPS is confined to loopback in the worker namespace. No proxy or redirects.
    # Enumerating a complete accessibility tree takes longer than a status
    # lookup on an offline CPU VM. The parent still bounds the whole job.
    timeout = 4.0 if path == "/accessibility/snapshot" else 1.0
    connection = http.client.HTTPSConnection("127.0.0.1", PORT, context=context, timeout=timeout)
    headers = {"Authorization": "Bearer " + token}
    if data is not None:
        headers["Content-Type"] = "application/json"
    try:
        connection.request("POST" if data is not None else "GET", path, body=data, headers=headers)
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError("controller HTTP status")
        body = response.read(RESPONSE_BYTES + 1)
        if len(body) > RESPONSE_BYTES:
            raise ValueError("large controller response")
        message = json.loads(body)
        if not isinstance(message, dict):
            raise ValueError("invalid controller response")
        return message
    finally:
        connection.close()


def _root(context, token, fixture, controller):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if fixture.poll() is not None or controller.poll() is not None:
            raise RuntimeError("controller or fixture exited")
        try:
            schema = _get_json("/openapi.json", context, token)
            if not {"/accessibility/roots", "/accessibility/snapshot", "/accessibility/action"} <= schema.get("paths", {}).keys():
                raise ValueError("unsupported controller contract")
            roots = _get_json("/accessibility/roots", context, token)
            windows = [r for r in roots["data"]["roots"] if r["provider"] == "linux_atspi" and r["kind"] == "window" and r.get("bounds") and r["bounds"]["x"] >= 0]
            if roots.get("ok") is True and len(windows) == 1:
                return windows[0]
        except (OSError, http.client.HTTPException, KeyError, TypeError, ValueError, AttributeError):
            pass
        time.sleep(.2)
    raise TimeoutError("window observation deadline")


def _inspect_editor(context, token, editor, controller):
    root = _root(context, token, editor, controller)
    if (root["pid"] != editor.pid or root["title"] != EDITOR_TITLE
            or not isinstance(root["root_id"], str) or not root["root_id"]):
        raise RuntimeError("unexpected editor root")
    body = {"scope": {"type": "root", "root_id": root["root_id"]}}
    response = _get_json("/accessibility/snapshot", context, token, json.dumps(body).encode())
    if response.get("ok") is not True or editor.poll() is not None or controller.poll() is not None:
        raise RuntimeError("editor observation failed")
    state = response["data"]["state"]
    header = state["header"]
    if (header["root_id"] != root["root_id"] or header["root_generation"] != root["root_generation"]
            or not isinstance(state["outline"], list)):
        raise RuntimeError("unexpected editor snapshot")
    nodes = state["outline"]
    windows = [n["name"]["value"] for n in nodes if n["role"] == "window"]
    if windows != [EDITOR_TITLE] or sum(n["role"] == "menu_bar" for n in nodes) != 1:
        raise RuntimeError("unexpected editor window")
    # Never return arbitrary labels, titles, text, or controller data.
    observed = [n["name"]["value"] for n in nodes if n["role"] == "menu" and n["enabled"] is True]
    menus = [name for name in EDITOR_MENUS if observed.count(name) == 1]
    if len(menus) < 3:
        raise RuntimeError("unrecognized editor menus")
    return {"provider": "linux_atspi", "application": "mousepad", "menus": menus}


def _observe(context, token, fixture, controller):
    """Fill only fixed synthetic fields, and verify via new semantic snapshots."""
    root = _root(context, token, fixture, controller)
    body = {"scope": {"type": "root", "root_id": root["root_id"]}}

    def snapshot():
        result = _get_json("/accessibility/snapshot", context, token, json.dumps(body).encode())
        if result.get("ok") is not True:
            raise RuntimeError("snapshot failed")
        state = result["data"]["state"]
        windows = [n for n in state["outline"] if n.get("role") == "window"]
        if len(windows) != 1 or windows[0].get("name", {}).get("value") != "Herizon NOCA self-test: disposable form":
            raise RuntimeError("unexpected fixture window")
        nodes = [n for n in state["outline"] if n.get("role") == "text"]
        names = [n.get("name", {}).get("value") for n in nodes]
        if len(nodes) != len(FIELDS) or set(names) != set(FIELDS):
            raise RuntimeError("unexpected fixture fields")
        return state["header"]["state_id"], {n["name"]["value"]: n for n in nodes}

    for name, value in zip(FIELDS, FIXTURE_VALUES):
        state, nodes = snapshot()
        node = nodes[name]
        if not node.get("enabled") or "set_text" not in node.get("actions", []):
            raise RuntimeError("fixture field not editable")
        req = {"state_id": state, "idempotency_key": secrets.token_hex(16),
               "deadline_ms": 3000,
               "action": {"action": "set_text", "target": {"ref": node["ref"]}, "text": value}}
        result = _get_json("/accessibility/action", context, token, json.dumps(req).encode())
        if result.get("ok") is not True:
            raise RuntimeError("fixture action failed")
        _, after = snapshot()
        if after[name].get("text", {}).get("value") != value:
            raise RuntimeError("fixture value did not match after action")
    _, after = snapshot()
    if any(after[n].get("text", {}).get("value") != v for n, v in zip(FIELDS, FIXTURE_VALUES)):
        raise RuntimeError("fixture final snapshot mismatch")
    return {"fields": list(FIELDS), "provider": "linux_atspi", "verified_values": len(FIXTURE_VALUES)}


def _worker(*, editor=False):
    # Only the parent sandbox runner calls this. It is never a public operation.
    interfaces = {line.split(":", 1)[0].strip() for line in
                  Path("/proc/net/dev").read_text().splitlines()[2:]}
    if os.geteuid() != 65534 or interfaces != {"lo"} or Path("/dev/dri").exists():
        raise SystemExit("unexpected NOCA isolation")
    print("HERIZON_NOCA_WORKER_READY", flush=True)
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as temp:
        tmp = Path(temp)
        token = secrets.token_hex(32)
        (tmp / "hash").write_text("sha256:" + hashlib.sha256(token.encode("ascii")).hexdigest() + "\n")
        subprocess.run(
            ["/usr/bin/openssl", "req", "-x509", "-config", "/dev/null", "-newkey", "rsa:2048", "-nodes", "-days", "1",
             "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1",
             "-keyout", str(tmp / "key.pem"), "-out", str(tmp / "pub.pem")],
            check=True, timeout=5, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        env = {**os.environ, "NOCA_SERVICE_AUTH_TOKEN_FILE": str(tmp / "hash"),
               "NOCA_SERVICE_TLS_CERT_FILE": str(tmp / "pub.pem"),
               "NOCA_SERVICE_TLS_KEY_FILE": str(tmp / "key.pem"),
               "NOCA_SERVICE_CREDENTIAL_FORMAT": "sha256-v1",
               "COMPUTER_INTERACTION_HOST": "127.0.0.1", "COMPUTER_INTERACTION_PORT": str(PORT)}
        fixture_env = os.environ.copy()
        # This isolated fixture uses only ASCII. Avoid scanning unrelated font
        # families when Xvfb starts without a persistent fontconfig cache.
        font_dir = Path("/usr/share/fonts/truetype/dejavu")
        if (font_dir / "DejaVuSans.ttf").is_file():
            config = tmp / "fonts.conf"
            config.write_text("<fontconfig><dir>/usr/share/fonts/truetype/dejavu</dir>"
                              f"<cachedir>{tmp}/fontcache</cachedir></fontconfig>")
            fixture_env["FONTCONFIG_FILE"] = str(config)
        command = ([str(EDITOR), "--disable-server"] if editor else
                   ["/usr/bin/python3", "-I", "/adapter.py", "--fixture"])
        fixture = subprocess.Popen(command, env=fixture_env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        children = [fixture]
        try:
            controller = subprocess.Popen(["/controller"], env=env, stdout=subprocess.DEVNULL,
                                          stderr=subprocess.DEVNULL, cwd=tmp)
            children.append(controller)
            context = ssl.create_default_context(cafile=str(tmp / "pub.pem"))
            observe = _inspect_editor if editor else _observe
            result = observe(context, token, fixture, controller)
            print("HERIZON_NOCA_RECEIPT " + json.dumps(result), flush=True)
        finally:
            for child in reversed(children):
                if child.poll() is None:
                    child.terminate()
                    try:
                        child.wait(timeout=1)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait()


if __name__ == "__main__":
    if sys.argv[1:] == ["--fixture"]:
        _fixture()
    elif (sys.argv[1:] in (["--worker"], ["--editor-worker"]) and Path("/controller").is_file()
          and Path("/adapter.py").resolve() == MODULE and Path("/proc/self/status").is_file()):
        _worker(editor=sys.argv[1] == "--editor-worker")
    else:
        raise SystemExit(2)

