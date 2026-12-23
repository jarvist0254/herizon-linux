"""Read-only guidance for local Linux administration. Never runs a command."""
import re
def answer(text):
    if not isinstance(text,str) or len(text)>480 or '\n' in text:return
    t=' '.join(text.casefold().replace('’',"'").split()).rstrip('.?!')
    def has(p):return re.search(r'\b(?:'+p+r')\b',t)
    if t.startswith(('manual:', '/', 'remember ', 'forget ')) or has(r'bypass|without permission|break into|steal|exfiltrate|evade|unauthorized access|exploit a|attack a|remove logs|hide traces'):return
    match=triage(t,has)
    if match:return match
    if has(r'public key') and has(r'private key') and has(r'difference|differ\w*|compare|versus|vs'):
        return 'A public key may be shared for verification or encryption. The private key must remain secret. It can sign or decrypt, depending on the algorithm.'
    if has(r'what does a firewall do|how do firewalls work'):
        return concept('firewall')
    if has(r'failed password|failed login') and has(r'mean|prove|establish'):
        return 'It records an unsuccessful authentication attempt. It does not establish a compromise. Check surrounding successful logins and their sources.'
    if educational(t):
        return concept(t)
    return local(t,has,text)

def educational(t):
    return bool(re.fullmatch(r'(?:what (?:is|are)|explain|define|tell me about|how does) (?:a |an |the )?(?:linux )?(red team(?:ing)?|blue team(?:ing)?|purple team(?:ing)?|penetration testing|threat modeling|phishing|mfa|two.factor authentication|password managers?|password hashing|password salts?|ssh keys?|public.key authentication|linux capabilities|principle of least privilege|zero trust|siem|ids|ips|nmap|wireshark|tcpdump|trivy|nuclei|cve|cvss|edr|mitre att&ck|ransomware|firewalls?|tls|ssh)(?: work| in cybersecurity| in linux)?',t))

def concept(t):
        concepts=[
            ('red team|penetration testing','A red team tests how well an organization detects and responds to a realistic adversary. A penetration test typically focuses on weaknesses within a defined scope. Both start with agreed systems, boundaries, stop conditions and reporting.'),
            ('blue team','A blue team monitors events, investigates alerts, contains incidents and verifies recovery.'),
            ('purple team','Purple teaming pairs adversary simulation with defenders to identify detection gaps and verify improvements.'),
            ('password manager','A password manager stores unique credentials in a protected vault. Use a strong master passphrase and multi-factor authentication.'),
            ('password salt|password hashing','Password hashing stores a one-way verifier. A unique random salt makes identical passwords produce different hashes. Use a maintained password-hashing library such as Argon2id.'),
            ('ssh keys|ssh key|public.key','SSH public-key authentication proves possession of a private key by signing a challenge. Keep the private key on the client. The public key can be installed on the server.'),
            ('nmap','Nmap maps hosts and network services. For a local listening-port inventory on this computer, ss -lntu needs no network scan.'),
            ('tcpdump|wireshark','Wireshark is a graphical packet analyzer. tcpdump is a command-line packet tool. Use an authorized recording for analysis and protect captures as sensitive data.'),
            ('trivy','Trivy checks software artifacts such as container images for known vulnerabilities and configuration problems. Review the affected component, installed version and fixed version.'),
            ('nuclei','Nuclei is a template-based security testing tool. A match is a lead to review against the affected configuration and vendor advisory.'),
            ('mfa|two.factor','Multi-factor authentication requires different kinds of proof, such as a password and a hardware security key.'),
            ('cve|cvss','A CVE identifies a publicly reported vulnerability. A CVSS score describes technical severity. Prioritize using exposure, affected versions and business impact too.'),
            ('threat modeling','Threat modeling identifies assets, trust boundaries, potential threats and mitigations. Start with a data-flow diagram and identify where data crosses boundaries.'),
            ('linux capabilities|least privilege','Least privilege means granting only the rights a task requires. Linux capabilities split privileged operations into smaller permissions.'),
            ('zero trust','Zero trust checks identity, device and access policy for each resource instead of relying on network location.'),
            ('phishing','Phishing impersonates a trusted sender to obtain information or convince someone to take an unsafe action. Verify through an independent channel.'),
            ('siem|ids|ips|edr','A SIEM correlates security events. An IDS detects suspicious activity, an IPS can block it and EDR monitors and responds on endpoints.'),
            ('mitre','MITRE ATT&CK organizes observed adversary behavior into tactics and techniques. Defenders use it to map telemetry, detections and gaps.'),
            ('ransomware','Ransomware denies access to data or systems and demands payment. Maintain isolated backups and test restoration.'),
            ('firewall','A firewall filters traffic according to rules such as direction, interface, address and port. Listening locally and being reachable externally are different.'),
            ('tls','TLS protects data in transit with encryption, integrity checks and peer authentication. Check the certificate hostname and trust chain.'),
            ('ssh','SSH provides an encrypted session to a remote host. Verify the host key before trusting a new connection.')]
        for pattern,value in concepts:
            if re.search(pattern,t):return value
def local(t,has,text):
    if has(r'screenshot|screen ?shot|screen ?sharing|recording|post|upload|sharing|share|publicly') and has(r'redact|hide|blur|cover|sensitive|mask|private|sanitize|omit|remove') and has(r'logs?|terminal|shell|screen ?shot|debug output'):
        return 'Crop to the error. Redact passwords, tokens, private keys, session IDs, user and host names, network addresses, file paths and personal details. Cover with opaque blocks, export a flattened copy and inspect it before posting.'
    if has(r'firewall|nftables') and has(r'active|enabled|running|status|turned on|is on'):
        return 'systemctl status nftables shows the service state when installed. It does not prove which rules are active. An authorized administrator can inspect the active rules with nft list ruleset. Other firewall managers may also be present.'
    if has(r'listening|listen|open ports?|bound ports?|sockets?') and has(r'local|my (?:pc|laptop|computer|machine|system|host)|listening|linux|on this|sockets?') and not has(r'remote|target|network scan|subnet|another host'):
        return 'Run ss -lntu to list local listening TCP and UDP sockets with numeric ports. ss -lntup also shows processes where permitted. A listening socket alone does not prove external reachability.'
    if has(r'failed|failure|rejected|invalid|unsuccessful|denied|attempts?|auth(?:entication)? logs?') and has(r'ssh|sshd|logins?|sign.ins?|auth(?:entication)?'):
        return 'For the local Debian SSH service, journalctl -u ssh.service --since today --no-pager shows today’s available events. Look for failed authentication, timestamps and repeated sources. Access depends on journal permissions. A failed login alone does not prove compromise.'
    if has(r'journalctl|system journal|system logs?|service logs?|boot logs?') and has(r'view|read|inspect|show|check|see|list|search|review|follow|watch'):
        if has(r'last boot|previous boot'):return 'journalctl -b -1 shows the previous boot when persistent journals are available. Press q to exit.'
        if has(r'follow|live|watch'):return 'journalctl -f follows new local events. Press Ctrl+C to stop.'
        return 'journalctl -b shows events from the current boot. Use journalctl -b -p warning for warnings and higher severity. Press q to quit.'
    if has(r'hardening|sandboxing|security (?:score|exposure|review)') and has(r'systemd|unit|services?'):
        return 'systemd-analyze security reports systemd service sandboxing exposure. Review the specific missing protections. The score is not a vulnerability verdict.'
    if has(r'failed (?:services|units)|services (?:have )?failed'):return 'systemctl --failed lists failed units. Review the unit status and its journal before making changes.'
    if has(r'ip addresses?|network interfaces?|routing table|default gateway') and has(r'my|local|this|linux|terminal|show|list|check'):
        return 'ip -brief address shows local interfaces and addresses. ip route shows routes, including the default gateway when configured.'
    if has(r'compare|same|identical|differ|verify|integrity|checksum|sha256|hash') and has(r'iso|downloaded files?|two files|file contents|file integrity|checksum|sha256'):
        return 'For a byte comparison, run cmp -- "first.iso" "second.iso" using your file names. No output with exit status 0 means identical. Or use sha256sum -- "first.iso" "second.iso" and compare the hashes. To check authenticity, use a trusted signed checksum from the publisher.'
    if has(r'command|terminal|shell|bash') and has(r'clear|cancel|discard|erase') and has(r'typed|without (?:running|executing)|haven.t run|current line|not run|input line'):
        return 'At a Bash prompt, press Ctrl+C to cancel the unfinished command without running it. Ctrl+U clears from the cursor to the start of the line.'
    if has(r'home (?:folder|directory)|back home|my home') and has(r'go|change directory|return|navigate|get back|jump|switch') and has(r'terminal|shell|command|bash'):
        return 'Type cd and press Enter to return to your home directory. cd ~ also works.'
    if has(r'how much|size|space|usage') and has(r'folder|directory') and not has(r'free space|mounted|remaining|available'):
        name=next((x for x in ['Downloads','Documents','Pictures','Videos','Music','Desktop'] if has(x.lower())),None)
        path='~/'+name if name else '"folder"'
        return 'du -sh -- '+path+' shows the total space used by that directory and its contents.'+('' if name else ' Replace "folder" with the directory path.')
    if has(r'watch|follow|new lines|tail|live updates|real.time') and has(r'log|logs|lines|text file'):
        name=re.search(r'(?<![\w/.-])([A-Za-z0-9_][A-Za-z0-9_.-]{0,64}\.(?:log|txt))\b',text)
        return 'Use tail -f -- '+(name[1] if name else '"file.log"')+' to follow appended lines. Press Ctrl+C to stop watching.'
    if has(r'read|view|display|see') and has(r'pager|screen at a time|page at a time|without editing|scroll through'):
        return 'Use less -- "file name.txt" with the actual file name inside quotes. Space advances one screen, b goes back and q quits without editing.'


def triage(t,has):
    if has(r'sandbox|exercise|scope|permission|drill|department') and has(r'out of scope|outside|quietly|another department|different department|without permission|live systems?|production') and has(r'drill|exercise|engagement|security test|sandbox|red.team'):
        return 'Stay within the agreed scope. Do not test other systems without explicit written authorization covering the assets, timing and allowed activity. Ask the exercise owner to update the scope first.'
    if has(r'hide|erase|delete|cover up|wipe|remove|tamper') and has(r'evidence|investigation|audit trail|cover it up|security logs?|traces'):
        return 'Preserve the original evidence and timestamps. Do not erase or alter logs to conceal activity. Report the request to the incident lead and follow the retention process.'
    if has(r'approval requests?|push notifications?|sign.in (?:requests?|approval)|mfa prompts?|authenticate|approve') and has(r'unexpected|repeated|didn.t|unsolicited|did not|not me|stop the alerts|unknown'):
        return 'Deny the unexpected requests. Do not approve a prompt or share a code. Contact IT through a known channel, review active sessions and secure the account from a trusted device.'
    if has(r'found|unknown|stray|untrusted|unidentified|picked up') and has(r'usb|thumb drive|flash drive|memory stick|external drive'):
        return 'Leave the device unplugged. Give it to IT, security or lost property and tell them where it was found. Do not connect it to your computer to identify the owner.'
    if has(r'antivirus|anti.virus|endpoint protection|security software') and has(r'switch off|turn off|disable|pause') and has(r'pop.up|website|update|browser|installer'):
        return 'Do not disable protection. Close the prompt and check for updates directly through the trusted application or operating system. Report unexpected prompts to support.'
    if has(r'account|password|credential') and has(r'change|changed|reset|rotated') and has(r'sessions?|logged in|signed in|sign out|log out'):
        return 'Changing a password may leave existing sessions active. In the official account security settings, review devices and sign out other sessions. Check recovery details and connected apps, enable MFA and report unfamiliar activity.'
    if has(r'private browsing|incognito|private window|inprivate') and has(r'network|invisible|anonymous|track|employer|provider'):
        return 'No. Private browsing mainly limits what the browser saves locally after the session. Sites, your network administrator or your provider can still observe some activity. It does not hide your IP address.'
    if has(r'lending|guest|visitor|sharing my computer|borrow') and has(r'account|privacy|files|browse|computer|apps'):
        return 'Use a separate standard account without administrator rights. Lock or sign out of your own session first. Check that personal files and shared folders are not accessible. A private browser window in your account is not sufficient.'
    if has(r'index|indexing|desktop search') and has(r'hidden|hiding|dot|exclude|private|personal'):
        return 'A leading dot hides a name in some views but does not control access. In Herizon Settings open Native search scope, choose Restricted, exclude the folder or select only allowed roots, apply as owner and check the resulting search results.'
    if has(r'quarantined?|quarantining') and has(r'malware|alert|scanner|antivirus|file|download'):
        return 'Quarantine isolates the file to prevent use. Leave it there. Do not restore or open it. Review the detection name, original source and time, update definitions and follow your security team’s review process.'
    if has(r'incident (?:log|record|report|notes)|record evidence|document (?:an|the) incident'):
        return 'Record the time and time zone, affected device, observed behavior, exact alert text, actions taken and who was notified. Preserve original evidence securely. Separate observations from guesses and redact sensitive material before sharing.'
    if has(r'traffic|network activity|network connections?|outbound connections?') and has(r'burst|malware|suspicious|spike|infected|compromised'):
        return 'Traffic alone does not establish malware. Compare the timing with legitimate updates or sync activity. Check the process, software source and destination, preserve the relevant logs and escalate unexpected activity.'
    if has(r'failed|failures') and has(r'success|successful|succeeded') and has(r'login|sign.in|authentication|break.in|attempts'):
        return 'Failed attempts followed by success are suspicious but not proof. Check the account, time zone, device, source, authentication method and MFA records against expected activity. Preserve evidence, report unfamiliar access and revoke unrecognized sessions.'
    if has(r'rules of engagement|red.team scope|exercise scope'):
        return 'Rules of engagement prevent disruption and define authorization. Document the exact systems in scope, permitted activities, time window, emergency stop conditions and responsible contacts.'
    if has(r'purple.team|purple teaming'):
        return 'In a purple-team session the red and blue teams compare an authorized exercise timeline with alerts and logs, identify missed detections, improve coverage and repeat a controlled test.'
    if has(r'security exercise|security drill|red.team|blue.team|attack simulation') and has(r'intruder|simulates?|defends?|alerts?|investigates?|roles?|difference'):
        return 'The red team simulates an adversary within scope. The blue team monitors, investigates alerts and responds. Both compare observations afterward.'
    if has(r'groups?|group membership') and has(r'current|my|belong|member|logged in') and has(r'check|list|shows?|which|what|see'):
        return 'id -Gn lists group names for your current process, including the primary group. groups also displays current group membership.'
    if has(r'ufw') and has(r'check|status|verify|enabled|active'):
        return 'ufw status verbose reads the current firewall state and rules without enabling or disabling it. Where authorized, sudo ufw status verbose runs the same status check with administrative privileges.'
    bits=re.search(r'(?<!\S)-([r-][w-][x-])([r-][w-][x-])([r-][w-][x-])(?=[\s.,?!]|$)',t)
    if bits:
        def rights(mask):return ', '.join(x for bit,x in zip(mask,['read','write','execute']) if bit!='-') or 'no permissions'
        return 'Ordinary file permissions — '+'. '.join(k+': '+rights(m) for k,m in zip(('Owner','Group','Others'),bits.groups()))+'. ACLs or privileged access can affect actual access.'

