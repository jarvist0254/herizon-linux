from PySide6.QtCore import QElapsedTimer, QEventLoop, QTimer
from PySide6.QtWidgets import QApplication, QPushButton
from li.desktop_bubble import DesktopBubble
from li.os_controller import CommandCenter
from pathlib import Path
import sys
app=QApplication.instance() or QApplication([])
Path('/home/herizon/Documents').mkdir(parents=True,exist_ok=True)
Path('/opt/herizon/knowledge').mkdir(parents=True,exist_ok=True)
controller=CommandCenter(roots=[Path('/home/herizon/Documents'),Path('/opt/herizon/knowledge')],state_dir=Path('/tmp/herizon-ui-qa-state'))
bubble=DesktopBubble(controller)
def wait_for(predicate, timeout_ms=180000):
    timer=QElapsedTimer(); timer.start()
    while timer.elapsed()<timeout_ms:
        app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 100)
        if predicate(): return True
        QTimer.singleShot(10, lambda: None)
    return False
assert wait_for(lambda: not bubble._status_pending), 'startup status timeout'
assert not controller.status()['ai_enabled'], 'new state did not default AI off'
assert controller.model.process is None and controller.head_service.process is None, 'model activated at UI construction'
bubble.ai_toggle.setChecked(True)
assert wait_for(lambda: not bubble._toggle_pending), 'AI enable timeout'
assert controller.status()['ai_enabled'] is True
bubble.entry.setText('inspect system'); bubble._send()
assert wait_for(lambda: bubble._inflight_request is None, 180000), 'request timeout'
assert bubble.actions_layout.count() == 1, 'real controller did not return explicit inspect action'
button=bubble.actions_layout.itemAt(0).widget()
assert isinstance(button,QPushButton)
button.click()
assert wait_for(lambda: 'Observed output:' in bubble.transcript.toPlainText(), 30000), 'verified observed bytes not shown'
assert 'Observed output:' in bubble.transcript.toPlainText()
bubble.ai_toggle.setChecked(False)
assert wait_for(lambda: not bubble._toggle_pending), 'AI disable timeout'
assert controller.status()['ai_enabled'] is False
assert controller.model.process is None and controller.head_service.process is None, 'AI off left owned workers active'
print('PASS real Linux PySide6/Xvfb/controller: startup AI-off/lazy, head+route request, explicit action bytes, persisted AI-off and worker shutdown')
bubble._shutdown(); app.processEvents()


