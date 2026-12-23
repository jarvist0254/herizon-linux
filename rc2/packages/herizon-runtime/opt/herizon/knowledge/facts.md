# Herizon Linux 1.2.4-beta.1.2 facts

Release: Herizon Linux 1.2.4-beta.1.2 (Beta 1).
Base operating system: Debian 13 (Trixie), 64-bit x86 (amd64).
Desktop environment: XFCE 4.20 (Debian is version 13; XFCE is version 4.20).
Installer: Calamares with BIOS and UEFI support and role picker (Desktop, Mothership, Sidecar).
Searchable User Manual: /usr/share/doc/herizon/manual.html, /usr/share/doc/herizon/USER_MANUAL.md, desktop menu "Herizon Linux Manual", command `herizon-manual`, and `man herizon`.
Theme switching: Main Menu -> Settings -> Appearance -> Style (Greybird / Adwaita for Light; Greybird-dark / Adwaita-dark for Dark), synchronized globally across XFWM4 window borders, XFCE panel dark-mode, Papirus icons, GTK3/GTK4, and all Herizon apps by `herizon-theme-sync`, or directly from Herizon Chatbot -> Settings.
Everyday apps: LibreOffice Writer (.docx/.doc), Calc (.xlsx), Impress (.pptx), Firefox ESR, KeePassXC, VLC, Thunar File Manager (Ctrl+Shift+N to create a folder), XFCE Terminal, Mousepad.
Inference target: local CPU, fully offline with no GPU or cloud account required.
Model inventory: Qwen3-0.6B (Q8_0) local controller plus 13 trained advisory output entries across two parameter sets and a shared-encoder route head.
Chatbot settings: click Settings in the Herizon Chatbot window to manage conversation/receipt retention, Dark/Light theme, Terminal & appearance integration, Voice & audio mixer, Native search scope (Full or Restricted roots + exclusions confirmed via Apply as owner / pkexec), and Open User Manual.
Terminal assistance: press Shift+Tab in Bash for explained insertion-only command suggestions; nothing runs until you press Enter, and normal Tab completion remains unchanged.
Roles: Desktop (default), Mothership (controller role with local CA, credentials, and persistent SQLite ledger), and Sidecar (headless diskless network-booted nodes with unique per-node hostnames).
Package management: offline Herizon App Packs (Office, Creative, Development, Science, Cybersecurity) plus standard Debian 13 `apt`.
Publisher tools: uv, Ruff, Nuclei and Trivy, pinned with release hashes and license notices.
Updates: signed, pinned Herizon APT packaging.
Homepage and documentation: https://jehorizon.com/herizon-linux/
