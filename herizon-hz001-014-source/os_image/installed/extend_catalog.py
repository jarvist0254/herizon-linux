"""Extend the existing curated catalog without removing its older selections."""
import json
from pathlib import Path


def extend(path):
    path = Path(path)
    data = json.loads(path.read_text())
    data['packs']['cybersecurity'] = 'Security analysis, packet inspection, auditing and forensics'
    additions = {
        'cybersecurity': 'nmap wireshark tshark tcpdump yara binwalk sleuthkit ffuf gobuster bind9-dnsutils whois netcat-openbsd lynis suricata auditd',
        'development': 'fd-find ripgrep fzf bat neovim jq git-lfs btop pipx just zoxide',
    }
    # Retire the stale non-free scanner added during the initial refresh draft.
    data['entries'] = [entry for entry in data['entries'] if entry['name'] != 'nikto']
    for entry in data['entries']:
        if entry['name'] == 'dnsutils':
            entry['name'] = 'bind9-dnsutils'
    names = {entry['name'] for entry in data['entries']}
    for pack, packages in additions.items():
        for name in packages.split():
            if name not in names:
                data['entries'].append(dict(name=name, pack=pack, core=False, label=name, selected_for='2026-10-05 security/developer refresh'))
                names.add(name)
    data['selection_count'] = len(data['entries'])
    data['repositories'] = ['Debian trixie main', 'Debian trixie-security main', 'Debian trixie-backports main (selected Nmap and Suricata only)']
    data['selection_semantics'] = 'Curated direct Debian binary-package selections; dependencies are additional. The original popularity sample is historical context, not a global ranking or package-freshness guarantee.'
    data['maintenance'] = {'base': 'Debian trixie and trixie-security refreshed at build', 'backports': 'Explicitly selected maintained trixie-backports only', 'publisher_tools': 'uv, Ruff, Nuclei and Trivy in versioned Herizon tool packages', 'version_evidence': 'packages.tsv, app-pack-versions.tsv and upstream-releases.json accompany each candidate'}
    path.write_text(json.dumps(data, indent=2) + '\n')


if __name__ == '__main__':
    extend(Path(__file__).parents[1] / 'app_catalog.json')
