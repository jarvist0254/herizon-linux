"""Offline app packs, usable independently of the AI switch."""
import threading
from dataclasses import dataclass
from pathlib import Path
import subprocess

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication, QComboBox, QLabel, QMessageBox, QPushButton, QPlainTextEdit, QVBoxLayout, QWidget
from li.app_packs import load_catalog, list_packs, packages_for_pack
from li.desktop_style import style_window


@dataclass(frozen=True)
class PackRequestResult:
    returncode: int
    authentication_cancelled: bool = False


def request_pack(pack, runner=subprocess.run):
    packages_for_pack(pack, load_catalog('/opt/herizon/app-packs/catalog.json') if Path('/opt/herizon/app-packs/catalog.json').is_file() else None)
    ready = runner(['/usr/bin/sudo', '-n', '--', '/bin/true'], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    helper = '/usr/local/bin/herizon-app-pack'
    command = ['/usr/bin/sudo', '-n', '--', helper, pack] if ready.returncode == 0 else ['/usr/bin/pkexec', helper, pack]
    result = runner(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return PackRequestResult(
        returncode=result.returncode,
        authentication_cancelled=command[0] == '/usr/bin/pkexec' and result.returncode == 126,
    )


def pack_status_text(result: PackRequestResult, pack: str) -> str:
    if result.authentication_cancelled:
        return 'Authentication cancelled. No package changes were made.'
    if result.returncode == 0:
        return 'Pack installed. Its apps are available in the desktop menu.'
    return ('Installation failed. Read /var/log/herizon/app-packs/' + pack +
            '.log for details. Offline caches can become stale after online updates.')


class Result(QObject):
    done = Signal(object)


def main():
    app = QApplication([])
    catalog = load_catalog('/opt/herizon/app-packs/catalog.json')
    window = QWidget(); window.setWindowTitle('Herizon app packs'); window.resize(500, 480)
    layout = QVBoxLayout(window)
    style_window(window, layout)
    title = QLabel('Tools for your workflow'); title.setObjectName('title'); layout.addWidget(title)
    description = QLabel('Choose an app collection. The image includes an offline snapshot; Debian supplies maintained package updates when you connect.'); description.setWordWrap(True); layout.addWidget(description)
    choices = QComboBox()
    for pack in list_packs(catalog):
        if not pack['core']:
            choices.addItem(f"{pack['label']} — {pack['count']} selections", pack['id'])
    layout.addWidget(choices)
    names = QPlainTextEdit(); names.setReadOnly(True); layout.addWidget(names)
    installed = Path('/etc/herizon/installed').is_file()
    status = QLabel('Apps remain installed after restart.' if installed else 'This temporary live session resets after shutdown. Install Herizon to keep your apps.'); status.setWordWrap(True); layout.addWidget(status)
    install = QPushButton('Install selected pack'); layout.addWidget(install)
    def show_pack():
        names.setPlainText('\n'.join(packages_for_pack(choices.currentData(), catalog)))
    choices.currentIndexChanged.connect(show_pack); show_pack()
    signals = Result()
    def completed(result):
        choices.setEnabled(True); install.setEnabled(True)
        status.setText(pack_status_text(result, choices.currentData()))
    signals.done.connect(completed)
    def selected():
        pack = choices.currentData()
        if QMessageBox.question(window, 'Install app pack', f'Install the {pack} collection and its dependencies?' + ('' if installed else ' Changes last for this live session.'),
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        choices.setEnabled(False); install.setEnabled(False); status.setText('Installing selected apps…')
        def run():
            try:
                result = request_pack(pack)
            except OSError:
                result = PackRequestResult(returncode=1)
            signals.done.emit(result)
        threading.Thread(target=run, daemon=True).start()
    install.clicked.connect(selected)
    window.show()
    return app.exec()


if __name__ == '__main__':
    raise SystemExit(main())
