"""Local Herizon Xfce 4.20 help only. Never launch programs or inspect user files.

The caller still applies the privacy guard. Defaults were checked against the
image's /etc/xdg/xfce4/xfconf/xfce-perchannel-xml/xfce4-keyboard-shortcuts.xml,
Thunar 4.20.2 accelerators and /usr/share/applications entries.
"""
import re
import unicodedata

_DOCS='https://docs.xfce.org/xfce/'
SOURCES={k:_DOCS+v for k,v in {
    'navigation':'thunar/the-file-manager-window',
    'files':'thunar/working-with-files-and-folders',
    'media':'thunar/using-removable-media',
    'appearance':'xfce4-settings/appearance',
    'workspaces':'xfwm4/workspaces',
    'keyboard':'xfce4-settings/keyboard',
    'mouse':'xfce4-settings/mouse',
    'display':'xfce4-settings/display',
    'desktop':'xfdesktop/preferences',
    'power':'xfce4-power-manager/preferences',
    'panel':'xfce4-panel/preferences',
    'session':'xfce4-session/preferences',
    'apps':'xfce4-appfinder/start',
    'settings':'xfce4-settings/manager',
}.items()}

SOURCES.update({
    'linux':'https://www.debian.org/releases/trixie/amd64/ch01s02.en.html',
    'pwd':'https://manpages.debian.org/trixie/coreutils/pwd.1.en.html',
    'df':'https://manpages.debian.org/trixie/coreutils/df.1.en.html',
    'uname':'https://manpages.debian.org/trixie/coreutils/uname.1.en.html',
    'free':'https://manpages.debian.org/trixie/procps/free.1.en.html',
    'logout':_DOCS+'xfce4-session/logout',
    'manual':'file:///usr/share/herizon/manual/USER_MANUAL.md',
    'sound':'https://manpages.debian.org/trixie/pavucontrol/pavucontrol.1.en.html',
    'pager':'https://manpages.debian.org/trixie/less/less.1.en.html',
    'notifications':'https://docs.xfce.org/apps/notifyd/start',
})

def _pager(original):
    """Offer a pager only for a simple local text filename, never a path or command."""
    if not (re.search(r'\b(?:view|read|page|browse|display)\b',original,re.I)
            and re.search(r'\b(?:(?:one|a) (?:screen|page)(?:ful)? at a time|page by page|screen by screen|pager)\b',original,re.I)):
        return None
    if re.search(r"[/\\$;&<>*?=~!()\[\]{}|]",original.rstrip(' ?')) or original.count('?')>1:
        return None
    filename=r"""["'“‘]?([A-Za-z0-9][A-Za-z0-9 _.-]{0,95}\.(?:txt|log|md|csv|conf|ini|rst|json|yaml|yml))["'”’]?(?=\s|[.,?]|$)"""
    match=re.search(r'\b(?:named|called)\s+'+filename,original,re.I)
    if not match:
        match=re.search(r'\b(?:read|view|display|page through|browse)\s+(?:(?:the |a )?file\s+)?(?!named\b|called\b)'+filename,original,re.I)
    if not match or len(re.findall(r'\.[A-Za-z0-9]{1,10}\b',original))!=1:
        return None
    name=match[1]
    if re.search(r'\b(?:and|or|named|called|file named|from|using|with|one page|one screen)\b',name,re.I):return None
    return 'pager',f"In that folder, use less '{name}' to read without editing. Press Space for the next screen, b to go back and q to quit."

def _guided_help(original,has):
    if has(r'guide|manual|documentation|handbook'):
        if has(r'wallpaper|desktop background|background images?|desktop appearance') and has(r'find|jump|look|search|read|section|part|where'):
            return 'manual','In the offline manual, click Find in manual, enter “Desktop Appearance” and press Enter or Find next. Try “wallpaper” or “background” for more matches.'
        if has(r'offline|no (?:internet|connection|network|wi-fi)|not connected|without (?:a |an )?(?:internet|network|connection|wi-fi)|disconnected') and has(r'install(?:ing|ation)?|programs?|software|apps?|app packs?'):
            return 'manual','Open Manual in Herizon Chat. Search for “Offline App Packs” or “Software Management” and press Enter. Section 9 covers the included packs. New downloads still need a connection.'
        return None
    if has(r'terminal|shell|command line|command prompt|console|bash|zsh|cli|commands?|one.liner|type into'):
        return None
    if has(r'monitor|screen|display') and has(r'rotat(?:e|ing|ion)|portrait|landscape|sideways|upside down') and not has(r'video|pdf|photograph|photo|camera|webcam|tablet|automatically'):
        return 'display','Open Xfce Settings Manager → Display (xfce4-display-settings). Select the affected monitor, choose Left or Right under Rotation to match its orientation, then Apply. Confirm only if the picture looks right.'
    if has(r'(?:mouse )?(?:cursor|pointer)') and has(r'bigger|larger|size|enlarge|increase|smaller|hard to see') and not has(r'text cursor|caret|typing|editor|blinking'):
        return 'mouse','Go to Xfce Settings Manager → Mouse and Touchpad → Theme (xfce4-mouse-settings). Increase Cursor Size for a larger pointer. If the size stays the same, try a different cursor theme.'
    if has(r'sound|audio|speakers?|headphones?|hdmi') and has(r'hdmi|audio output|sound output|speakers?|headphones?') and has(r'pick|select|choose|through|switch|instead|route|output device') and not has(r'microphone|input|recording|bluetooth|resolution|refresh rate|video cable|external monitor|drivers?'):
        return 'sound','Open Volume Control (pavucontrol) → Output Devices. Choose the output you want. For built-in speakers, select the internal audio device and its Speakers port instead of HDMI. For headphones, choose the Headphones port. Play a sound to test. For an app already playing, switch its output on the Playback tab too.'
    if has(r'lock(?:ing)?') and has(r'sign(?:ing)? (?:out|off)|log(?:ging)? (?:out|off)|logout|signout'):
        return 'logout','Locking keeps your session and apps running behind the lock screen. Signing out closes the session and can lose unsaved changes. Save your work first. For a short break, lock the screen with Ctrl+Alt+L.'
    if has(r'trash|recycle bin') and has(r'put .*back|recover|restor(?:e|ing)|undo|original (?:place|location|folder)|get .*back') and not has(r'empt(?:y|ied|ying)|permanent(?:ly)?|shred|lost disk|overwrit(?:ten|e)|missing from|not in'):
        return 'files','Open Trash in the Thunar sidebar. Select the item, right-click and choose Restore to return it to its original location. If that name is taken, keep both copies. This works only while the item is still in Trash.'
    if has(r'thunar|file manager|file browser') and has(r'second copy|another copy|duplicate|make a copy|copy (?:my|a|the) (?:file|document|resume|photo)') and not has(r'usb|drive|network|remote|sync|move|overwrite|permissions|multiple|automatically|link'):
        where='Documents' if has('documents') else 'the destination folder'
        return 'files',f'In Thunar, select the original and press Ctrl+C. Open {where} and press Ctrl+V. Give the copy a distinct name. If asked about a conflict, choose a different name or cancel. Do not overwrite the original. Open the copy to verify it before editing.'
    if has(r'notifications?|message previews?|incoming messages?|pop.?up alerts?|do not disturb') and has(r'shar(?:e|ing)|demo|present(?:ing|ation)?|suppress|silence|stop|mute|hide|disable|turn off|do not disturb|popping up') and not has(r'browser|phone|android|log history|clear history|permanently|delete'):
        return 'notifications','Before presenting, open Xfce Settings Manager → Notifications (xfce4-notifyd-config) and turn on Do Not Disturb. Urgent alerts may still appear. Close private windows and test the shared view. Turn Do Not Disturb off afterward.'
    return None

def _linux_basics(text):
    """Explain familiar terminal queries without claiming to observe the machine."""
    q = text.rstrip(' .?!')
    short = re.search(r'[?.,! ]+(?:(?:give|return|show|answer|reply|respond)(?: with)? )?(?:(?:only|just) (?:the |a )?command|(?:the |a )?command only)$', q)
    if short:
        # Reuse the ordinary command question parser, never pass user input to a shell.
        base=q[:short.start()].rstrip(' .?!')
        if base.count('?') or re.search(r'\b(?:only|just) (?:the )?command\b|\bcommand only\b',base):return
        fact = _linux_basics(base)
        commands={'pwd':'pwd','uname':'uname -r','free':'free -h','df':'df -h'}
        if fact and fact[0] in commands:
            return fact[0], commands[fact[0]]
        return
    q = re.sub(r'^(?:(?:please|can you|could you|would you|tell me) )+', '', q)
    q = re.sub(r'^(?:on|in|under) (?:linux|debian|herizon linux),? ', '', q)
    q = re.sub(r' (?:on|in|under|from|using) (?:my |the |a )?(?:linux|debian|herizon linux|terminal|shell|linux terminal|command line)$', '', q)
    q = q.replace("what's ", "what is ")
    kernel = r'(?:(?:the|a) )?(?:linux )?kernel'
    if re.fullmatch(rf'(?:what is|explain|describe|define) {kernel}(?: responsible for| in simple terms)?|'
                    rf'what does {kernel} do|(?:what is )?the (?:purpose|role|job) of {kernel}', q):
        return 'linux', ('The Linux kernel is the core of the operating system. It manages memory, '
                         'schedules programs on the CPU and lets them use hardware through drivers. '
                         'Herizon Linux includes the kernel, a desktop and applications.')
    if re.fullmatch(r'is (?:debian|herizon linux) (?:the same as )?linux|'
                    r'(?:what is )?the difference between (?:debian and linux|linux and debian)', q):
        return 'linux', ('Linux is the kernel. Debian is a distribution that combines it with system tools, '
                         'libraries and applications. Herizon Linux is based on Debian.')
    ask = (r'(?:(?:how (?:do|can|would|should) i|how to) '
           r'(?:check|find(?: out)?|show|print|view|display|see|list|get)|'
           r'(?:what|which) (?:linux |terminal |shell )?command '
           r'(?:prints|displays|shows|lists|reports|tells me|can i use to (?:check|show|print))) ')
    if re.fullmatch(ask + r'(?:(?:the|my) )?(?:running |current )?(?:linux )?kernel(?: version| release)?|'
                    r'(?:what|which) (?:linux )?kernel(?: version| release)? am i (?:using|running)|'
                    r'what (?:does uname -r (?:do|show|print)|is uname -r)', q):
        return 'uname', 'Use uname -r to print the release of the Linux kernel that is running now.'
    if re.fullmatch(ask + r'(?:(?:the|my) )?(?:current |present |working ){0,2}(?:folder|directory|location|path)|'
                    r'what (?:does pwd (?:do|mean|show|print|stand for)|is (?:the )?pwd(?: command)?)|'
                    r'(?:what|which) (?:folder|directory) (?:am i in|my terminal is in)|'
                    r'where am i in (?:the |my )?(?:terminal|shell)', q):
        return 'pwd', ('pwd means “print working directory”. It prints the path of the current working '
                       'directory in your shell. It does not move you to another folder.')
    if re.fullmatch(ask + r'(?:(?:the|my) )?(?:how much )?(?:free |available |remaining )?'
                    r'(?:disk space|disk usage|free space|storage(?: space| usage)?|filesystem usage)'
                    r'(?: (?:i have|is) (?:available|left|free)| left| and free space)?|'
                    r'what (?:does df(?: -h)? (?:do|mean|show|print)|is df(?: -h)?)', q):
        return 'df', ('Use df -h to check disk space. It shows used and available space on mounted '
                      'filesystems in readable units. Use df -h / to check the root filesystem.')
    if re.fullmatch(ask + r'(?:(?:the|my) )?(?:how much )?(?:free |available |remaining )?'
                    r'(?:ram|memory)(?: usage| i have| is available| is free)?|'
                    r'what (?:does free -h (?:do|mean|show|print)|is free -h)', q):
        return 'free', ('Use free -h to see RAM and swap usage. In the Mem row, available estimates '
                        'how much memory new programs could use without swapping.')


def _topic(text):
    if not isinstance(text,str) or len(text)>500 or any(ord(c)<32 for c in text):return None
    t=' '.join(unicodedata.normalize('NFKC',text).casefold().replace('’',"'").split())
    def has(pattern):return re.search(r'\b(?:'+pattern+r')\b',t) is not None
    if not t or t.startswith('/') or any(c in t for c in ('://','&&','|',chr(96))):return None
    if has(r'windows (?:10|11|explorer)|macos|finder on mac|gnome|kde|dolphin|nautilus|ubuntu|cinnamon|mate desktop|wayland|android|ios|powershell|registry|remote desktop|virtualbox|chromebook'):return None
    if has(r'passwords?|passphrase|private key|secret|tokens?|credentials?|verification code|credit card|pin code|sudo|root access|chmod|format(?:ting)?|erase|wip(?:e|ing)|repartition|factory reset|delete|only copy|backups?|back up|force|bypass|uninstall|malware|script|automate|source code|write code'):return None
    basic=_linux_basics(t)
    if basic:return basic
    if not (has(r'how|what|which|where|can i|could i|is there|do i|should i|help|shortcut|hotkey|key combination|key combo|keys? (?:to|for)|keyboard command') or t.endswith('?')):return None
    if re.match(r'^(?:please )?(?:open|launch|run|eject|change|set|install|execute|disconnect|remove|close|disable|enable|can you|could you|will you)\b',t):return None
    if has(r'did you|have you|have i|did i|already (?:removed|ejected|unmounted)|is my .* (?:safe|ejected|mounted)|is it safe (?:now|yet)|am i safe|current (?:value|setting)|what (?:is|are) my|why|doesn.t work|not working|fail(?:s|ed|ing)?|crash(?:es|ed)?|broken'):return None
    page=_pager(text.strip())
    if page:return page
    if has(r'terminal|shell|command line|command prompt|console|bash|zsh|cli|commands?|one.liner') and not has(r'(?:open|launch|start) (?:a |the )?terminal|run command dialog'):
        return None
    help_topic=_guided_help(text,has)
    if help_topic:return help_topic
    if has(r'manual|documentation|guide|handbook'):return None
    if has(r'usb|flash drive|thumb ?drive|external (?:drive|disk|ssd|hard drive)|memory (?:card|stick)|sd card|removable (?:media|drive|disk)') and has(r'eject|safely remove|remove .*safely|disconnect|unmount|unplug|safe to remove'):
        if has(r'keyboard shortcut|from (?:the )?terminal|command line|bluetooth|wifi|wi-fi|printer|headset|mouse|keyboard|webcam|camera|network|ethernet|usb cable|phone|audio interface'):return None
        return 'media','Wait for copying to finish and close files on the device. In Thunar, click the Eject icon beside the drive in the sidebar. Wait until any writing notice clears and the device disappears before unplugging it. If it is busy, close the apps using it and try again.'
    if has(r'chat(?:bot)?|herizon chat|voice|game mode|gaming mode|(?<!file )browser|firefox|chrome|libreoffice|emacs|vim|vscode|pdf|spreadsheet (?:font|size)|virtual machine|server|bios'):return None
    keys=has(r'shortcut|hotkey|keys?|keyboard|key combo|press')
    customize=has(r'assign|remap|bind|custom(?:ize)?|create|add|change|edit|set up|configure') and has(r'keyboard shortcuts?|keybindings?|hotkeys?|shortcut (?:key|for|to launch)')
    if customize:
        if has(r'thunar|file manager|within|inside|window manager'):return None
        return 'keyboard','Open Xfce Settings Manager → Keyboard → Application Shortcuts (xfce4-keyboard-settings). Choose Add, enter the command for a trusted installed app, then press the key combination you want. Check for conflicts first.'
    files=has(r'thunar|file manager|file browser')
    if files or has(r'parent (?:folder|directory)|up one (?:folder|directory)|hidden files|dotfiles'):
        if has(r'terminal|shell|command line|address bar history|history list|trash|permissions|permanently|securely|remove|rename|erase|deleting|deletion|encrypt|unlock'):return None
        if has(r'parent (?:folder|directory)|(?:go |move |navigate )?up (?:one |a |1 )?(?:folder|directory|level)|one (?:level|folder|directory) up|folder above|containing folder'):
            if has(r'move (?:a |the |my |selected )?(?:files?|items?)|copy|paste'):return None
            return 'navigation','In Thunar, press Alt+Up Arrow to open the parent folder. Alt+Left goes back through your browsing history, which may lead somewhere else.'
        if has(r'hidden (?:files|folders|items)|dotfiles|files (?:starting|beginning) with a dot'):
            return 'files','In Thunar, press Ctrl+H to toggle hidden files and folders. You can also use View → Show Hidden Files.'
        if has(r'back|previous (?:folder|directory|location)|last (?:visited )?(?:folder|directory)'):
            return 'navigation','In Thunar, Alt+Left returns to the previous location. Alt+Right goes forward. Use Alt+Up for the parent folder.'
        if has(r'forward'):return 'navigation','In Thunar, Alt+Right moves forward through the locations you visited.'
        if has(r'home (?:folder|directory)|go home'):return 'navigation','In Thunar, Alt+Home opens your home folder.'
        if has(r'location bar|address bar|type (?:in )?(?:a |the )?(?:full )?path|enter (?:a |the )?path'):
            return 'navigation','In Thunar, press Ctrl+L, type the folder path and press Enter.'
        if has(r'new folder|create (?:a )?folder|new directory'):
            return 'files','Open the destination in Thunar, press Ctrl+Shift+N, enter a folder name and press Enter.'
        if has(r'new tab|another tab'):return 'navigation','In Thunar, press Ctrl+T to open a new tab.'
        if has(r'new window|another window'):return 'navigation','In Thunar, press Ctrl+N to open a new window.'
        if has(r'file properties|folder properties|properties of'):return 'files','Select the item in Thunar and press Alt+Enter to see its properties.'
        if has(r'preferences|thunar settings'):return 'files','Open Thunar → Edit → Preferences, or launch thunar-settings.'
        if files:return None
    if has(r'terminal') and not has(r'open|launch|start'):return None
    if has(r'workspaces?|virtual desktops?'):
        if has(r'move (?:a |the |my )?(?:window|application|app)|individual monitors?|per monitor|shortcut for a specific'):return None
        if has(r'how many|number|add|more|another|extra|increase|fewer|reduce|create|count|multiple|configure|names?|settings'):
            return 'workspaces','In Xfce Settings Manager → Workspaces (xfwm4-workspace-settings), adjust Number of workspaces. Increase it to add another workspace. You can also edit the workspace names there.'
        if has(r'switch|cycle|next|previous|between|navigate'):
            return 'workspaces','By default, Ctrl+Alt+Left and Ctrl+Alt+Right switch Xfce workspaces. You can also click a workspace in the panel switcher if it is visible.'
        return None
    if has(r'font(?:s| size)?|text size|larger text|bigger text|custom dpi') and has(r'xfce|desktop|herizon|applications?|system|default|dpi'):
        if has(r'title bar|window title|panel|desktop icons?|install|download|terminal|monospace|specific app'):return None
        return 'appearance','Open Xfce Settings Manager → Appearance → Fonts (xfce4-appearance-settings). Select Default Font and choose a larger point size. Some applications use their own font settings.'
    if has(r'wallpaper|desktop background|background image') and not has(r'lock screen|login|screensaver'):
        return 'desktop','Right-click an empty part of the desktop, choose Desktop Settings → Background and select an image. The same dialog opens with xfdesktop-settings.'
    if has(r'screen resolution|display resolution|refresh rate|monitor resolution|arrange (?:my |two |the )?(?:monitors|displays)|primary monitor|display settings'):
        return 'display','Open Xfce Settings Manager → Display (xfce4-display-settings). Select the monitor, adjust its resolution, refresh rate or position, then choose Apply. Confirm only if the new layout works.'
    if has(r'keyboard layout|keyboard language|keyboard settings'):
        return 'keyboard','Open Xfce Settings Manager → Keyboard → Layout (xfce4-keyboard-settings). Turn off Use system defaults if needed, then add or select your keyboard layout.'
    if has(r'mouse settings|pointer speed|mouse speed|touchpad settings|left-handed mouse'):
        return 'mouse','Open Xfce Settings Manager → Mouse and Touchpad (xfce4-mouse-settings). Select your device first, then review its buttons and pointer acceleration options.'
    if has(r'panel preferences|panel settings|auto.?hide (?:the )?panel|panel size|move (?:the )?(?:xfce )?panel'):
        return 'panel','Right-click an empty area of the Xfce panel and choose Panel → Panel Preferences. In Display, review locking, automatic hiding and row size. Unlock the panel before dragging it by its handle.'
    if has(r'application autostart|startup (?:applications|apps|programs)|apps at login|session and startup'):
        return 'session','Open Xfce Settings Manager → Session and Startup → Application Autostart (xfce4-session-settings). Review the entries and enable only trusted launchers.'
    if has(r'power manager|power settings|display sleep|screen timeout|close (?:my |the )?laptop lid'):
        return 'power','Open Xfce Settings Manager → Power Manager (xfce4-power-manager-settings). Check System for sleep behavior and Display for screen blanking. Available controls depend on your hardware.'
    if has(r'settings manager|xfce settings|desktop settings') and has(r'open|find|launch|access|where') and not has(r'font|network|audio|sound|printer|language|wifi|wi-fi|bluetooth|driver|vpn|icons|theme'):
        return 'settings','Press Alt+F2, type xfce4-settings-manager and press Enter to open Xfce Settings Manager.'
    if keys or has(r'xfce|herizon|desktop'):
        if has(r'open (?:a |the )?terminal|launch (?:a |the )?terminal|start (?:a |the )?terminal'):
            return 'keyboard','Ctrl+Alt+T opens the default terminal on Herizon. To open Xfce Terminal specifically, press Alt+F2 and enter xfce4-terminal.'
        if has(r'lock (?:my |the )?(?:screen|desktop|session|computer)'):
            return 'keyboard','Herizon’s default lock shortcut is Ctrl+Alt+L. Check that the lock screen appears before stepping away.'
        if has(r'show (?:the )?desktop|minimize all windows'):
            return 'keyboard','Ctrl+Alt+D toggles Show Desktop in the default Herizon Xfce layout.'
        if has(r'between (?:open )?(?:windows|apps|applications)|cycle (?:through )?windows'):
            return 'keyboard','Press Alt+Tab to switch windows. Hold Alt and tap Tab to cycle, then release Alt to select a window.'
        if has(r'application finder|run dialog|run command dialog|app finder'):
            return 'apps','Alt+F3 opens the Xfce Application Finder. Alt+F2 opens its compact command prompt. Use only commands you trust.'
        if has(r'screenshot|screen shot|capture (?:a )?(?:region|window|screen)') and not has(r'video|record|scrolling|delay'):
            return 'keyboard','In the default Herizon Xfce layout, Print opens the screenshot tool, Alt+Print captures the active window and Shift+Print lets you select a region.'
    return None

def answer(text):
    """Return local guidance or None when the question needs a different route."""
    result=_topic(text)
    return result[1] if result else None

def source_url(text):
    result=_topic(text)
    return SOURCES[result[0]] if result else None
