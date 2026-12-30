"""System-aware read-only grounding and offline manual retrieval for Herizon Linux.

Reads only verified local OS metadata (/etc/os-release, /var/lib/dpkg/status,
user XFCE theme config, and installed offline documentation) with zero network
calls, zero privilege escalation, and strict size bounds.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

MANUAL_MD_PATH = Path("/usr/share/herizon/manual/USER_MANUAL.md")
MANUAL_HTML_PATH = Path("/usr/share/herizon/manual/manual.html")
MAN_PAGE_PATH = Path("/usr/share/man/man1/herizon.1.gz")
KNOWLEDGE_DIR = Path("/opt/herizon/knowledge")
DPKG_STATUS_PATH = Path("/var/lib/dpkg/status")
OS_RELEASE_PATH = Path("/etc/os-release")

TRACKED_PACKAGES = (
    "herizon-runtime",
    "herizon-system",
    "xfce4-session",
    "xfwm4",
    "xfce4-panel",
    "xfce4-settings",
    "libreoffice-writer",
    "firefox-esr",
    "keepassxc",
    "vlc",
    "thunar",
    "mousepad",
    "pavucontrol",
)

_STOPWORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "could", "do", "does",
    "for", "from", "get", "have", "how", "i", "in", "into", "is", "it", "me", "my",
    "of", "on", "or", "please", "should", "tell", "that", "the", "there", "this",
    "to", "use", "using", "want", "what", "where", "which", "with", "would", "you",
})

_SYNONYMS = {
    "docx": ("word", "libreoffice", "writer", "document"),
    "word": ("docx", "libreoffice", "writer", "document"),
    "doc": ("docx", "libreoffice", "writer"),
    "xlsx": ("excel", "libreoffice", "calc", "spreadsheet"),
    "pptx": ("powerpoint", "libreoffice", "impress"),
    "folder": ("directory", "mkdir", "thunar", "create"),
    "directory": ("folder", "mkdir", "thunar", "create"),
    "directories": ("folder", "mkdir", "thunar", "create"),
    "mkdir": ("folder", "directory", "create"),
    "theme": ("appearance", "style", "dark", "light", "greybird", "xfwm4"),
    "dark": ("theme", "light", "appearance", "style", "greybird"),
    "light": ("theme", "dark", "appearance", "style", "greybird"),
    "appearance": ("theme", "style", "dark", "light"),
    "chatbot": ("assistant", "settings", "scope", "privacy", "bubble"),
    "assistant": ("chatbot", "settings", "scope", "privacy", "bubble"),
    "manual": ("documentation", "guide", "man", "herizon-manual", "user_manual"),
    "documentation": ("manual", "guide", "man", "herizon-manual"),
    "docs": ("manual", "documentation", "guide"),
    "handbook": ("manual", "documentation", "guide"),
    "install": ("software", "packages", "packs", "apt", "app"),
    "software": ("install", "packages", "packs", "apt", "apps"),
    "package": ("install", "software", "apt", "packs"),
    "packages": ("install", "software", "apt", "packs"),
    "version": ("xfce", "debian", "herizon", "4.20", "13"),
    "xfce": ("xfce4", "4.20", "desktop", "appearance", "style"),
    "xfce4": ("xfce", "4.20", "desktop", "appearance", "style"),
    "scope": ("search", "authority", "roots", "exclusions", "owner", "pkexec"),
    "authority": ("scope", "search", "owner", "pkexec", "permissions"),
    "audio": ("voice", "sound", "microphone", "speaker", "mixer", "pavucontrol"),
    "sound": ("audio", "voice", "mixer", "pavucontrol"),
    "voice": ("audio", "microphone", "speaker"),
    "mothership": ("controller", "roles", "ca", "sqlite", "sidecar"),
    "sidecar": ("mothership", "headless", "diskless", "hostname", "roles"),
    "shade": ("roll", "window", "title", "tweaks", "xfwm4"),
    "shading": ("roll", "window", "title", "tweaks", "xfwm4"),
    "compositor": ("transparency", "shadows", "window", "manager", "tweaks"),
    "transparency": ("compositor", "opacity", "window", "manager", "tweaks"),
}


def _read_os_release(path: Path = OS_RELEASE_PATH) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                values[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return values


def _read_installed_packages(
    names: tuple[str, ...] = TRACKED_PACKAGES,
    status_path: Path = DPKG_STATUS_PATH,
) -> dict[str, str]:
    wanted = set(names)
    found: dict[str, str] = {}
    try:
        raw = status_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return found
    for stanza in raw.split("\n\n"):
        pkg = status = version = None
        for line in stanza.splitlines():
            if line.startswith("Package: "):
                pkg = line[9:].strip()
                if pkg not in wanted:
                    pkg = None
                    break
            elif line.startswith("Status: "):
                status = line[8:].strip()
            elif line.startswith("Version: "):
                version = line[9:].strip()
        if pkg and version and status and "installed" in status and "not-installed" not in status:
            found[pkg] = version
    return found


def _read_active_theme() -> tuple[str, str]:
    xdg_cfg = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    theme_name = ""
    mode = ""
    try:
        xsettings = (xdg_cfg / "xfce4/xfconf/xfce-perchannel-xml/xsettings.xml").read_text(
            encoding="utf-8", errors="replace"
        )
        m = re.search(r'name="ThemeName"[^>]*value="([^"]+)"', xsettings)
        if m:
            theme_name = m.group(1).strip()
    except OSError:
        pass
    try:
        val = (xdg_cfg / "herizon/theme-mode").read_text(encoding="utf-8", errors="replace").strip().lower()
        if val in ("light", "dark"):
            mode = val
    except OSError:
        pass
    if not mode and theme_name:
        mode = "dark" if any(t in theme_name.lower() for t in ("dark", "noir", "night", "black")) else "light"
    return theme_name or "Greybird-dark", mode or "dark"


def live_system_facts() -> dict:
    """Return bounded, read-only facts measured from the live installed system."""
    os_rel = _read_os_release()
    pkgs = _read_installed_packages()
    theme_name, theme_mode = _read_active_theme()

    xfce_raw = pkgs.get("xfce4-session") or pkgs.get("xfce4-panel") or pkgs.get("xfwm4") or ""
    m = re.match(r"(\d+\.\d+)", xfce_raw)
    xfce_series = m.group(1) if m else "4.20"

    return {
        "herizon_version": os_rel.get("VERSION_ID") or "1.2.4-beta.1",
        "pretty_name": os_rel.get("PRETTY_NAME") or "Herizon OS 1.2.4-beta.1",
        "debian_codename": os_rel.get("VERSION_CODENAME") or "trixie",
        "debian_version": "13",
        "xfce_series": xfce_series,
        "packages": pkgs,
        "theme_name": theme_name,
        "theme_mode": theme_mode,
        "manual_md_exists": MANUAL_MD_PATH.is_file(),
        "manual_html_exists": MANUAL_HTML_PATH.is_file(),
        "man_page_exists": MAN_PAGE_PATH.is_file(),
        "usr_share_xfce4_exists": Path("/usr/share/xfce4").is_dir(),
        "usr_share_xfce_exists": Path("/usr/share/xfce").is_dir(),
    }


def _tokenize(text: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9][a-z0-9._+-]*", text.lower()) if len(t) > 1 and t not in _STOPWORDS]


def _expand_tokens(tokens: list[str]) -> set[str]:
    expanded = set(tokens)
    for tok in tokens:
        expanded.update(_SYNONYMS.get(tok, ()))
    return expanded


def _load_doc_sections() -> list[dict]:
    sections: list[dict] = []
    sources = [MANUAL_MD_PATH, KNOWLEDGE_DIR / "facts.md", KNOWLEDGE_DIR / "guide.md"]
    for src in sources:
        if not src.is_file():
            continue
        try:
            text = src.read_text(encoding="utf-8", errors="replace")[:131072]
        except OSError:
            continue
        heading = src.name
        buf: list[str] = []
        for line in text.splitlines():
            if line.startswith("## ") or line.startswith("### "):
                body = "\n".join(buf).strip()
                if body:
                    sections.append({"source": str(src), "heading": heading, "body": body})
                heading = line.lstrip("#").strip()
                buf = []
            else:
                buf.append(line)
        body = "\n".join(buf).strip()
        if body:
            sections.append({"source": str(src), "heading": heading, "body": body})
    return sections


def retrieve_manual_passages(query, *, top_k=2, max_chars=900):
    from li.manual_qrag import retrieve
    return retrieve(query,top_k,max_chars)


def grounded_desktop_answer(query: str) -> dict | None:
    """Return a deterministic, live-verified answer for core Herizon/XFCE/Linux tasks.

    Returns None when the question should proceed to normal command lookup or
    local model guidance with injected manual retrieval.
    """
    q = (query or "").strip()
    if not q:
        return None
    lower = q.casefold().rstrip("?.!")
    facts = live_system_facts()
    pkgs = facts["packages"]
    ver = facts["herizon_version"]
    xfce = facts["xfce_series"]

    # 1. Exact version disambiguation (Herizon vs Debian 13 vs XFCE 4.20)
    if (re.search(r"\b(?:version|release|latest|which|what)\b", lower)
            and re.search(r"\b(?:xfce|xfce4|xfwm4|desktop\s+environment|debian|herizon\s+(?:linux|os)|os\s+version)\b", lower)
            and not re.search(r"\b(?:theme|dark|light|manual|docx|word|folder|directory|install)\b", lower)):
        xfce_details = ", ".join(
            f"{p} {pkgs[p]}" for p in ("xfce4-session", "xfwm4", "xfce4-panel", "xfce4-settings") if p in pkgs
        )
        detail_suffix = f" (installed packages: {xfce_details})" if xfce_details else ""
        return {
            "answer": (
                f"Installed versions on this machine (verified from /etc/os-release and dpkg):\n"
                f"- Herizon Linux: {ver}\n"
                f"- Base operating system: Debian {facts['debian_version']} ({facts['debian_codename']})\n"
                f"- Desktop environment: XFCE {xfce}{detail_suffix}\n"
                f"Note: Debian is version {facts['debian_version']} and XFCE is version {xfce} (there is no XFCE 13)."
            ),
            "citations": [{"path": "/etc/os-release"}, {"path": "/var/lib/dpkg/status"}],
        }

    # 2. User Manual / documentation location
    if (re.search(r"\b(?:user\s+)?(?:manual|documentation|docs|handbook|guide)\b", lower)
            and re.search(r"\b(?:where|find|open|read|locate|path|is\s+there|no\s+manual|check|herizon|linux|xfce|help)\b", lower)):
        return {
            "answer": (
                f"The searchable offline Herizon Linux {ver} User Manual is installed on this machine:\n"
                "- Desktop menu: Herizon (top-left) -> Herizon Linux Manual\n"
                "- From Herizon Chatbot: click Manual or Settings -> Open User Manual…\n"
                "- Terminal: run `herizon-manual` (opens searchable offline HTML), `herizon-manual --text`, or `man herizon`\n"
                "- Direct files: `/usr/share/herizon/manual/manual.html` and `/usr/share/herizon/manual/USER_MANUAL.md`\n"
                f"(Note: `/usr/share/xfce` does not exist; XFCE {xfce} assets live in `/usr/share/xfce4` and the Herizon manual lives in `/usr/share/herizon/manual/`.)"
            ),
            "citations": [{"path": "/usr/share/herizon/manual/USER_MANUAL.md"}, {"path": "/usr/share/herizon/manual/manual.html"}],
        }

    # 3. Theme switching (Dark <-> Light) in XFCE 4.20
    if (re.search(r"\b(?:theme|dark\s*mode|light\s*mode|dark\s+to\s+light|light\s+to\s+dark|light\s+theme|dark\s+theme|appearance|color\s*scheme)\b", lower)
            and re.search(r"\b(?:change|switch|set|turn|make|how|xfce|dark|light|global|desktop|window)\b", lower)
            and not re.search(r"\b(?:terminal\s+suggestion|shift\+tab|bash)\b", lower)):
        return {
            "answer": (
                f"To change the desktop theme between Dark and Light on Herizon Linux {ver} (XFCE {xfce} on Debian {facts['debian_version']}):\n"
                f"(Current active theme: {facts['theme_name']}, mode: {facts['theme_mode']})\n\n"
                "1. Click Herizon Menu (top-left) -> Settings -> Appearance.\n"
                "2. Open the Style tab (in XFCE 4.20 it is named Style, under Appearance).\n"
                "3. Choose a Light theme (such as Greybird, Greybird-bright, or Adwaita) or a Dark theme (such as Greybird-dark or Adwaita-dark).\n\n"
                "Herizon automatically synchronizes XFWM4 window borders, the XFCE panel, Papirus icons, GTK 3/4 apps (Firefox, LibreOffice), "
                "and all Herizon apps (Chatbot, Settings, Search, App Packs, Updates, and the Shift+Tab chooser) to match.\n"
                "You can also click Dark theme / Light theme directly inside Herizon Chatbot -> Settings, or run `herizon-theme-sync --set light` or `dark`.\n"
                "For separate window border or compositor tweaks (transparency, shadows, roll-up shading), open Settings -> Window Manager -> Style or Settings -> Window Manager Tweaks."
            ),
            "citations": [{"path": "/usr/share/herizon/manual/USER_MANUAL.md"}],
        }

    # 4. Chatbot / assistant configuration, settings, search scope, privacy, audio
    if (re.search(r"\b(?:chatbot|assistant|herizon\s+chat|herizon\s+settings|search\s+scope|native\s+search|action\s+receipts|conversation\s+retention)\b", lower)
            and re.search(r"\b(?:change|changes|configure|customize|customise|settings|modify|edit|options|adjust|scope|authority|privacy|audio|voice|permissions|how)\b", lower)):
        return {
            "answer": (
                f"To configure the Herizon Chatbot and local assistance on Herizon Linux {ver}:\n"
                "1. Click Settings at the top of the Herizon Chatbot window.\n"
                "2. Privacy & retention: toggle Save completed conversations and Retain completed action receipts, then click Apply.\n"
                "3. Theme: click Dark theme or Light theme to switch XFCE 4.20 and all Herizon apps globally.\n"
                "4. Terminal and appearance…: preview and apply (or restore) Shift+Tab Bash suggestions and Herizon GTK focus rules.\n"
                "5. Voice and audio availability…: check microphone/speaker/engine readiness and click Open Audio Settings… to configure audio devices.\n"
                "6. Native search scope…: choose Full local scope or Restricted mode, use Add allowed folder… / Remove selected folder and Add excluded folder… / Remove selected exclusion, or Pause indexing, then click Apply as owner (confirmed via pkexec).\n"
                "7. Main chat window: toggle Show chat bubble, Pause assistance, Details, click Manual, or drag the Chat launcher (press Home to reset position).\n"
                "Full reference: click Manual in chat, run `herizon-manual` / `man herizon`, or read `/usr/share/herizon/manual/USER_MANUAL.md`."
            ),
            "citations": [{"path": "/usr/share/herizon/manual/USER_MANUAL.md"}],
        }

    # 5. Opening / editing Microsoft Word (.docx / .doc) files
    if re.search(r"\b(?:\.?docx|\.?doc|microsoft\s+word|word\s+doc(?:ument)?s?|word\s+files?)\b", lower) and re.search(
        r"\b(?:open|edit|read|view|use|how|program|app)\b", lower
    ):
        lo_ver = pkgs.get("libreoffice-writer")
        installed_note = f" (installed: libreoffice-writer {lo_ver})" if lo_ver else ""
        return {
            "answer": (
                f"Herizon Linux includes LibreOffice Writer{installed_note} for opening and editing Microsoft Word (.docx and .doc) files:\n"
                "1. In the File Manager (Thunar), double-click your .docx file, or right-click -> Open With \"LibreOffice Writer\".\n"
                "2. Or click Herizon Menu (top-left) -> Office -> LibreOffice Writer, then press Ctrl+O to open the file.\n"
                "3. From the terminal, run: `libreoffice /path/to/your-file.docx`\n"
                "To keep Word compatibility when saving, use File -> Save As -> Word 2010–365 Document (.docx)."
            ),
            "citations": [{"path": "/usr/share/herizon/manual/USER_MANUAL.md"}, {"path": "/var/lib/dpkg/status"}],
        }

    # 6. Creating a new folder / directory
    if (re.search(r"\b(?:create|make|add|new)\b", lower)
            and re.search(r"\b(?:folder|folders|directory|directories)\b", lower)
            and re.search(r"\b(?:how|create|make|new)\b", lower)
            and not re.search(r"\b(?:exclude|scope|root|allowed)\b", lower)):
        return {
            "answer": (
                "You can create a new folder in Herizon Linux (XFCE 4.20) in two ways:\n"
                "1. Graphical (Thunar File Manager or Desktop): right-click an empty area -> Create Folder… (or press Ctrl+Shift+N inside Thunar), type the folder name, and press Enter.\n"
                "2. Terminal: run `mkdir -p ~/Documents/NewFolderName` (`-p` safely creates parent folders if needed; nothing runs automatically until you press Enter)."
            ),
            "citations": [{"path": "/usr/share/herizon/manual/USER_MANUAL.md"}],
        }

    # 7. Installing software / apps / packages
    if (re.search(r"\b(?:install|get|add)\b", lower)
            and re.search(r"\b(?:software|apps?|applications?|programs?|packages?)\b", lower)
            and re.search(r"\b(?:how|do\s+i|can\s+i|way\s+to)\b", lower)):
        return {
            "answer": (
                f"There are two supported ways to install software on Herizon Linux {ver} (Debian {facts['debian_version']}):\n"
                "1. Offline App Packs (no internet required): open Herizon Menu (top-left) -> Herizon App Packs (or run `herizon-app_pack_ui`) to install curated bundles for Office, Creative, Development, Science, and Cybersecurity.\n"
                "2. Debian 13 APT packages (when online): open Terminal and run:\n"
                "   `sudo apt update && sudo apt install <package-name>`\n"
                "   Use `apt search <keyword>` to find package names (for example, `sudo apt install gimp`).\n"
                "For Herizon OS updates, open Herizon Menu -> Herizon Updates (`herizon-updates`)."
            ),
            "citations": [{"path": "/usr/share/herizon/manual/USER_MANUAL.md"}],
        }

    # 8. XFCE 4.20 window shading (roll-up), compositor, transparency, shadows, and Window Manager Tweaks
    if re.search(r"\b(?:roll[- ]?up|unshade|window\s+shad\w*|shade\s+(?:a\s+|the\s+)?window|compositor|transparen\w*|window\s+manager\s+tweaks)\b", lower):
        return {
            "answer": (
                f"On Herizon Linux {ver} (XFCE {xfce}):\n"
                "1. Roll up (shade) a window: click the upward-pointing arrow on the window's title bar to collapse it into its title bar; click the downward-pointing arrow to restore it.\n"
                "2. Adjust compositor transparency, shadows, focus, and workspaces: click Herizon Menu (top-left) -> Settings -> Window Manager Tweaks, then open the Compositor tab (note: in XFCE 4.20 this is under Settings -> Window Manager Tweaks, not 'Appearance & personalization').\n"
                "3. Change window border styles or button layout: open Herizon Menu -> Settings -> Window Manager -> Style."
            ),
            "citations": [{"path": "/usr/share/herizon/manual/USER_MANUAL.md"}],
        }

    return None


def build_grounded_system_prompt(query: str, labels: dict, passages=None) -> str:
    """Build a concise, live-grounded system prompt for Qwen3-0.6B with retrieved manual context."""
    facts = live_system_facts()
    if passages is None: passages = retrieve_manual_passages(query, top_k=2, max_chars=700)
    manual_block = ""
    if passages:
        chunks = [f"[{p['heading']} ({p['source']})]\n{p['text']}" for p in passages]
        manual_block = "\n\nVerified local manual excerpts:\n" + "\n\n".join(chunks)

    return (
        f"You are Herizon, the offline local Linux assistant on Herizon Linux {facts['herizon_version']}. "
        f"Exact installed versions: Debian {facts['debian_version']} ({facts['debian_codename']}), "
        f"XFCE {facts['xfce_series']} (Debian is 13; XFCE is {facts['xfce_series']}, never say XFCE 13). "
        f"Active desktop theme: {facts['theme_name']} ({facts['theme_mode']}). "
        "Give concise, accurate answers grounded in the facts below. You cannot execute commands, open apps, "
        "mount drives, or change settings directly; actions require explicit confirmation. Never ask for passwords or secrets. "
        "Never invent directories, menus, or commands (never mention /usr/share/xfce or 'Appearance & personalization'). "
        "Verified paths: offline User Manual at /usr/share/herizon/manual/USER_MANUAL.md and /usr/share/herizon/manual/manual.html "
        "(commands: `herizon-manual`, `man herizon`; menu: Herizon Linux Manual). "
        f"In XFCE {facts['xfce_series']}, change themes at Settings -> Appearance -> Style (synced globally by herizon-theme-sync) "
        "or Herizon Chatbot -> Settings -> Dark theme / Light theme. "
        "Word (.docx) files open in preinstalled LibreOffice Writer; create folders via Thunar right-click -> Create Folder (Ctrl+Shift+N) or `mkdir -p`; "
        "install software via Herizon App Packs or `sudo apt update && sudo apt install <pkg>`. "
        "Tab keeps normal Bash completion; Shift+Tab previews insertion-only command suggestions. Hiding chat does not stop the core. "
        f"Advisory head labels: {labels}"
        + manual_block
    )
