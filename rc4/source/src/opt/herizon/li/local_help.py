"""Read-only help for installed Herizon features. Never dispatch model commands."""
from pathlib import Path
import re

MANUAL=Path('/usr/share/herizon/manual/USER_MANUAL.md')
SCOPE=('Chat document access is separate: use /documents to review its folder permissions, '
       'allow filename search and reading separately, and revoke either permission there. '
       'Use /find to search those Chat folders. Native Search has its own owner-configured '
       'scope, which may be wider. Open Settings → Native search scope… to review its '
       'roots and exclusions; changes require Apply as owner and authentication.')
SCOPE_FR=('Les autorisations de documents du chat sont distinctes : utilisez /documents '
          'pour voir les dossiers autorisés, autoriser séparément la recherche par nom '
          'et la lecture, ou retirer une autorisation. Utilisez /find pour rechercher '
          'dans ces dossiers. La recherche native utilise son propre périmètre, '
          'éventuellement plus large. Consultez Paramètres → Périmètre de recherche '
          'native pour ses dossiers et exclusions ; leur modification exige une '
          'validation du propriétaire et une authentification.')
SETTINGS=('Open Settings in the Chat header for saved conversations, action receipts, '
          'theme, voice and terminal integration. Unresolved receipts stay available for recovery. ')

def answer(text):
    from li.topics import lookup,response
    hit=lookup(text)
    if hit is not None:return response(hit)[0]
    from li.haven_help import resolve
    reply=resolve(text, conversions=False)
    if reply:
        return reply
    if len(text)>320 or '\n' in text:
        return
    s=' '.join(re.findall(r"[\w]+",text.casefold()))
    if not s or re.search(r'\b(delete|erase|bypass|disable|steal|sudo|chmod|github|execute|run|remove|uninstall)\b',s):
        return
    if s in ('open manual','open the manual','show manual','show the manual','open herizon manual'):
        return 'manual'
    if s in ('open chat settings','open chatbot settings','open herizon settings'):
        return 'settings'
    if s in ('open native search scope','open search settings','open search scope'):
        return 'scope'
    if re.search(r'\b(manual|user guide|documentation)\b',s) and (
            s in ('manual','user guide','documentation') or
            re.search(r'\b(herizon|chatbot|no manual|usr share xfce)\b',s) or
            re.fullmatch(r'(where (is|s|can i find|do i find)|find|locate|i (can t|cannot) find) (the |your )?(manual|user guide|documentation)',s)):
        if not MANUAL.is_file():
            return 'The offline manual is missing. Check the herizon-system installation. '+SETTINGS
        return 'Select Manual in the Chat header or type “open manual”. For plain text, use herizon-manual --text. Installed copy: '+str(MANUAL)
    if re.search(r'\b(search scope|search permissions|native search|indexed folders|indexing settings|folders can herizon search)\b',s):
        return SCOPE
    if (re.search(r'\b(chat|chatbot|herizon|assistant)\b',s) and
            re.search(r'\b(settings|configure|customize|modify|change|changes|permissions|preferences|customise)\b',s)):
        return SETTINGS+SCOPE
    if s in ('how do i change permissions','how do i change my permissions','herizon permissions','how do i change the settings','how do i configure you'):
        return SETTINGS+SCOPE

def handle(window,text):
    from li.haven_memory import is_memory
    from li.haven_terminal import handles
    if is_memory(text) or handles(text):return False
    from li.manual_qrag import explicit, retrieve, citation, verified, NO_MATCH
    from li.topics import lookup,response
    hit=lookup(text)
    if hit is not None:
        reply,heads=response(hit)
        window.entry.clear()
        window._append('You',text)
        window._append('Herizon',reply)
        window._render_heads(heads)
        window.state_label.setText('Local search guidance · separate scopes' if hit.get('heading') in ('scope.en','scope.fr') else 'Offline manual · Çevrimdışı kılavuz')
        return True
    game=re.search(r'\b(?:gaming|game) mode\b',text,re.I) and re.match(r'^(?:how|where|what|can i|manual:|tell me|show me)',text,re.I)
    if explicit(text) or game:
        query='Manual: Gaming mode' if game else text
        hits=retrieve(query,top_k=1)
        if game and hits and verified():
            more=retrieve('Herizon Adaptive Performance Apply settings',top_k=4,max_chars=3500)
            hits=[p for p in more if p['heading']=='Herizon Adaptive Performance'][:1]+hits
        reply='\n\n'.join(p['text']+'\nSource: '+citation(p) for p in hits) if hits and verified() else NO_MATCH
        window.entry.clear()
        window._append('You',text)
        window._append('Herizon',reply)
        window.state_label.setText('Offline manual · no settings changed')
        return True
    from li.haven_help import resolve
    if 'my name' in text.casefold() and 'your name' not in text.casefold():return False
    direct=resolve(text, conversions=False)
    result=direct or answer(text)
    if not direct and result and result not in ('scope','manual','settings'):
        hits=retrieve('chat help permissions' if 'Settings' in result else 'open manual')
        result=result+'\n\nSource: '+citation(hits[0]) if hits else NO_MATCH
    if not result:
        return False
    window.entry.clear()
    if result=='manual':
        window._open_user_manual()
    elif result=='settings':
        window._open_privacy_settings()
    elif result=='scope':
        window._open_core_search_settings()
    else:
        window._append('You',text)
        window._append('Herizon',result)
        window.state_label.setText('Local help · no settings changed')
    return True

def show_manual(parent):
    from PySide6.QtWidgets import (QDialog,QLineEdit,QTextBrowser,QVBoxLayout,
                                    QDialogButtonBox,QPushButton,QHBoxLayout)
    from PySide6.QtGui import QTextCursor,QTextDocument
    from PySide6.QtCore import Qt

    class SearchField(QLineEdit):
        def keyPressEvent(self,event):
            if event.key() in (Qt.Key.Key_Return,Qt.Key.Key_Enter):
                # A modal dialog otherwise forwards this key to its default button.
                event.accept()
                self.returnPressed.emit()
                return
            super().keyPressEvent(event)

    class OfflineGuide(QTextBrowser):
        def loadResource(self,kind,url):
            # The manual is self-contained. Never resolve remote or file assets.
            return None
    try:
        from li.manual_qrag import verified
        text=verified()
        if not text:raise ValueError('unverified guide')
    except (OSError,ValueError):
        parent.state_label.setText('Cannot read the offline guide. Check the herizon-system installation.')
        return
    dlg=QDialog(parent)
    dlg.setWindowTitle('Herizon Linux · Offline manual')
    dlg.resize(680,520)
    box=QVBoxLayout(dlg)
    from PySide6.QtWidgets import QComboBox
    from li.topics import LANGS,read
    picker=QComboBox()
    picker.setAccessibleName("Manual language / Kılavuz dili")
    picker.addItem("English · Full manual","en")
    for code,(label,title) in LANGS.items():picker.addItem(label,code)
    box.addWidget(picker)
    row=QHBoxLayout()
    field=SearchField()
    field.setPlaceholderText('Find in manual · try “search scope”')
    field.setAccessibleName('Find in manual')
    button=QPushButton('Find next')
    button.setAutoDefault(False)
    row.addWidget(field)
    row.addWidget(button)
    box.addLayout(row)
    page=OfflineGuide()
    page.setReadOnly(True)
    page.setAccessibleName('Herizon Linux manual')
    page.setOpenExternalLinks(False)
    page.setOpenLinks(False)
    page.document().setDocumentMargin(16)
    page.document().setMarkdown(text,QTextDocument.MarkdownFeature.MarkdownDialectGitHub)
    # Qt Markdown stamps literal blue on links even under a dark desktop theme.
    # The offline guide does not open links. Render their labels like normal text.
    from PySide6.QtGui import QTextCharFormat
    label=QTextCharFormat()
    label.setForeground(page.palette().text())
    label.setAnchor(False)
    label.setFontUnderline(False)
    spans=[]
    block=page.document().begin()
    while block.isValid():
        it=block.begin()
        while not it.atEnd():
            frag=it.fragment()
            if frag.isValid() and frag.charFormat().isAnchor():
                spans.append((frag.position(),frag.length()))
            it+=1
        block=block.next()
    cursor=QTextCursor(page.document())
    for start,length in spans:
        cursor.setPosition(start)
        cursor.setPosition(start+length,QTextCursor.MoveMode.KeepAnchor)
        cursor.mergeCharFormat(label)
    page.moveCursor(QTextCursor.Start)
    box.addWidget(page)
    close=QDialogButtonBox(QDialogButtonBox.Close)
    for action in close.buttons():
        action.setAutoDefault(False)
        action.setDefault(False)
    close.rejected.connect(dlg.reject)
    box.addWidget(close)
    def find():
        word=field.text().strip()
        if word and not page.find(word):
            page.moveCursor(QTextCursor.Start)
            if not page.find(word):
                dlg.setWindowTitle('No match · Herizon Linux manual')
                return
        dlg.setWindowTitle('Herizon Linux · Offline manual')
    button.clicked.connect(find)
    field.returnPressed.connect(find)
    field.textEdited.connect(lambda _:page.moveCursor(QTextCursor.Start))
    def change_language(_):
        code=picker.currentData()
        body=text if code=='en' else read('book.'+code)
        page.setLayoutDirection(Qt.LayoutDirection.RightToLeft if code=='ar' else Qt.LayoutDirection.LeftToRight)
        page.document().setMarkdown(body or 'Guide unavailable / Kılavuz doğrulanamadı')
        field.clear()
        field.setPlaceholderText('Kılavuzda ara' if code=='tr' else 'Find in manual')
        button.setText('Sonrakini bul' if code=='tr' else 'Find next')
        dlg.setWindowTitle('Herizon Linux · '+picker.currentText())
        page.moveCursor(QTextCursor.Start)
    picker.currentIndexChanged.connect(change_language)
    field.setFocus()
    try:
        dlg.exec()
    finally:
        dlg.deleteLater()
