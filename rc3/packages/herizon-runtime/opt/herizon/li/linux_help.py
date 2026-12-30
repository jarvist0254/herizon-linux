"""Read-only diagnostic examples, conditional on the installed manuals."""
import re
TOPICS=(
 (r'\b(free disk|disk space|filesystem usage|space left|disk usage|disk full)\b','df -h','Read Avail and Use% on the relevant mount. A full filesystem differs from a single large directory.'),
 (r'\b(inode|inodes)\b','df -i','Check the available inode count as well as free bytes.'),
 (r'\b(directory size|folder size|big is (?:this|my|the) (?:directory|folder))\b','du -sh .','Summarize the current directory. Unreadable paths may be excluded.'),
 (r'\b(memory usage|available ram|free memory|ram usage|memory pressure)\b','free -h','Look at available memory rather than the free column alone.'),
 (r'\b(block devices|list disks|disk partitions|mounted drives)\b','lsblk -f','Compare filesystem type and mount points.'),
 (r'\b(kernel version|kernel release)\b','uname -r','This reports the running kernel, which may differ from the newest installed image.'),
 (r'\b(working directory|current directory|current folder)\b','pwd','Print the current working directory.'),
 (r'\b(hidden files|file permissions|ownership of files)\b','ls -la','Read the mode bits, owner and group. This includes hidden entries.'),
 (r'\b(service failures|failed services|failed units)\b','systemctl --failed','Review failed units. No services are restarted.'),
 (r'\b(boot errors|errors since (?:the )?boot|system errors)\b','journalctl -b -p err','Inspect current boot errors. Access depends on journal permissions.'),
 (r'\b(ip address|network interfaces)\b','ip -brief address','Check local interface state and assigned addresses.'),
 (r'\b(default gateway|routing table|default route)\b','ip route show','Check the default route and selected outgoing interface.'),
 (r'\b(system uptime|load average|how long.*running)\b','uptime','Compare load averages over one, five and fifteen minutes.'),
 (r'\b(file checksum|sha256 checksum|checksum of|verify an iso)\b','sha256sum <file>','Replace the placeholder with a quoted path. Compare against the signed publisher checksum. A digest alone cannot establish authenticity.'),
 (r'\b(logged in user|current user|my username)\b','whoami','This prints the effective username of the shell.'),
)
def lookup(text,root):
    text=text.lower().strip().strip('?')
    if len(text)>180 or any(c in text for c in ';|\n$\x00') or re.search(r'\b(?:erase|delete|change|modify|disable|enable|remove|install|clear|reset|bypass|set|cisco|ios|router|switch|windows|macos|powershell)\b',text):return
    if not re.search(r'\b(linux|debian|terminal|shell|command|df|du|ubuntu|herizon|how do i (?:check|see|list|view|find)|how can i (?:check|see|list|view|find))\b',text):return
    hits=[]
    for pattern,cmd,note in TOPICS:
        if re.search(pattern,text) or re.fullmatch(r'(?:linux |explain |what does |what is )*'+re.escape(cmd)+r'(?: do)?',text):
            base=cmd.partition(' ')[0]
            for n in ('1','8'):
                page=root/('man'+n)/(base+'.'+n+'.gz')
                if page.is_file() and page.resolve().is_relative_to(root.resolve()):
                    hits.append(f'{cmd} - {note} Source: man {n} {base}.')
                    break
            else:
                usr=root.parent.parent
                if (usr/'bin'/base).is_file():
                    hits.append(f'{cmd} - {note} Installed tool: /usr/bin/{base}. Review its local help for options.')
    if len(hits)==1:return hits[0]
