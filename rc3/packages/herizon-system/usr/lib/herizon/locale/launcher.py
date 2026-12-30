#!/usr/bin/python3
"""Offline language and keyboard guide for the Herizon XFCE desktop."""
import os
import subprocess
import sys


# The first label is an autonym, so the selector works even on an English desktop.
CATALOG = {'en': ('English', 'Language and keyboard', 'Guide language', 'Open keyboard settings', 'Open all languages', 'Close', 'Could not open the requested application.', 'To add a Turkish keyboard, open Settings → Keyboard → Layout. Clear Use system defaults if selected. Choose Add. Select Turkish for Q or expand Turkish and choose Turkish (F). Confirm with OK. Keep your previous layout and test ç ğ ı İ ö ş ü in a text editor.\n\nKeyboard\nChoose Open keyboard settings. On the Layout tab, turn off Use system defaults if needed, add a layout and test it. A layout alone may not provide an input method for Chinese, Japanese or Korean.\n\nSystem language\nThis selector changes the guide only. During installation, choose your region and keyboard on the installer pages. Some system and application translations may require additional language packages.\n\nOn an installed system, enter locale -a in Terminal to list available locales. An administrator can set a listed system locale, for example:\nsudo update-locale LANG=en_GB.UTF-8\nSign out and sign back in. Individual applications may need their own language packs. An input method may need a separate package and configuration.\n\nThe live session may lose changes on restart. Its live account has no administrator privileges; install the system and use an administrator account to install packages.'), 'es': ('Español', 'Idioma y teclado', 'Idioma de la guía', 'Abrir ajustes del teclado', 'Abrir todos los idiomas', 'Cerrar', 'No se pudo abrir la aplicación solicitada.', 'Teclado\nAbra los ajustes del teclado. En Distribución, desactive Usar valores predeterminados del sistema si hace falta, añada una distribución y pruébela. Para chino, japonés o coreano puede necesitar además un método de entrada.\n\nIdioma del sistema\nEste selector solo cambia la guía. Durante la instalación, elija la región y el teclado en las pantallas del instalador. Algunas traducciones del sistema y de las aplicaciones requieren paquetes adicionales.\n\nEn un sistema instalado, escriba locale -a en Terminal para ver los idiomas disponibles. Una persona administradora puede elegir uno, por ejemplo:\nsudo update-locale LANG=es_ES.UTF-8\nCierre sesión y vuelva a entrar. Algunas aplicaciones y métodos de entrada requieren sus propios paquetes y ajustes.\n\nLa sesión en vivo puede perder los cambios al reiniciar. Su cuenta no tiene privilegios de administración; instale el sistema y use una cuenta administradora para instalar paquetes.'), 'fr': ('Français', 'Langue et clavier', 'Langue du guide', 'Ouvrir les paramètres du clavier', 'Ouvrir toutes les langues', 'Fermer', 'Impossible d’ouvrir l’application demandée.', 'Clavier\nOuvrez les paramètres du clavier. Dans Disposition, désactivez les valeurs système si nécessaire, ajoutez une disposition et essayez-la. Le chinois, le japonais ou le coréen peuvent aussi nécessiter une méthode de saisie.\n\nLangue du système\nCe sélecteur change uniquement le guide. Pendant l’installation, choisissez la région et le clavier dans l’installateur. Certaines traductions du système et des applications nécessitent des paquets supplémentaires.\n\nSur un système installé, saisissez locale -a dans le terminal pour voir les locales disponibles. Un administrateur peut en choisir une, par exemple :\nsudo update-locale LANG=fr_FR.UTF-8\nDéconnectez-vous et reconnectez-vous. Certaines applications et méthodes de saisie nécessitent leurs propres paquets et réglages.\n\nLa session live peut perdre les changements au redémarrage. Son compte n’a pas de droits administrateur ; installez le système et utilisez un compte administrateur pour installer des paquets.'), 'pt': ('Português', 'Idioma e teclado', 'Idioma do guia', 'Abrir configurações do teclado', 'Abrir todos os idiomas', 'Fechar', 'Não foi possível abrir o aplicativo solicitado.', 'Teclado\nAbra as configurações do teclado. Na aba Layout, desative os padrões do sistema se necessário, adicione um layout e teste-o. Para chinês, japonês ou coreano, talvez seja necessário também um método de entrada.\n\nIdioma do sistema\nEste seletor muda apenas o guia. Durante a instalação, escolha a região e o teclado nas telas do instalador. Algumas traduções do sistema e dos aplicativos exigem pacotes adicionais.\n\nEm um sistema instalado, digite locale -a no Terminal para listar as localidades disponíveis. Um administrador pode escolher uma delas, por exemplo:\nsudo update-locale LANG=pt_BR.UTF-8\nSaia e entre novamente. Alguns aplicativos e métodos de entrada exigem seus próprios pacotes e configurações.\n\nA sessão ao vivo pode perder as alterações ao reiniciar. A conta ao vivo não tem privilégios de administrador; instale o sistema e use uma conta administradora para instalar pacotes.'), 'ar': ('العربية', 'اللغة ولوحة المفاتيح', 'لغة الدليل', 'فتح إعدادات لوحة المفاتيح', 'فتح جميع اللغات', 'إغلاق', 'تعذر فتح التطبيق المطلوب.', 'لوحة المفاتيح\nافتح إعدادات لوحة المفاتيح. في تبويب التخطيط، عطّل استخدام إعدادات النظام الافتراضية عند الحاجة، وأضف تخطيطًا ثم اختبره. قد تحتاج الصينية أو اليابانية أو الكورية أيضًا إلى طريقة إدخال مستقلة.\n\nلغة النظام\nهذا الاختيار يغيّر الدليل فقط. أثناء التثبيت اختر المنطقة ولوحة المفاتيح في صفحات المثبّت. قد تتطلب بعض ترجمات النظام والتطبيقات حزم لغات إضافية.\n\nعلى نظام مثبّت، اكتب locale -a في الطرفية لعرض الإعدادات المحلية المتاحة. يمكن للمسؤول اختيار إعداد منها، مثل:\nsudo update-locale LANG=ar_EG.UTF-8\nسجّل الخروج والدخول مجددًا. قد تحتاج التطبيقات وطرق الإدخال إلى حزم وإعدادات خاصة بها.\n\nقد تفقد الجلسة الحية التغييرات عند إعادة التشغيل. لا يملك حسابها صلاحيات المسؤول؛ ثبّت النظام واستخدم حساب مسؤول لتثبيت الحزم.'), 'hi': ('हिन्दी', 'भाषा और कीबोर्ड', 'गाइड की भाषा', 'कीबोर्ड सेटिंग खोलें', 'सभी भाषाएँ खोलें', 'बंद करें', 'अनुरोधित ऐप नहीं खुल सका।', 'कीबोर्ड\nकीबोर्ड सेटिंग खोलें। Layout टैब में ज़रूरत हो तो सिस्टम डिफ़ॉल्ट बंद करें, लेआउट जोड़ें और उसे जाँचें। चीनी, जापानी या कोरियाई के लिए अलग इनपुट विधि भी आवश्यक हो सकती है।\n\nसिस्टम की भाषा\nयह विकल्प केवल गाइड की भाषा बदलता है। इंस्टॉल करते समय इंस्टॉलर में क्षेत्र और कीबोर्ड चुनें। सिस्टम और ऐप के कुछ अनुवादों के लिए अतिरिक्त भाषा पैकेज चाहिए।\n\nइंस्टॉल किए गए सिस्टम पर उपलब्ध लोकेल देखने के लिए टर्मिनल में locale -a चलाएँ। व्यवस्थापक सूची से एक लोकेल चुन सकते हैं, जैसे:\nsudo update-locale LANG=hi_IN.UTF-8\nसाइन आउट करके दोबारा साइन इन करें। कुछ ऐप और इनपुट विधियों को अलग पैकेज और सेटिंग चाहिए।\n\nलाइव सत्र में पुनः आरंभ करने पर बदलाव खो सकते हैं। लाइव खाते में व्यवस्थापक अधिकार नहीं हैं; पैकेज इंस्टॉल करने के लिए सिस्टम इंस्टॉल करें और व्यवस्थापक खाते का उपयोग करें।'), 'zh': ('简体中文', '语言与键盘', '指南语言', '打开键盘设置', '打开所有语言', '关闭', '无法打开所请求的应用。', '键盘\n打开键盘设置。在“布局”选项卡中，如有需要请关闭“使用系统默认值”，添加布局并测试。中文、日文或韩文可能还需要单独的输入法。\n\n系统语言\n此选择器只更改指南。安装时，请在安装程序页面选择地区和键盘。某些系统和应用翻译需要额外的语言包。\n\n在已安装的系统中，在终端输入 locale -a 以列出可用区域设置。管理员可以选择其中一项，例如：\nsudo update-locale LANG=zh_CN.UTF-8\n注销并重新登录。某些应用和输入法需要各自的软件包与设置。\n\n重启后，实时会话中的更改可能丢失。实时账户没有管理员权限；安装系统后使用管理员账户安装软件包。'), 'ja': ('日本語', '言語とキーボード', 'ガイドの言語', 'キーボード設定を開く', 'すべての言語を開く', '閉じる', '指定したアプリを開けませんでした。', 'キーボード\nキーボード設定を開きます。「レイアウト」タブで、必要ならシステムの既定値を無効にし、レイアウトを追加して試します。中国語・日本語・韓国語には別の入力メソッドも必要な場合があります。\n\nシステム言語\nこの選択で変わるのはガイドだけです。インストール時は、インストーラーの画面で地域とキーボードを選びます。システムやアプリの翻訳には追加の言語パックが必要な場合があります。\n\nインストール済みシステムの端末で locale -a を実行すると、利用可能なロケールを確認できます。管理者は一覧から選んで設定できます。例：\nsudo update-locale LANG=ja_JP.UTF-8\nサインアウトしてから再度サインインします。アプリや入力メソッドには個別のパッケージと設定が必要な場合があります。\n\nライブセッションの変更は再起動で失われる場合があります。ライブアカウントには管理者権限がありません。パッケージを入れるにはシステムをインストールし、管理者アカウントを使ってください。'), 'tr': ('Türkçe', 'Dil ve klavye', 'Kılavuz dili', 'Klavye ayarlarını aç', 'Tüm dilleri aç', 'Kapat', 'Uygulama açılamadı.', 'Türkçe klavye eklemek için Ayarlar → Klavye (Keyboard) → Düzen (Layout) sekmesini açın. Gerekirse “Use system defaults” seçimini kaldırın. Add düğmesine basın. Q için Turkish seçin. F için Turkish satırını genişletip Turkish (F) seçin. OK ile onaylayın. Mevcut düzeni silmeyin. Bir metin düzenleyicide ç ğ ı İ ö ş ü yazmayı deneyin.\n\nCanlı oturumdaki değişiklikler yeniden başlatınca kaybolabilir. Kurulumdan önce dosyalarınızı yedekleyin. Bu seçim yalnızca kılavuzun dilini değiştirir.'), 'de': ('Deutsch', 'Sprache und Tastatur', 'Sprache der Anleitung', 'Tastatureinstellungen öffnen', 'Alle Sprachen', 'Schließen', 'Öffnen fehlgeschlagen.', 'Unter Keyboard → Layout bei Bedarf Use system defaults deaktivieren. Mit Add ein Layout ergänzen und vor dem Entfernen des alten testen.\n\nLive-Änderungen können beim Neustart verloren gehen. Vor der Installation Daten sichern. Die Auswahl ändert nur die Sprache der Anleitung.'), 'it': ('Italiano', 'Lingua e tastiera', 'Lingua della guida', 'Apri impostazioni tastiera', 'Tutte le lingue', 'Chiudi', 'Apertura non riuscita.', 'In Keyboard → Layout disattiva Use system defaults se necessario. Aggiungi una disposizione con Add e provala prima di rimuovere quella attuale.\n\nLa sessione live può perdere le modifiche al riavvio. Salva i dati prima di installare. La scelta cambia solo la lingua della guida.'), 'ru': ('Русский', 'Язык и клавиатура', 'Язык справки', 'Открыть настройки клавиатуры', 'Все языки', 'Закрыть', 'Не удалось открыть приложение.', 'В Keyboard → Layout при необходимости отключите Use system defaults. Нажмите Add и проверьте новую раскладку, сохранив прежнюю.\n\nПосле перезагрузки изменения в пробном сеансе могут исчезнуть. Перед установкой сделайте резервную копию. Меняется только язык справки.'), 'ko': ('한국어', '언어 및 키보드', '안내 언어', '키보드 설정 열기', '모든 언어', '닫기', '앱을 열 수 없습니다.', 'Keyboard → Layout에서 필요하면 Use system defaults를 끄세요. Add로 배열을 추가하고 기존 배열을 유지한 채 테스트하세요. 한글 입력기가 별도로 필요할 수 있습니다.\n\n라이브 환경에서 변경한 내용은 재시작하면 사라질 수 있습니다. 설치 전에 백업하세요. 이 선택은 안내 언어만 바꿉니다.'), 'id': ('Bahasa Indonesia', 'Bahasa dan papan ketik', 'Bahasa panduan', 'Buka pengaturan papan ketik', 'Semua bahasa', 'Tutup', 'Aplikasi tidak dapat dibuka.', 'Di Keyboard → Layout, matikan Use system defaults bila perlu. Gunakan Add dan uji tata letak baru sebelum menghapus yang lama.\n\nPerubahan sesi live bisa hilang setelah mulai ulang. Cadangkan data sebelum memasang. Pilihan ini hanya mengubah bahasa panduan.'), 'nl': ('Nederlands', 'Taal en toetsenbord', 'Taal van de gids', 'Toetsenbordinstellingen openen', 'Alle talen', 'Sluiten', 'Openen mislukt.', 'Ga naar Keyboard → Layout. Schakel zo nodig Use system defaults uit. Voeg met Add een indeling toe en test deze voordat u de oude verwijdert.\n\nMaak voor installatie een reservekopie. Wijzigingen in de livesessie kunnen na een herstart verdwijnen. Dit verandert alleen de taal van de gids.'), 'pl': ('Polski', 'Język i klawiatura', 'Język poradnika', 'Otwórz ustawienia klawiatury', 'Wszystkie języki', 'Zamknij', 'Nie można otworzyć aplikacji.', 'W Keyboard → Layout w razie potrzeby wyłącz Use system defaults. Dodaj układ przez Add i sprawdź go przed usunięciem poprzedniego.\n\nPrzed instalacją wykonaj kopię zapasową. Zmiany w sesji live mogą zniknąć po ponownym uruchomieniu. Wybór dotyczy tylko języka poradnika.'), 'uk': ('Українська', 'Мова й клавіатура', 'Мова посібника', 'Відкрити параметри клавіатури', 'Усі мови', 'Закрити', 'Не вдалося відкрити програму.', 'У Keyboard → Layout за потреби вимкніть Use system defaults. Натисніть Add і перевірте нову розкладку, зберігши попередню.\n\nПеред встановленням створіть резервну копію. Зміни в пробному сеансі можуть зникнути після перезапуску. Вибір змінює лише мову посібника.'), 'vi': ('Tiếng Việt', 'Ngôn ngữ và bàn phím', 'Ngôn ngữ hướng dẫn', 'Mở cài đặt bàn phím', 'Tất cả ngôn ngữ', 'Đóng', 'Không mở được ứng dụng.', 'Trong Keyboard → Layout, bỏ chọn Use system defaults nếu cần. Chọn Add để thêm bố cục mới và thử trước khi xóa bố cục cũ. Có thể cần bộ gõ tiếng Việt.\n\nSao lưu dữ liệu trước khi cài đặt. Các thay đổi trong phiên dùng thử có thể mất khi khởi động lại. Lựa chọn này chỉ đổi ngôn ngữ hướng dẫn.'), 'bn': ('বাংলা', 'ভাষা ও কিবোর্ড', 'নির্দেশিকার ভাষা', 'কিবোর্ড সেটিংস খুলুন', 'সব ভাষা', 'বন্ধ করুন', 'অ্যাপ খোলা যায়নি।', 'Keyboard → Layout খুলুন। প্রয়োজনে Use system defaults বন্ধ করুন। Add দিয়ে নতুন বিন্যাস যোগ করুন এবং পুরোনোটি সরানোর আগে পরীক্ষা করুন। বাংলা লেখার জন্য আলাদা ইনপুট পদ্ধতি লাগতে পারে।\n\nইনস্টল করার আগে ফাইলের ব্যাকআপ রাখুন। পুনরায় চালু করলে লাইভ সেশনের পরিবর্তন হারিয়ে যেতে পারে। এই নির্বাচন শুধু নির্দেশিকার ভাষা বদলায়।')}

def language_from_environment(env):
    for variable in ("LC_ALL", "LC_MESSAGES", "LANGUAGE", "LANG"):
        value = env.get(variable, "").split(":", 1)[0]
        code = value.split(".", 1)[0].split("_", 1)[0].split("-", 1)[0].lower()
        if code in CATALOG:
            return code
    return "en"


def main():
    if sys.argv[1:] == ["--self-test"]:
        assert len(CATALOG) == 19 and all(len(row) == 8 and all(row) for row in CATALOG.values())
        assert language_from_environment({"LANG": "pt_BR.UTF-8"}) == "pt"
        print("locale guide catalog OK")
        return 0

    import gi
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk, Gdk, Gio, GLib

    window = Gtk.Window(title=CATALOG["en"][1])
    display = Gdk.Display.get_default()
    monitor = display.get_primary_monitor() or display.get_monitor(0)
    area = monitor.get_workarea()
    window.set_default_size(min(760, area.width), min(620, area.height))
    window.connect("key-press-event", lambda w, e: (w.close() or True) if e.keyval == Gdk.KEY_Escape else False)
    window.set_border_width(16)
    window.connect("destroy", Gtk.main_quit)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    window.add(box)
    picker_label = Gtk.Label()
    picker_label.set_xalign(0)
    box.pack_start(picker_label, False, False, 0)
    picker = Gtk.ComboBoxText()
    for code, row in CATALOG.items():
        picker.append(code, row[0])
    picker_label.set_mnemonic_widget(picker)
    box.pack_start(picker, False, False, 0)
    scroll = Gtk.ScrolledWindow()
    scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
    text = Gtk.TextView()
    text.set_editable(False)
    text.set_accepts_tab(False)
    text.set_cursor_visible(True)
    text.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
    text.set_left_margin(12)
    text.set_right_margin(12)
    text.set_top_margin(12)
    text.set_bottom_margin(12)
    scroll.add(text)
    box.pack_start(scroll, True, True, 0)
    actions = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    box.pack_start(actions, False, False, 0)
    keyboard, guide, close = (Gtk.Button() for _ in range(3))
    for button in (keyboard, guide, close):
        actions.pack_start(button, False, False, 0)

    def current():
        return CATALOG.get(picker.get_active_id(), CATALOG["en"])

    def refresh(*_args):
        code = picker.get_active_id() or "en"
        row = current()
        window.set_title(row[1])
        picker_label.set_text(row[2])
        picker.get_accessible().set_name(row[2])
        text.get_buffer().set_text(row[7])
        text.set_direction(Gtk.TextDirection.RTL if code == "ar" else Gtk.TextDirection.LTR)
        keyboard.set_label(row[3])
        guide.set_label(row[4])
        close.set_label(row[5])

    def launch(argv):
        try:
            if argv[0] == "/usr/bin/gio":
                if not os.path.isfile("/usr/share/herizon/locale-guide.html"):
                    raise FileNotFoundError("locale-guide.html")
                Gtk.show_uri_on_window(window, argv[-1], Gdk.CURRENT_TIME)
            else:
                Gio.Subprocess.new(argv, Gio.SubprocessFlags.NONE)
        except (OSError, GLib.Error) as exc:
            dialog = Gtk.MessageDialog(transient_for=window, modal=True,
                message_type=Gtk.MessageType.ERROR, buttons=Gtk.ButtonsType.CLOSE,
                text=current()[6])
            dialog.format_secondary_text(str(exc))
            dialog.run()
            dialog.destroy()

    keyboard.connect("clicked", lambda *_: launch(["/usr/bin/xfce4-keyboard-settings"]))
    guide.connect("clicked", lambda *_: launch(["/usr/bin/gio", "open", "file:///usr/share/herizon/locale-guide.html"]))
    close.connect("clicked", lambda *_: window.close())
    picker.connect("changed", refresh)
    picker.set_active_id(language_from_environment(os.environ))
    window.show_all()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
