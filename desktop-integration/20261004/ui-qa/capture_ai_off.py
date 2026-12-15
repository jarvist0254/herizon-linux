from pathlib import Path
import time

from PySide6.QtWidgets import QApplication

from li.desktop_bubble import DesktopBubble
from li.os_controller import CommandCenter

Path("/home/herizon/Documents").mkdir(parents=True, exist_ok=True)
Path("/opt/herizon/knowledge").mkdir(parents=True, exist_ok=True)
app = QApplication([])
controller = CommandCenter(
    roots=[Path("/home/herizon/Documents"), Path("/opt/herizon/knowledge")],
    state_dir=Path("/tmp/herizon-ui-qa-state"),
)
bubble = DesktopBubble(controller)
deadline = time.monotonic() + 15
while time.monotonic() < deadline:
    app.processEvents()
    if not bubble._status_pending and not bubble._toggle_pending:
        break
    time.sleep(0.01)
else:
    raise TimeoutError("real controller status did not reach the bubble")

status = controller.status()
assert status["ai_enabled"] is False
assert bubble.ai_toggle.isChecked() is False
assert controller.model.process is None and controller.head_service.process is None
bubble.toggle_panel()
app.processEvents()
time.sleep(0.2)
screen = app.primaryScreen()
assert screen is not None and bubble.isVisible()
assert "AI is off" in bubble.state_label.text()
output = Path("/qa-out/desktop-bubble-ai-off.png")
assert screen.grabWindow(0).save(str(output), "PNG")
assert controller.model.process is None and controller.head_service.process is None
print(f"captured={output} size={output.stat().st_size} ai_enabled={status['ai_enabled']} model_process=none head_process=none")
app.quit()
