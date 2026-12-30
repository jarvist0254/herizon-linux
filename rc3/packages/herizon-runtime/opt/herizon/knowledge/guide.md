# Herizon Linux 1.2.4-beta.1.2 offline guide

**Herizon Linux 1.2.4-beta.1.2 (Beta 1)** is a Debian 13 (Trixie) desktop operating system with **XFCE 4.20** and private, on-device AI built in. It runs locally on your CPU, works offline, and sends no data to external services.

## Searchable Offline User Manual

Open the complete offline manual anytime via **Herizon (top-left) -> Herizon Linux Manual**, **Chatbot -> Manual / Settings -> Open User Manual…**, terminal `herizon-manual` or `man herizon`, or directly at `/usr/share/doc/herizon/manual.html` and `/usr/share/doc/herizon/USER_MANUAL.md`.

## First-Time Linux Tasks

- **Word documents (`.docx`):** Double-click in Thunar or open **Office -> LibreOffice Writer** (`libreoffice file.docx`).
- **Create a folder:** Right-click in Thunar -> **Create Folder…** (`Ctrl+Shift+N`), or run `mkdir -p ~/Documents/NewFolder`.
- **Install software:** Open **Herizon App Packs** (offline) or run `sudo apt update && sudo apt install <package>` (online).

## Changing Themes Globally (Dark / Light)

Open **Herizon Menu -> Settings -> Appearance -> Style** and pick a Light (`Greybird`, `Adwaita`) or Dark (`Greybird-dark`, `Adwaita-dark`) theme, or click **Dark theme / Light theme** inside **Herizon Chatbot -> Settings**. `herizon-theme-sync` updates XFWM4 window borders, the XFCE panel, Papirus icons, GTK3/4 apps, and all Herizon windows together.

## Customizing Herizon Chatbot & Native Search Scope

Click **Settings** at the top of the Herizon Chatbot window to toggle conversation/receipt retention, switch Dark/Light theme, preview `Shift+Tab` terminal and GTK focus styles, open audio mixer settings, launch the manual, or open **Native search scope…** to switch between Full and Restricted modes, add/remove allowed root folders and exclusions, or pause indexing via **Apply as owner** (`pkexec`).
