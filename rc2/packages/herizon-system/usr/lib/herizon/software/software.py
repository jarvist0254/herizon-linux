"""Herizon software browser. Opening the window sends nothing."""
import json,sys
from pathlib import Path
from PySide6.QtCore import QProcess,QStandardPaths,QTimer,Qt
from PySide6.QtWidgets import (QApplication,QWidget,QVBoxLayout,QHBoxLayout,QLabel,
    QPushButton,QLineEdit,QComboBox,QFileDialog,QMessageBox,QCheckBox)
HERE=Path(__file__).resolve().parent
def terminal(args):
    return QProcess.startDetached('/usr/bin/xfce4-terminal',['--disable-server','--hold','-x','/usr/bin/python3','-I',str(HERE/'packages.py'),*args])[0]
class Browser(QWidget):
    def __init__(self,query=''):
        super().__init__()
        self.proc=None
        self.saved=None
        self.setWindowTitle('GitHub software • Herizon Linux')
        self.resize(660,465)
        layout=QVBoxLayout(self)
        layout.setContentsMargins(22,16,22,16)
        layout.setSpacing(10)
        self.setStyleSheet("""
            QLabel#title {font-weight:bold;font-size:24px}
            QPushButton,QLineEdit,QComboBox {min-height:30px;padding:2px 8px}
            QPushButton:focus,QLineEdit:focus,QComboBox:focus {border:2px solid #248989}
            QLabel#notice {background:#143a4b;color:white;padding:10px;border-radius:6px}
        """)
        def row(*items):
            box=QHBoxLayout()
            for i,w in enumerate(items):box.addWidget(w,0 if i else 1)
            layout.addLayout(box)
        def text(value):
            label=QLabel(value)
            label.setWordWrap(True)
            label.setTextFormat(Qt.PlainText)
            layout.addWidget(label)
            return label
        text('GitHub software').setObjectName('title')
        self.online=QCheckBox('Allow GitHub requests for this window')
        self.stop=QPushButton('Cancel')
        row(self.online,self.stop)
        self.query=QLineEdit(query[:140])
        self.query.setMaxLength(140)
        self.query.setAccessibleName('Public repository search')
        self.query.setPlaceholderText('Project name or owner/repository')
        self.search=QPushButton('Search GitHub')
        row(self.query,self.search)
        self.repos=QComboBox()
        self.assets=QComboBox()
        for box,name in [(self.repos,'Repository'),(self.assets,'Release file')]:
            box.setAccessibleName(name)
            box.setMinimumContentsLength(14)
            box.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.latest=QPushButton('Latest release')
        row(self.repos,self.latest)
        self.download=QPushButton('Download…')
        row(self.assets,self.download)
        self.status=text('Offline. Enable GitHub requests to search public projects.')
        self.status.setObjectName('notice')
        self.status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.status.setMinimumWidth(1)
        layout.addStretch()
        text('Check the owner before installing. A matching SHA-256 verifies the download. It cannot tell you whether the software is safe.')
        self.install=QPushButton('Review Debian package…')
        layout.addWidget(self.install)
        self.search.clicked.connect(self.find)
        self.query.returnPressed.connect(self.search.click)
        self.latest.clicked.connect(self.fetch)
        self.download.clicked.connect(self.save)
        self.install.clicked.connect(self.review)
        self.online.toggled.connect(self.toggle)
        self.stop.clicked.connect(self.cancel)
        self.query.textChanged.connect(lambda *_: self.reset(True))
        self.repos.currentIndexChanged.connect(lambda *_: self.reset(False))
        self.assets.currentIndexChanged.connect(self.selected)
        self.refresh()
    def refresh(self):
        free=self.proc is None
        ready=free and self.online.isChecked()
        self.stop.setEnabled(not free)
        self.query.setEnabled(free)
        self.search.setEnabled(ready and bool(self.query.text().strip()))
        self.repos.setEnabled(ready and self.repos.count()>0)
        self.latest.setEnabled(self.repos.isEnabled())
        self.assets.setEnabled(ready and self.assets.count()>0)
        self.download.setEnabled(self.assets.isEnabled())
        self.install.setEnabled(bool(self.saved) and ready)
    def toggle(self,on):
        if not on:
            self.cancel()
            self.reset(True)
        self.status.setText('Review your query, then select Search GitHub.' if on else 'Offline. No further GitHub requests.')
        self.refresh()
    def reset(self,all_repos):
        self.saved=None
        if self.online.isChecked():self.status.setText('Check the project and repository owner before downloading.')
        if all_repos:self.repos.clear()
        self.assets.clear()
        self.refresh()
    def selected(self,*_):
        self.saved=None
        a=self.assets.currentData()
        if a:self.status.setText(a['repo']+'  /  '+a['name']+'\nSHA-256  '+a['digest'])
        self.refresh()
    def cancel(self):
        if self.proc:
            job,self.proc=self.proc,None
            job.terminate()
            if not job.waitForFinished(800):
                job.kill()
                job.waitForFinished(400)
            job.deleteLater()
            self.status.setText('Request cancelled.')
        self.refresh()
    def closeEvent(self,event):
        self.cancel()
        super().closeEvent(event)
    def find(self):
        self.reset(True)
        self.start('search',self.query.text())
    def fetch(self):
        self.reset(False)
        self.start('assets',self.repos.currentData())
    def save(self):
        folder=QFileDialog.getExistingDirectory(self,'Save verified download',QStandardPaths.writableLocation(QStandardPaths.DownloadLocation))
        if folder:self.start('download',[self.assets.currentData(),folder])
    def start(self,op,arg):
        if not self.online.isChecked() or self.proc:return
        proc=self.proc=QProcess(self)
        self.refresh()
        self.status.setText('Verifying download…' if op=='download' else 'Contacting GitHub…')
        proc.finished.connect(lambda *_:self.finish(proc,op))
        proc.errorOccurred.connect(lambda *_:self.finish(proc,op))
        proc.start('/usr/bin/python3',['-I',str(HERE/'github_store.py')])
        proc.write(json.dumps([op,arg]).encode())
        proc.closeWriteChannel()
        QTimer.singleShot(300000 if op=='download' else 35000,lambda:self.cancel() if self.proc is proc else None)
    def finish(self,proc,op):
        if self.proc is not proc:return
        self.proc=None
        proc.deleteLater()
        try:
            data=json.loads(bytes(proc.readAllStandardOutput()))
            if 'error' in data:
                self.status.setText(data['error'])
                return
            value=data['result']
            if op=='search':
                for name,stars in value:self.repos.addItem(f'{name}   ·   {stars:,} stars',name)
                self.status.setText('Check the repository owner and select Latest release.' if value else 'No matching project.')
            elif op=='assets':
                for item in value:self.assets.addItem(item['name']+'   ·   %.1f MiB'%(item['size']/1048576),item)
                if not value:self.status.setText('No release files with a GitHub SHA-256 under 1 GiB.')
            else:
                package=value['package']
                self.saved=value if package and package[1] in ('amd64','all') else None
                self.status.setText('Verified and saved to '+value['path']+('\nOnly amd64 and all Debian packages can be installed here.' if not self.saved else ''))
        except (ValueError,TypeError,KeyError):
            self.status.setText('Request failed. Check the connection and try again.')
        finally:self.refresh()
    def review(self):
        if not self.saved:return
        name,arch,version=self.saved['package']
        a=self.assets.currentData()
        msg=f"Install {name} {version} ({arch}) from {a['repo']}?\n\n{a['name']}\nSHA-256 {a['digest']}\n\nThe publisher can run scripts as administrator. Debian repositories will supply dependencies. Review the terminal plan before continuing."
        if QMessageBox.question(self,'Trust this publisher?',msg,QMessageBox.Yes|QMessageBox.No,QMessageBox.No)==QMessageBox.Yes:
            opened=terminal(['install',self.saved['path'],a['digest']])
            self.status.setText('Review the installation in the terminal.' if opened else 'Could not open the terminal.')
if __name__=='__main__':
    app=QApplication([])
    window=Browser(sys.argv[1] if len(sys.argv)==2 else '')
    window.show()
    sys.exit(app.exec())
