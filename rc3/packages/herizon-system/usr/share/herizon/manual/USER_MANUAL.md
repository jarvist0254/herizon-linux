# Herizon Linux by JE Horizon 1.2.4.1-rc.3 — User Manual

**Version:** `1.2.4.1-rc.3` (RC3)  
**Base Operating System:** Debian 13 (Trixie), 64-bit x86 (`amd64`)  
**Desktop Environment:** XFCE 4.20  
**Local AI:** CPU-only, fully offline (no GPU or cloud account required)  
**Project Home:** https://jehorizon.com/herizon-linux/  
**Source & Issue Tracker:** https://github.com/jarvist0254/herizon-linux  

---

## Table of Contents

1. [Welcome & Accessing This Manual](#1-welcome--accessing-this-manual)
2. [First-Time Linux Quick Start (Word Docs, Folders, Installing Software)](#2-first-time-linux-quick-start-word-docs-folders-installing-software)
3. [Desktop Tour & Included Applications](#3-desktop-tour--included-applications)
4. [Changing Themes & Desktop Appearance (Light / Dark)](#4-changing-themes--desktop-appearance-light--dark)
5. [Using & Customizing the Herizon Chatbot](#5-using--customizing-the-herizon-chatbot)
6. [Privacy, Permissions & Action Receipts](#6-privacy-permissions--action-receipts)
7. [System-Wide Native Search & Owner Scope](#7-system-wide-native-search--owner-scope)
8. [Smart Terminal Suggestions (`Shift+Tab`)](#8-smart-terminal-suggestions-shifttab)
9. [Software Management, Offline App Packs & Signed Updates](#9-software-management-offline-app-packs--signed-updates)
10. [Diagnostics & Command-Line Reference (`herizon` CLI)](#10-diagnostics--command-line-reference-herizon-cli)
11. [Installation & System Roles (Desktop, Mothership, Sidecar)](#11-installation--system-roles-desktop-mothership-sidecar)
12. [Troubleshooting & Virtual Machine Tips](#12-troubleshooting--virtual-machine-tips)

---

## 1. Welcome & Accessing This Manual

Herizon Linux `1.2.4.1-rc.3` is built on **Debian 13 (Trixie)** with the **XFCE 4.20** desktop environment and a private, on-device AI assistant built into the desktop, native file search, and Bash terminal.

- **Version facts (never confuse these):**
  - **Herizon Linux:** `1.2.4.1-rc.3`
  - **Debian base:** `Debian 13 (Trixie)`
  - **Desktop environment:** `XFCE 4.20` (`xfce4-session`, `xfwm4`, `xfce4-panel`, `xfce4-settings` 4.20)
- **100% local & offline:** Runs on your CPU using `Qwen3-0.6B` (Q8_0) plus lightweight local advisory heads. No GPU, cloud account, or internet connection is required.
- **Explicit user control:** The assistant cannot silently run shell commands, open arbitrary files, or alter system settings. Every action requires explicit review, and owner-level changes require your password through the Linux policy agent (`pkexec`).

### Where to Open This Manual Anytime

- **Desktop Menu:** Click **Herizon** (top-left) → **Herizon Linux Manual**
- **From Herizon Chatbot:** Click **Manual** (or **Settings → Open User Manual…**)
- **Terminal (searchable HTML in browser):** Run `herizon-manual`
- **Terminal (text / man page):** Run `herizon-manual --text` or `man herizon`
- **Direct files on disk:**
  - Searchable offline HTML: `/usr/share/doc/herizon/manual.html`
  - Plain Markdown: `/usr/share/doc/herizon/USER_MANUAL.md`
  - Native AI architecture contract: `/usr/share/doc/herizon-core/NATIVE_OS_AI_CONTRACT.md`

---

## 2. First-Time Linux Quick Start (Word Docs, Folders, Installing Software)

New to Linux? Here are the three most common everyday tasks:

### How to Open or Edit a Microsoft Word (`.docx` / `.doc`) File

Herizon Linux includes **LibreOffice Writer** preinstalled (alongside LibreOffice Calc for `.xlsx` spreadsheets and Impress for `.pptx` presentations):

1. **From the File Manager (Thunar):** Double-click any `.docx` or `.doc` file to open it directly in **LibreOffice Writer** (or right-click → **Open With "LibreOffice Writer"**).
2. **From the Desktop Menu:** Click **Herizon (top-left) → Office → LibreOffice Writer**, then choose **File → Open** (`Ctrl+O`).
3. **From the Terminal:** Run `libreoffice /path/to/document.docx`.
4. To save back in Microsoft Word format, use **File → Save As** and choose **Word 2010–365 Document (`.docx`)**.

### How to Create a New Folder (Directory)

1. **In the File Manager (Thunar):** Open the location where you want the folder, then press **`Ctrl+Shift+N`** (or right-click an empty area → **Create Folder…**), enter a name, and press **Enter**.
2. **On the Desktop:** Right-click an empty spot on the wallpaper → **Create Folder…**.
3. **In the Terminal:** Run:
   ```bash
   mkdir -p ~/Documents/MyNewFolder
   ```
   (`-p` safely creates parent folders if needed and does not fail if the folder already exists.)

### How to Install Software and Applications

1. **Offline Expansion Packs (works without internet):** Click **Herizon (top-left) → Herizon App Packs** (or run `herizon-app_pack_ui`) to install curated offline packs for **Office**, **Creative**, **Development**, **Science**, and **Cybersecurity**.
2. **Standard Debian 13 Packages (when online):** Open Terminal and use `apt`:
   ```bash
   sudo apt update
   apt search <keyword>
   sudo apt install <package-name>
   ```
   For example, `sudo apt install gimp` installs GIMP.

---

## 3. Desktop Tour & Included Applications

Herizon Linux runs **XFCE 4.20** configured for speed and clarity:

- **Top panel:** **Herizon** main menu (top-left), open window list, notification area, clock, and session controls.
- **Bottom dock:** Quick launchers for frequent apps.
- **Floating Chat launcher:** Movable **Chat** button in the bottom-right corner. Drag it with the mouse, or focus it and press **Arrow keys** (`Shift+Arrow` for larger steps) and **Home** to reset it to the default corner.
- **Roll-up windows (window shading):** Click the upward-pointing arrow on any window's title bar to roll the window up into its title bar; click the downward arrow to restore it.
- **Included apps:** Firefox ESR, LibreOffice (Writer, Calc, Impress), KeePassXC, VLC, Thunar File Manager, XFCE Terminal, Mousepad text editor, and standard Debian desktop utilities.

---

## 4. Changing Themes & Desktop Appearance (Light / Dark)

Herizon Linux defaults to a dark theme (`Greybird-dark` with `Papirus-Dark` icons) and synchronizes theme changes globally across XFCE 4.20 and all Herizon applications.

### Switch Globally via XFCE 4.20 Settings

1. Click **Herizon (top-left) → Settings → Appearance**.
2. Open the **Style** tab.
3. Pick a **Light** theme (such as **Greybird**, **Greybird-bright**, or **Adwaita**) or a **Dark** theme (such as **Greybird-dark** or **Adwaita-dark**).

`herizon-theme-sync` automatically keeps the entire desktop consistent:

- **XFWM4 window borders & titlebars** switch to match (`Greybird` / `Greybird-dark`).
- **XFCE 4.20 panel & dock** dark-mode state (`/panels/dark-mode`) switches to match.
- **Icons** switch between `Papirus-Light` and `Papirus-Dark` when using the Papirus icon set.
- **GTK 3 and GTK 4 preference (`gtk-application-prefer-dark-theme`)** updates so apps like Firefox and LibreOffice match.
- **All Herizon native apps** (Chatbot, Settings, Search, App Packs, Updates, Sidecar Control, and the `Shift+Tab` chooser) live-switch between Light and Dark themes automatically.

### Quick Switch & Advanced Customization

- **One-click switch from Chatbot:** Open **Herizon Chatbot → Settings** and click **Dark theme** or **Light theme**.
- **Command line:** Run `herizon-theme-sync --set light` or `herizon-theme-sync --set dark`.
- **Window borders & compositor effects:** Open **Settings → Window Manager → Style** (independent window border themes) or **Settings → Window Manager Tweaks** (transparency, shadows, focus, and window shading).

---

## 5. Using & Customizing the Herizon Chatbot

Open the assistant via the floating **Chat** button or **Herizon Menu → Herizon Chatbot**.

| Control | What It Does |
|---|---|
| **Settings** | Opens Herizon Settings (conversation retention, action receipts, global Dark/Light theme, terminal & appearance integration, voice/audio availability & mixer, native search scope, and User Manual). |
| **Manual** | Opens this searchable offline User Manual immediately. |
| **Details** | Shows or hides local advisory head labels beneath the status banner. |
| **Hide window** | Minimizes the chat panel while keeping local assistance and `Shift+Tab` suggestions active. |
| **Show chat bubble** | Shows or hides the floating **Chat** launcher independently from the assistance service. |
| **Pause assistance** | Immediately pauses local inference and cancels any in-flight request until unchecked. |
| **Sidecar control** | Opens the multi-machine Sidecar fleet monitor. |

### Inside **Herizon Settings**

1. **Save completed conversations** *(default: on)*: Saves chat history in `~/.local/state/herizon`. Uncheck and click **Apply** to stop saving and clear the displayed transcript.
2. **Retain completed action receipts** *(default: on)*: Keeps local audit records of completed actions. Unresolved receipts are always kept for safe recovery.
3. **Dark theme / Light theme:** Globally switches XFCE 4.20 and all Herizon apps between Dark and Light modes.
4. **Terminal and appearance…:** Preview and apply or restore `Shift+Tab` Bash suggestions and Herizon GTK focus/menu rules for your user account.
5. **Voice and audio availability…:** Read-only check of microphone, speaker, local speech recognition, and speech output readiness, plus **Open Audio Settings…** to adjust system audio devices and volume.
6. **Native search scope…:** Switch between **Full** and **Restricted** modes, add or remove allowed root folders and exclusions, or pause indexing, then click **Apply as owner** (`pkexec`).
7. **Open User Manual…:** Opens this searchable offline manual.

---

## 6. Privacy, Permissions & Action Receipts

- **Zero cloud telemetry:** All chat inference, search indexing, and terminal suggestions happen locally on your CPU. No prompts or file contents leave your computer.
- **Explicit separation of powers:**
  - The AI model never receives root privileges or direct shell execution authority.
  - Opening a local file from search re-verifies the file's current size, modification time, and SHA-256 hash on disk first.
  - System-wide search scope changes are sent as a single typed policy change to `/usr/lib/herizon/herizon-core-settings-helper` only after you authenticate with your administrator password via `pkexec`.
- **Pause vs. Hide:** Hiding the chat window only hides the UI. Checking **Pause assistance** terminates local model workers immediately while leaving standard Linux apps unaffected.

---

## 7. System-Wide Native Search & Owner Scope

One shared native search service (`herizon-core`) powers **Herizon Search**, the desktop, the terminal, and the Herizon Chatbot.

### Customizing Search Authority & Scope

1. Open **Herizon Chatbot → Settings → Native search scope…** (or **Herizon Search → Native search settings…**).
2. Select a mode:
   - **Search this computer (Full):** Indexes locally mounted filesystems under the default owner policy.
   - **Restricted: only these owner-named roots:** Indexes **only** the directories listed in **Roots**. Use **Add allowed folder…** and **Remove selected folder** to manage allowed roots.
3. Manage **Exclusions:** Click **Add excluded folder…** to exclude private folders, or select an entry and click **Remove selected exclusion**.
4. Optionally toggle **Pause indexing**.
5. Click **Apply as owner** and authenticate with the policy agent (`pkexec`). Canceling the prompt leaves the live policy completely unchanged.

---

## 8. Smart Terminal Suggestions (`Shift+Tab`)

In any interactive Bash terminal:

1. Type part of a command (for example, `find` or `journalctl`).
2. Press **Shift+Tab** to open the Herizon suggestion chooser with plain-language explanations grounded in commands installed on your system.
3. Select a suggestion and click **Insert selected text**. **Nothing runs until you press Enter.**
4. Standard **Tab** completion works unchanged.

Enable or restore Bash integration anytime in **Herizon Chatbot → Settings → Terminal and appearance…**.

---

## 9. Software Management, Offline App Packs & Signed Updates

- **Offline App Packs (`herizon-app_pack_ui`):** Install offline software suites for **Office**, **Creative**, **Development** (includes pinned `uv` and `Ruff`), **Science**, and **Cybersecurity** (includes pinned `Nuclei` and `Trivy`).
- **Debian 13 APT (`apt`):** Standard Debian 13 repositories work normally when online (`sudo apt update && sudo apt install <package>`).
- **Herizon Updates (`herizon-updates`):** Signed, pinned Herizon APT updates verified with `/usr/share/keyrings/herizon-archive-keyring.asc`.

---

## 10. Diagnostics & Command-Line Reference (`herizon` CLI)

```bash
herizon status                           # OS version, release track, and local model status
herizon --json status                    # Machine-readable JSON status
herizon ask "What version of Xfce?"      # Ask the local assistant from the terminal
herizon intent inspect system            # Preview a read-only system inspection
herizon intent --execute inspect system  # Execute verified read-only system inspection
herizon test                             # Run the 11-check local runtime self-test
herizon-manual                           # Open the searchable offline User Manual
herizon-manual --text                    # Read the manual in the terminal
man herizon                              # View the Unix manual page
herizon-theme-sync --set light|dark      # Switch XFCE + Herizon theme globally
systemctl --failed                       # Check for any failed system services
systemctl --user status herizon-assistance.service  # Check user assistance core
```

### Important Paths

- User preferences, history & receipts: `~/.local/state/herizon/`
- Native search default policy: `/etc/herizon-core/policy.default.json`
- Release identity: `/etc/os-release` and `/opt/herizon/runtime-version.json`
- Installed system role: `/etc/herizon/install-role` (`desktop`, `mothership`, or `sidecar`)
- Offline User Manual: `/usr/share/doc/herizon/manual.html` and `/usr/share/doc/herizon/USER_MANUAL.md`
- Native AI contract: `/usr/share/doc/herizon-core/NATIVE_OS_AI_CONTRACT.md`

---

## 11. Installation & System Roles (Desktop, Mothership, Sidecar)

Mothership starts on loopback. Before connecting a remote node, configure the trusted network and enroll that node. Sidecar needs a valid agent profile. The fleet view uses /etc/herizon-sidecar/control-center.json. Check with sidecar-mode-control status. To leave Sidecar, sign in at the console, run sudo sidecar-mode-control disable and reboot. This restores the previous role.

Boot the Herizon Linux ISO/USB and launch **Install Herizon** from the desktop menu to choose a system role before Calamares starts:

1. **Desktop *(default)*:** Full graphical XFCE 4.20 workstation. Live autologin and live passwordless sudo/polkit rules are automatically removed during installation.
2. **Mothership:** Installs and enables `herizon-mothership-provision.service` and `herizon-mothership.service`. On first boot, it generates a local EC P-256 certificate authority, separates controller (`/etc/herizon/mothership/controller.json`) and operator (`/var/lib/herizon-mothership-operator/operator.json`) credentials, and initializes the persistent SQLite job ledger (`/var/lib/herizon-mothership/controller.sqlite3`).
3. **Sidecar:** Headless role for diskless or managed multi-machine nodes with unique automatic hostnames (`herizon-<id>`). Restore the graphical desktop on an installed Sidecar anytime with:
   ```bash
   sudo sidecar-mode-control disable
   ```

---

## 12. Troubleshooting & Virtual Machine Tips

- **Assistant says paused or unavailable:** Uncheck **Pause assistance** or click **Retry**. Check `systemctl --user status herizon-assistance.service` inside your graphical session.
- **Reset floating Chat button position:** Focus the Chat launcher and press **Home**.
- **Oracle VirtualBox on Windows Hyper-V hosts:** Herizon Linux `1.2.4.1-rc.3` automatically includes `no_timer_check` in BIOS/UEFI live menus and installed GRUB (`/etc/default/grub.d/91-herizon-vm-timer.cfg`) to prevent legacy PIT/IO-APIC timer panics on 1-vCPU and UEFI VirtualBox guests. Recommended settings: **2 CPU cores**, **4–8 GB RAM**, **VMSVGA** (128 MB VRAM), **Paravirtualization: Hyper-V**, **HPET: On**.
- **Verify release downloads:**
  ```bash
  sha256sum -c SHA256SUMS --ignore-missing
  gpg --import herizon-release-key.asc
  gpg --verify SHA256SUMS.asc SHA256SUMS
  ```
- **Report issues:** https://github.com/jarvist0254/herizon-linux/issues


## Choose a NOCA operation

In Chat, open Audio controls and select Choose NOCA operation… to work without a microphone. In an interactive terminal chat, enter :picker. Choose an operation and check the draft before sending it. Cancel leaves the draft empty. The optional controller is distributed separately. The test fills three sample fields in an isolated window. If it is unavailable, continue manually.

For spoken review, use NOCA voice review in Chat or :noca in herizon --voice. Try a short phrase such as “show status” or “list capabilities”. Review accepts only a complete supported phrase. The recognizer can miss “not” and the name NOCA. Check both the transcript and the displayed action. If either is wrong, discard the recording and use the manual picker. Speech alone cannot submit a command.

## Herizon Voice

Open Herizon Voice from Welcome or Chat. Select Listen, say “open calculator”, then select Finish. Speech recognition runs locally. For a fact lookup, say “research planet Mars”, enable Online research, review the text and select Search online. Switch research off to stop a lookup. This switch only affects Herizon Voice.


## Software and updates

In Chat or Voice, ask “search GitHub for GitHub CLI” or “install cli/cli from GitHub”. Enable requests in GitHub software, review the owner and choose a release file. Downloads require a SHA-256 supplied by GitHub and a folder that supports hard links. Only compatible Debian packages can be installed. A package can run scripts as administrator. Verify the publisher before continuing. Say “update Debian” to open Updates. Debian packages checks the signed Debian 13, security and point update repositories. Review the terminal plan before confirming. Herizon updates use the separate signed Herizon channel. Other third-party software follows its own update policy.


## Cybersecurity and system administration

Ask “What is red teaming?”, “How do I check local listening ports?” or “How can I review failed SSH logins?” Herizon explains the commands. It does not run these checks for you. Local journal visibility depends on your permissions. A listening socket alone does not establish network exposure. Keep credentials, tokens and personal logs out of chat. For hands-on exercises, work in an isolated lab with authorized systems.

## What Herizon can and cannot do

Herizon Chat uses the local Qwen3 0.6B model. Try a short question about the desktop, a calculation, a checklist or a note. Type “Manual:” before a question to search the installed guide. Herizon may make mistakes. It can misunderstand long instructions, invent facts or miss details. Check important answers against the manual or another trusted source. Read scripts before running them. A draft is not proof that a task was completed. Local chat does not check the live internet. Use online research separately when you need current information.

## Everyday questions

Try “What is 15% of 85?” or “Convert 32 F to C”. Chat can also sort lists, shift a clock time, draft a short invitation or turn a list into a checklist. Local reference answers cover selected topics. For a fact you need to verify, use online research and read the source. A reply alone does not mean Chat sent a message, installed software or changed a setting.

## Planning with /goal

If a generated plan repeats itself or drifts off topic, Herizon may offer a labeled built-in planning guide with milestones and checks. It is a starting point. Read it and supply missing details before acting. Sensitive or unsupported requests can pause without an output file.

## Saved memories

Type “Remember that my project is Cedar” to save a detail for future chats. Ask “What is my project?” or “Show memories”. Repeat the save command to replace the value. “Forget my project” removes one detail. “Forget all saved memories” clears these facts and working context. New chat keeps saved memories. Facts are stored as readable text in the account’s private state folder, normally ~/.local/state/herizon/haven-memory/facts.json. They are separate from chat history. Avoid saving sensitive details. Anyone with access to your account can read this file.

## Draft a script with /goal

In Chat, try “/goal create a Python file inventory with duplicate detection”, “/goal summarize a CSV in Markdown” or “/goal write a Bash system health report”. These reports use built-in templates. Other goals can use local model drafts. Type “/goal list” to find a goal ID, then use “/goal status ID”, “/goal cancel ID” or “/goal resume ID”. Drafts stay under ~/.local/state/herizon/goals. A syntax check cannot verify what a script will do. Read the file before running it. Herizon does not run these scripts for you.

## Conversions without internet access

Ask “How many hours in a day?” and then “In minutes?” for the same duration. A standard day has 24 hours or 1,440 minutes. Specify a common year or a leap year for calendar conversions. You can also convert lengths and weights, or ask “What is 7 times 8?”

## Conversation memory and privacy

Chat uses a 4,096-token working window that includes instructions and reply space. It keeps up to ten recent exchanges in memory. Older messages drop out as space runs low. Try “My project is Cedar”, “Actually, my project is Indigo”, then “What is my project?” Short details such as a name, project or deadline can stay in this chat after older exchanges drop out. Type “new chat” to clear working context. Pausing assistance also clears it. Saved history is controlled separately in Settings. Do not share passwords or private information. Online research includes checks for common secrets but cannot detect everything. Review the text before sending.

## Meet Herizon Chat

Herizon Chat is the local AI assistant in Herizon Linux by JE Horizon. JE Horizon LLC, founded by Thomas D. Jarvis, integrated the Qwen3 0.6B Q8_0 model from the Qwen team at Alibaba Cloud. The model and license are in /opt/herizon/controller. See QWEN.md for credits. It uses the CPU and works offline without an account. Online research is optional. Open Chat and ask “Who are you?” or “Manual: how do I change search scope?” Chat uses local product information for identity questions and a calculator for simple two-number arithmetic, such as “17 times 6”. Other generated answers can contain errors. Verify commands before use. See /opt/herizon/controller/HAVEN.md for model details.

## Ask the offline manual

Start a Chat question with “Manual:” to search the installed guide. Try “Manual: how do I use Gaming mode?” or “Manual: how do I change search scope?” The onboard Q-RAG index retrieves local passages. Chat displays the top verified excerpt, its file, line and heading without waiting for model startup. No settings change. If no verified passage is available, try another term or open Manual. Manual mode uses no web service or personal folders.

## Read-only terminal commands

To see where you are in a terminal, use pwd. It prints the current working directory. The cd command changes directories. Use df -h to see disk space, free -h for memory and uname -r for the running kernel version. Ask Chat which command to use, or add “just the command” for a short answer. Herizon does not run a command by explaining it.

## Chat help and permissions

Choose Manual in Chat to read the installed guide without a browser. Enter a phrase and select Find next. With Chat enabled, type “open manual”, “open chat settings” or “open search scope”. These shortcuts open local windows without asking the model. For folder access choose Settings → Native search scope…, select Restricted, review folders and exclusions, then use Apply as owner. Opening a dialog never changes permissions. For terminal help run herizon-manual --text.

## Updating Debian packages

Save your work and connect to the internet. Open a terminal and run sudo apt update to refresh package lists. This step installs nothing. If a repository reports an error or a signature check fails, stop and resolve it first. Run apt list --upgradable to see available updates. Run sudo apt upgrade to review and install the proposed updates. Read the summary before accepting. Restart after a kernel update. These commands use the repositories configured on your system and keep your current Debian release.

## Checking your Herizon RC3 installation

Back up your files and any custom settings to another drive before updating. Check that the backup opens. Use the signed Herizon update channel and keep the computer connected to power. If verification fails, stop. After restarting, check the installed release in /etc/os-release. Use only signed packages from the Herizon update channel for installed systems.

## Checking settings and updates

Unreadable settings, symbolic links and special files fall back to Automatic. Supply only one option to herizon-performance. The offline installer rejects extra arguments and checks the final version and installed state of all four packages. If the package audit reports a problem, review its output before proceeding.

## Herizon Adaptive Performance

Open Applications → Settings → Herizon Adaptive Performance or run herizon-performance. Choose a mode and select Apply settings. Check available memory, head thread count, idle policy and local troubleshooting suggestions. This utility works without enabling the AI assistant. It does not upload readings or change system-wide CPU settings.

## Choose a performance mode

Automatic is the default. It reduces AI work on battery power, when memory runs low, at high reported temperatures, or on machines with at most two available CPUs or 4 GiB of memory. Economy keeps the lower CPU budget. Choose Gaming before starting a game to reduce AI CPU use and release idle workers sooner. Switch back to Automatic afterwards. Off restores standard AI resource settings. Use the separate assistant switch to disable AI entirely.

## Command line and timing

Run herizon-performance status for local JSON diagnostics. Set a mode with herizon-performance auto, herizon-performance eco, herizon-performance game or herizon-performance off. Settings apply to your account. Head workers refresh the thread budget on requests after a short delay. A running chat controller takes its new CPU budget when restarted. Toggle the assistant off and back on after finishing current work to restart immediately.

## Memory, power and temperature

Constrained mode targets one thread for the specialist heads and one for a newly started controller. Otherwise the limits are two and four respectively, bounded by available CPUs. After about 30 seconds of inactivity, Gaming, low memory or a thermal zone at 85 °C or above can release the assistant workers. Battery, Economy and smaller machines use about five minutes. Checks occur every 30 seconds. Active requests finish first. A later query reloads the models and may take several seconds. Missing sensors cannot trigger their corresponding optimizations.

## Local diagnostics

The panel suggests steps for low memory, high temperature, a discharging battery or less than 2 GiB free on the home volume. Review the advice before taking action. For a broader local report run herizon-checkup. Run herizon test to check the assistant. The panel never deletes files, stops other applications or changes fan settings.

## Background search

The system indexer checks hardware conditions independently of your personal mode. Under pressure it processes up to 32 queued entries per batch and yields between batches. New files can take longer to appear. Paused indexing checks less frequently. Changing the desktop mode does not override the system service.

## Optional application warming

Select Warm frequent apps and apply before your next Xfce login. In Automatic mode, after a 90-second delay and only under light load, Herizon uses local App Finder history to request caching for up to three supported program files used at least twice. It reads up to 1 MiB per program without launching it or opening your documents. It skips unsupported apps, busy machines and constrained profiles. Clear the checkbox and apply to opt out. This is off by default.

## Local intelligence and updates

Twelve specialist heads and one router share work within each request. The heads advise on intent, document type, relevance, compatibility, errors and recovery. They cannot grant permission to act. Quantized weights reduce disk usage. Qwen3 0.6B is the separate on-device language model. It runs offline. The separate Herizon Adaptive Performance manager controls resource use. App Pack checks stream large downloads, session checks avoid redundant writes, and new installations can share identical offline archives. Existing installed caches are left intact.

## Upgrading from Beta 1.2

Back up personal files and take a snapshot before upgrading. Install the four signed Herizon updates together. If the channel is disabled, follow the signed instructions at https://jehorizon.com/herizon-linux/apt/BOOTSTRAP.txt after verifying the detached signature with the installed Herizon archive key. Cancel if you see a signature error, a requested package removal or an unexpected version. Restart and check the release in /etc/os-release. Keep your backup until you have checked your files and settings.
