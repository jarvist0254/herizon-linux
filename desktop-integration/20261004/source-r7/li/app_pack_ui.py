"""Offline app packs, usable independently of the AI switch."""
import threading
from pathlib import Path

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication, QComboBox, QLabel, QMessageBox, QPushButton, QPlainTextEdit, QVBoxLayout, QWidget
from li.app_packs import load_catalog, list_packs, packages_for_pack


class Result(QObject):
    done = Signal(int)


def main():
    import subprocess
    app = QApplication([])
    catalog = load_catalog('/opt/herizon/app-packs/catalog.json')
    window = QWidget(); window.setWindowTitle('Herizon app packs'); window.resize(500, 480)
    layout = QVBoxLayout(window)
    layout.addWidget(QLabel('Install optional apps from this image. Debian APT handles their updates.'))
    choices = QComboBox()
    for pack in list_packs(catalog):
        if not pack['core']:
            choices.addItem(f"{pack['label']} — {pack['count']} selections", pack['id'])
    layout.addWidget(choices)
    names = QPlainTextEdit(); names.setReadOnly(True); layout.addWidget(names)
    status = QLabel('Changes are kept in this live session.'); status.setWordWrap(True); layout.addWidget(status)
    install = QPushButton('Install selected pack'); layout.addWidget(install)
    def show_pack():
        names.setPlainText('\n'.join(packages_for_pack(choices.currentData(), catalog)))
    choices.currentIndexChanged.connect(show_pack); show_pack()
    signals = Result()
    def completed(code):
        choices.setEnabled(True); install.setEnabled(True)
        status.setText('Pack installed. Its apps are available in the desktop menu.' if code == 0 else
                       'Installation failed. Read /var/log/herizon/app-packs/'+choices.currentData()+'.log for details. Offline caches can become stale after online updates.')
    signals.done.connect(completed)
    def selected():
        pack = choices.currentData()
        if QMessageBox.question(window, 'Install app pack', f'Install the {pack} pack and its dependencies for this live session?',
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        choices.setEnabled(False); install.setEnabled(False); status.setText('Installing selected apps…')
        def run():
            try:
                code = subprocess.run(['sudo','-n','--','/usr/local/bin/herizon-app-pack',pack],
                                      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode
            except OSError:
                code = 1
            signals.done.emit(code)
        threading.Thread(target=run, daemon=True).start()
    install.clicked.connect(selected)
    window.show()
    return app.exec()


if __name__ == '__main__':
    raise SystemExit(main())
