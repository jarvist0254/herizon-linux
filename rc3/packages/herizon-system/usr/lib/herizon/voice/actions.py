"""User-session commands. Speech is never interpolated into an executable or argument."""
from datetime import datetime
from pathlib import Path
import re
import shutil
import subprocess

APPS = {
    "calculator": ("xcalc",),
    "files": ("thunar",),
    "text editor": ("mousepad",),
    "terminal": ("xfce4-terminal",),
    "settings": ("xfce4-settings-manager",),
    "sound settings": ("pavucontrol",),
    "display settings": ("xfce4-display-settings",),
    "keyboard settings": ("xfce4-keyboard-settings",),
    "mouse settings": ("xfce4-mouse-settings",),
    "power settings": ("xfce4-power-manager-settings",),
    "appearance": ("xfce4-appearance-settings",),
    "task manager": ("xfce4-taskmanager",),
    "applications": ("xfce4-appfinder",),
    "writer": ("libreoffice","--writer"),
    "spreadsheet": ("libreoffice","--calc"),
    "photos": ("ristretto",),
    "chat": ("/usr/local/bin/herizon-desktop_bubble","--restore"),
    "manual": ("/usr/local/bin/herizon-manual",),
    "welcome": ("herizon-welcome",),
    "updates": ("/usr/local/bin/herizon-updates",),
}
FOLDERS = ("downloads","documents","pictures","music","videos","desktop")
ALIASES = {"file manager":"files","volume control":"sound settings","editor":"text editor",
           "notepad":"text editor","system settings":"settings","home folder":"files"}
AUDIO = {"volume up":("set-sink-volume","up"),"volume down":("set-sink-volume","-5%"),
         "mute":("set-sink-mute","1"),"unmute":("set-sink-mute","0")}
ACTIONS = {"turn up the volume":"volume up","turn down the volume":"volume down",
           "mute sound":"mute","unmute sound":"unmute","what time is it":"time",
           "what is the time":"time","what day is it":"date","what is the date":"date",
           "how much disk space is free":"disk space","take a screenshot":"screenshot"}
SINK="@DEFAULT_SINK@"

def classify(text):
    text=" ".join(text.split()).strip()
    if not text or len(text)>300:
        return "unknown",""
    research=re.fullmatch(r"(?:research|look up|search for|find out about) (.+)",text,re.I)
    if research:
        return "research",research[1].strip()
    s=text.lower().rstrip("?.!")
    s=re.sub("^please ","",s)
    s=ACTIONS.get(s,s)
    if s in ("turn off research","turn off online research","disable research","go offline"):
        return "offline",""
    if s in AUDIO or s in ("time","date","disk space","screenshot"):
        return "local",s
    match=re.fullmatch(r"(?:open|launch|start|show) (?:the |my )?(.+)",s)
    if match:
        name=ALIASES.get(match[1],match[1])
        if name in APPS or name in FOLDERS:
            return "local",name
    return "unknown",""

def execute(name):
    if name=="time":
        return datetime.now().strftime("It is %H:%M.")
    if name=="date":
        return datetime.now().strftime("Today is %A, %B %d, %Y.")
    if name=="disk space":
        return f"{shutil.disk_usage(Path.home()).free/2**30:.1f} GiB free on your home drive."
    if name in AUDIO:
        action,value=AUDIO[name]
        if value=="up":
            result=subprocess.check_output(["/usr/bin/pactl","get-sink-volume",SINK],timeout=2,stderr=subprocess.DEVNULL,text=True)
            levels=[int(i) for i in re.findall(r"(\d+)%",result)]
            if not levels or max(levels)>=100:
                return "Volume unchanged. Check Sound Settings."
            value=f"+{min(5,100-max(levels))}%"
        subprocess.run(["/usr/bin/pactl",action,SINK,value],check=True,timeout=2,stderr=subprocess.DEVNULL)
        return {"volume up":"Volume increased.","volume down":"Volume reduced.","mute":"Muted.","unmute":"Sound on."}[name]
    if name in FOLDERS:
        from PySide6.QtCore import QStandardPaths as Paths
        location={"downloads":Paths.DownloadLocation,"desktop":Paths.DesktopLocation,
                  "music":Paths.MusicLocation,"pictures":Paths.PicturesLocation,
                  "videos":Paths.MoviesLocation,"documents":Paths.DocumentsLocation}[name]
        folder=Path(Paths.writableLocation(location))
        if not folder.is_absolute() or not folder.is_dir():
            return "Folder unavailable. Try open files."
        args=("thunar",str(folder))
    elif name=="screenshot":
        args=("xfce4-screenshooter",)
    else:
        args=APPS[name]
    exe=args[0] if args[0].startswith("/") else "/usr/bin/"+args[0]
    subprocess.Popen([exe,*args[1:]],start_new_session=True,stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    return "Opening "+name+"."

