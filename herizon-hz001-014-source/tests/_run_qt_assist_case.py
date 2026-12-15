import argparse
import sys
import types

# The CLI module imports runtime only for non-assistance commands. Keep that
# unrelated runtime out of this focused process while exercising the real CLI,
# TerminalAssistance, QApplication, and AssistanceChooser.
runtime = types.ModuleType("li.os_runtime")
runtime.OfflineRuntime = object
runtime.VERSION = "test"
runtime.selftest = lambda *_args, **_kwargs: {"state": "PASS"}
sys.modules["li.os_runtime"] = runtime

from PySide6.QtWidgets import QApplication, QDialog
from li.os_assistance_protocol import SuggestionSet
from li.terminal_assistance import TerminalAssistance
import li.herizon_cli as cli

class Client:
    def request(self, operation, payload, context, timeout):
        assert operation == "suggest"
        result = {
            "state": "available",
            "suggestions": [{
                "suggestion_id": "cmd-1",
                "text": "mount /dev/example /mnt/example",
                "executable": "/usr/bin/mount",
                "arguments": ["/dev/example", "/mnt/example"],
                "installed_version": None,
                "documentation": [],
                "effects": [],
                "privilege": "user",
                "risk": "ordinary",
                "uncertainty": [],
            }],
            "inventory_generation": "fixture-generation",
            "uncertainty": [],
        }
        return {"state": "complete", "payload": {"result": result}}

    def wait(self, request_id, timeout):
        raise AssertionError("complete response must not wait")

adapter = TerminalAssistance(Client())
cli._terminal_assistance = lambda: adapter

original_exec = QDialog.exec
def close_real_dialog(self):
    app = QApplication.instance()
    if app is None:
        raise AssertionError("CLI must create QApplication before constructing the chooser")
    if app.platformName() != "offscreen":
        raise AssertionError("test must use the real Qt offscreen platform")
    self.reject()
    print("REAL_QDIALOG_READY", flush=True)
    return QDialog.DialogCode.Rejected
QDialog.exec = close_real_dialog

if len(sys.argv) != 2:
    raise SystemExit("expected assist action")
action = sys.argv[1]
args = ["assist", action]
if action == "readline":
    args += ["--cursor-bytes", "4"]
code = cli.main(args)
print(f"HELPER_RETURN={code}", flush=True)
