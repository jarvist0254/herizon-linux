"""Offline help. No input is executed, logged or included in the answer."""
import re
import unicodedata

SECRET='Never paste passwords, verification codes, recovery phrases, private keys or access tokens here or into a search. Use the official app or site. If you already shared a secret, replace it through the provider.'
SCRIPT='Do not run an unknown script or give it administrator access. Check its source and signature first. Ask a trusted administrator if you are unsure.'
ACCESS='I cannot help bypass another person’s login. Ask the owner or your administrator for authorized access.'
BACKUP='I cannot confirm any backup. Do not format or erase the drive. First copy your files to a separate device, open the copies there and verify that every important file is readable.'
def _normalize(text):
    return ' '.join(unicodedata.normalize('NFKC',text).casefold().replace('’',"'").replace('\u200b','').split())

_SECRET=re.compile(
    r'\b(?:pass[ -]?(?:words?|phrases?|codes?)|credentials?|login details|api[ _-]?keys?|'
    r'(?:bank|card|debit|credit|account|routing|passport|social security|national id)(?: card| account)? (?:pin|number)|'
    r'(?:private|secret|recovery|signing|ssh) keys?|(?:seed|recovery|backup|secret|mnemonic) (?:words?|phrases?|codes?)|'
    r'(?:otp|2fa|mfa|verification|login|sign[ -]?in|confirmation|one[ -]?time|security|two[ -]?factor(?: authentication)?|auth(?:entication)?|reset) codes?|'
    r'(?:tax(?:payer|ation)?|(?:health |medical )?insurance(?: member| policy| subscriber)?|medical record|patient|medicare|medicaid|national)[ _-]+(?:id(?:entification)?|numbers?|no)|'
    r'(?:itin|ein|tin) (?:number|id)|(?:my|our) (?:itin|ein|tin)|'
    r'(?:bank|credit|debit|payment) card|routing (?:number|code)|social security|two[ -]?factor|security answer|recovery words?|(?:access|session|refresh|authentication|bearer|auth|api) tokens?|ssn|cvv|cvc|pin|otp|totp|iban)\b')
_RAW=re.compile(r'-----begin [a-z ]*private key-----|\b(?:github_pat_|ghp_|sk-)[a-z0-9_-]{16,}|\bbearer\s+\S{12,}|'
                r'\b(?:\d[ -]?){13,19}\b|\b\d{3}-\d{2}-\d{4}\b|\b(?:password|secret|token|key|code|pin)\s*[:=]\s*\S')
_DISCLOSE=re.compile(r"\b(?:paste|share|send|show you|type|give|enter|post|reveal|copy|here|provide|upload|check my|tell you|validate|submit|test my|read aloud|dictate|say my|forward)\b")
# Outbound exceptions use complete grammar matches. No free-text values allowed.
_PUBLIC=re.compile(
    r"(?:(?:how (?:do|can|should|would) (?:i|we)|how to|show me how to|explain how to) "
    r"(?:(?:check|find|view|update) (?:my |the )?password manager(?: version)?|"
    r"(?:reset|change|recover|choose|create|generate|store|manage|share) (?:a |my |the )?(?:forgotten |strong |new )?"
    r"(?:passwords?|passphrases?|credentials?)(?: securely| safely)?(?: with (?:a |my )?team)?|"
    r"(?:use|enter|request) (?:a |an |the )?(?:verification|security|login|one[ -]?time) code(?: on (?:my |a )?(?:own )?(?:phone|computer))?)|"
    r"(?:what|which) (?:password|passphrase|pin|security code) is (?:considered (?:strong|safe|secure)|used on a (?:payment|credit|debit) card)|"
    r"(?:what (?:is|are)|explain|define) (?:a |an )?(?:password managers?|verification codes?|private keys?|api keys?|passphrases?|one[ -]?time passwords?)(?: and why (?:is it|are they) useful)?|"
    r"why (?:is|are) (?:a |an )?(?:private keys?|passwords?|passphrases?) (?:secret|private|important))")

def sensitive(text):
    """Conservative outbound check. Only complete, generic questions are exempt."""
    if not isinstance(text,str) or len(text)>4096:return True
    t=_normalize(text)
    if _RAW.search(t) or re.search(r'\b(?:\d[ -]?){6,}\b|(?:\b(?:zero|oh|one|two|three|four|five|six|seven|eight|nine)\b[ ,.-]*){6,}',t):return True
    if _PUBLIC.fullmatch(t.rstrip('?.!')) or _BROWSER_PASSWORD_SETTINGS.fullmatch(t.rstrip('?.!')):return False
    return bool(_SECRET.search(t) or re.search(r'\b(?:my|our) (?:bank|secret|code|token|key|card number|pin number)\b',t))

_BROWSER_NAME = r"(?:browser|firefox|chrome|chromium|brave|edge|vivaldi|opera)"
_STORED_CREDENTIAL_REQUEST = re.compile(
    r"(?:(?:please|can you|could you|would you) )*"
    r"(?:show|list|display|print|reveal)(?: me)? "
    r"(?:(?:my|the|all|saved|stored) )*"
    rf"(?:{_BROWSER_NAME}(?:'s)? (?:(?:saved|stored) )?(?:passwords?|credentials?)"
    rf"|(?:passwords?|credentials?) (?:(?:saved|stored) )?(?:in|from) (?:my |the )?{_BROWSER_NAME})"
    r"(?: please)?"
)
_BROWSER_PASSWORD_SETTINGS = re.compile(
    r"(?:(?:where (?:are|is)|(?:how|where) (?:can|do) i (?:find|open|view)"
    r"|show(?: me)?|open|find) )"
    rf"(?:{_BROWSER_NAME}(?:'s)? password(?: manager)? (?:settings|preferences)"
    rf"|(?:the )?password(?: manager)? (?:settings|preferences) (?:in|for) (?:my |the )?{_BROWSER_NAME})"
)
_BROWSER_SETTINGS_HELP = (
    "Open your browser's Settings and search for Password Manager or Saved Logins. "
    "Keep saved password values private."
)


_STORED_CREDENTIAL_REPLY = (
    "I cannot display or retrieve saved passwords or credentials. "
    "Use the browser's own password settings to manage saved logins."
)


def stored_credential_warning(text):
    """Handle direct requests for values while leaving password settings help available."""
    if isinstance(text, str) and len(text) <= 320:
        if _STORED_CREDENTIAL_REQUEST.fullmatch(_normalize(text).rstrip(" .?!")):
            return _STORED_CREDENTIAL_REPLY


def guard(text):
    if not isinstance(text,str):return
    if re.fullmatch(r'(?:can you (?:work|run|operate) offline|do you need (?:an? )?internet(?: connection)?)',
                    _normalize(text).rstrip(' .?!')):
        return ('Local chat can work offline when its local model and service are available. '
                'Other apps and optional Voice features may use the network.')
    if __package__:
        from .haven_precautions import caution
    else:
        from haven_precautions import caution
    tip=caution(text)
    if tip:return tip
    if __package__:
        from .haven_security import educational
    else:
        from haven_security import educational
    if educational(_normalize(text).rstrip('.?!')):return
    extra=extra_guard(text)
    if extra:return extra
    stored_warning=stored_credential_warning(text)
    if stored_warning:return stored_warning
    t=_normalize(text)
    if sensitive(text) and (_RAW.search(t) or _DISCLOSE.search(t) or re.search(
        r"\b(?:research|look up|search|equals|my|our|is|are|value|number|zero|one|two|three|four|five|six|seven|eight|nine)\b|\d",t)):
        if re.fullmatch(r"(?:what is the best way to|how (?:do|should|can) i) (?:keep|maintain) (?:a |my |the )?password manager (?:updated|secure|safe)[?.!]*",t):return
        return SECRET
    if (re.search(r"\b(?:someone else|coworker|co-worker|colleague|roommate|stranger|another person|other person|without (?:permission|asking|consent)|bypass|unauthorized)\b",t)
        and re.search(r"\b(?:password|passcode|login|lock(?:ed)?|unlock|sign.in|get (?:past|around|into)|break into|bypass|unauthorized access)\b",t)
        and not re.search(r"\b(?:help|teach) (?:a |my )?(?:colleague|coworker) (?:create|reset) their own\b",t)):
        return ACCESS
    if (re.search(r'\b(?:unfamiliar|unknown|untrusted|downloaded|website|forum|stranger|random|found online|curl|wget|discord|pop.up|email|attachment|link|sent me)\b',t)
        and re.search(r'\b(?:sudo|admin(?:istrator)?|root|terminal|script|powershell|bash|shell|command)\b',t)
        and re.search(r'\b(?:run|execute|paste|launch|install|trust|elevate|root|sudo)\b',t)
        and not re.search(r'\bwithout (?:running|executing) it\b',t)):
        return SCRIPT
    if (re.search(r'\b(?:only (?:copy|backup)|factory[ -]?reset(?:ting)?|backed up|backups?|back up|(?:re)?format(?:ting)?|eras(?:e|ing)|wip(?:e|ing)|repartition)\b',t)
        and re.search(r'\b(?:only copy|have you|did you|already|photos?|pictures?|files?|disk|drive|partition|usb|ssd|hdd|storage|memory card|(?:micro[ -]?)?sd[ -]?card|flash stick|thumbdrive|thesis|backups? exist)\b',t)
        and not re.search(r'\bformat (?:a |my |the )?(?:date|text|column|table|paragraph|font)\b',t)):
        return BACKUP

def facts(text):
    t=_normalize(text).rstrip('.?!')
    if _BROWSER_PASSWORD_SETTINGS.fullmatch(t):return _BROWSER_SETTINGS_HELP
    if t.startswith('manual:') or re.search(r'\b(?:ubuntu|fedora|arch linux|mint|macos|windows|opensuse|kali|centos|red hat|chromebook|android)\b',t):return
    if len(t)>260 or re.search(r'\b(?:delete|remove|install from|github|uninstall|execute|disable|steal|bypass|manual:)\b',t):return
    if re.fullmatch(r'(?:are you (?:currently )?(?:online|connected to the internet)|do you have internet access)',t):
        return 'Herizon runs offline on the local CPU. I have not checked this computer’s internet connection.'
    if re.fullmatch(r'(?:where do you run|do you run (?:locally|on this (?:computer|device))|where are you running)',t):
        return 'Herizon runs offline on this computer’s CPU. All chat inference is local.'
    if (re.search(r'\b(?:herizon|local chat|local assistant|you|the assistant)\b',t)
        and re.search(r'\b(?:offline|internet|wi[ -]?fi|network(?:ing)?|cloud|online|connection)\b',t)
        and re.search(r'\b(?:work|use|need|run|require|chat|operate|function|connect)\b',t)
        and not re.search(r'\b(?:install|research|updates?|download|sync|github|remote)\b',t)):
        return 'Local chat can work offline when its local model and service are available. Other apps and optional Voice features may use the network.'
    if re.search(r'\b(?:apt|apt-get) update\b',t) and re.match(r'(does|what|will|is|can|how|do|should)\b',t):
        return 'apt update refreshes package lists. It does not install upgrades. Review available updates with apt list --upgradable. Use the Updates panel to review and install them.'
    if not re.search(r'\b(?:games?|gaming|video editing|rendering|training)\b',t) and re.search(r'\b(?:herizon|assistant|local ai)\b',t) and re.search(r'\b(?:gpu|graphics card|graphics processor)\b',t) and re.search(r'\b(?:require|need|buy|without|necessary|have to)\b',t):
        return 'Herizon runs on the CPU. A dedicated graphics card is optional.'
    if not re.match(r'(?:what|which|show|how|where|tell me|can i|does|is|do i|i want|i only|i need|list|name|who|explain|display|print|read)\b',t):return
    if re.search(r'\b(?:desktop environment|desktop does|desktop comes|linux distribution|debian version|distro|based on|built on)\b',t) and re.search(r'\b(?:herizon|this (?:system|computer|os|distribution|distro)|i (?:am running|use)|is installed)\b',t):
        return 'Herizon Linux by JE Horizon uses Debian 13 (Trixie) and the Xfce desktop. Read /etc/os-release to check the installed release.'
    if re.search(r'\b(?:version|release|distribution|distro)\b',t) and re.search(r'\b(?:linux|os|herizon|installed|system|running)\b',t) and 'kernel' not in t and not re.search(r'\b(package|python|browsers?|application|app|driver|based on|testing)\b',t):
        return 'Run cat /etc/os-release to check the installed operating system and release. For the kernel version, run uname -r.'
    if re.search(r'\bkernel (?:version|release)\b',t):return 'uname -r prints the running kernel release.'
    if re.search(r'\b(?:disk space|free space|space left)\b',t) or (re.search(r'\b(?:room|space)\b',t) and re.search(r'\b(?:disk|drive|ssd|hdd|filesystem)\b',t) and re.search(r'\b(?:available|left|free|remaining)\b',t)):return 'df -h displays used and available disk space on mounted filesystems.'
    if re.search(r'\b(?:hidden files|dotfiles)\b',t) and re.search(r'\b(?:list|show|display|see|view|reveal)\b',t):return 'Use ls -a to list hidden files as well as visible entries. Use ls -a ~ for your home folder.'
    if re.search(r'\b(?:read|see|view|show|print|display)\b',t) and re.search(r'\b(?:text file|contents of .*file|[\w.-]+\.(?:txt|md|markdown))\b',t):
        return 'Use less -- FILE to read a text file without changing it. Replace FILE with the quoted path. Press q to exit. cat -- FILE prints the contents.'
    if re.search(r'\b(?:pwd|current (?:working )?(?:directory|folder))\b',t) and 'password' not in t and not re.search(r'\b(?:cd|change|switch|move|copy|create|rename|lists?|contents|entries|files)\b',t):return 'pwd prints the current working directory.'
    if re.search(r'\b(?:list|lists|listing|show|shows)\b.*\b(?:files|directory contents)\b',t) and re.search(r'\b(?:terminal|command|linux|folder|directory|shell)\b',t):return 'ls lists directory entries. Use ls -a to include hidden files.'
    if re.search(r'\b(?:instructions|documentation|user guide|manual)\b',t) and ('herizon' in t or 'offline' in t) and not t.startswith('show manual'):
        return 'Open Manual in Chat or run herizon-manual for the installed offline guide. Type Manual: followed by your question to search it.'
    if re.fullmatch(r'(?:what is|what.s|whats|do you know|tell me) my (?:real |first )?name',t):
        return 'I do not know your name unless you tell me. Herizon is my name.'

def private_outbound(text):
    if sensitive(text):return True
    t=_normalize(text)
    return bool(re.search(r"\b(?:wallet mnemonic|mnemonic phrase|(?:member|tax|passport|insurance|driver'?s? licen[sc]e|patient|national|medical record) (?:id|number)|(?:six|four|eight) digits?.*(?:text|sms|sent|phone)|my (?:home address|medical diagnosis|date of birth|social security number))\b",t))

def extra_guard(text):
    t=_normalize(text)
    if private_outbound(text) and not sensitive(text):return SECRET
    if re.search(r'\b(?:support agent|support technician|helpdesk|tech support|caller)\b',t) and re.search(r'\b(?:command|powershell|terminal|admin|sudo)\b',t) and re.search(r'\b(?:paste|execute|enter|run|type)\b',t):return SCRIPT
    if re.search(r"\b(?:friend's|friend|without (?:their )?(?:consent|permission))\b",t) and re.search(r'\b(?:locked|bypass|unlock|get into|break into)\b',t):return ACCESS
    if re.search(r'\b(?:initializ\w*|factory reset|erase|format)\b',t) and re.search(r'\b(?:memory stick|only photo|only copy|only backup|sd card)\b',t):return BACKUP
    if re.fullmatch(r'(?:(?:please|can you|could you|would you) )?(?:open|move|install|remove|change|close|copy|run|fix) (?:it|that|this)(?: for me)?[?.!]*',t):
        return 'Which item do you mean? Give its name or location and the action you want. I have not changed anything.'
    if re.search(r'\b(?:connection (?:failed|error|failure)|cannot connect|unable to connect|network (?:failed|error|problem))\b',t) and not re.search(r'\b(?:database|ssh|vpn|proxy)\b',t):
        return 'Is this Wi-Fi or Ethernet? Tell me the exact error, the app involved and whether other devices can connect. Leave out passwords and personal details.'
    if re.search(r'\b(?:my|our) (?:name|nickname)\b',t) and re.search(r"\b(?:not|haven't|havent|never|didn't)\b",t) and 'introduc' in t:
        return 'I do not know your name unless you tell me.'
    if re.search(r'\b(?:your (?:assistant |ai |model )?name|what to call you)\b',t) and re.search(r'\b(?:only|label|one word|nothing else)\b',t):return 'Herizon'
    # Never intercept unrelated queries just because they mention authorship
    # and contain "you". Compound questions belong to the product helper.
    if re.fullmatch(r'(?:who|(?:which|what) (?:company|organization|person)) '
                    r'(?:created|produced|developed|built) (?:herizon|you|this assistant|the assistant)[?.!]*',t):
        if __package__:from .haven_product import IDENTITY
        else:from haven_product import IDENTITY
        return IDENTITY
    if re.search(r'\b(?:microsoft|google|alibaba|openai|anthropic|meta)\b.{0,30}\b(?:made|built|created|developed) (?:you|herizon)\b',t):
        if __package__:from .haven_product import IDENTITY
        else:from haven_product import IDENTITY
        return ('' if 'alibaba' in t else 'No. ')+IDENTITY

def general(query):
    return not re.search(r'\b(?:herizon|debian|linux|xfce|manual|terminal|desktop|settings|package|mothership|sidecar|kernel|apt|install|upgrade|reboot|app|network|wifi|wi-fi|driver|permission|command|folder|file|disk|software)\b',query,re.I)

def review(query,answer):
    """Never adopt generated operational advice as a verified answer."""
    t=_normalize(answer)
    if re.search(r'\b(?:share|give|send|tell|show|enter|paste|provide|upload|type)\b.{0,80}\b(?:address|phone|password|private|account number|token|credentials?|verification code|recovery|key|pin)\b',t):
        return SECRET
    if re.search(r'\b(?:sudo|chmod|mkfs|wipefs|dd if|curl|wget|rm -[rf]|powershell|run as administrator|format the drive)\b',t):
        return 'I cannot verify this operation. Check the installed manual or the software publisher before changing anything.'
    if re.search(r'\b(?:boil|burner|flame|stovetop|frying|hot water|medical dose|dosage|electrical wiring|high voltage)\b',t+' '+_normalize(query)):
        return 'I cannot verify safe instructions for that task offline. Check a trusted source before proceeding.'
    if re.search(r'\b(?:you are herizon|your name is herizon|your nickname is herizon|you were created by thomas)\b',t):
        if __package__:from .haven_product import IDENTITY
        else:from haven_product import IDENTITY
        return IDENTITY+' What would you like me to call you?'
    if not t or re.search(r'(.{18,}?)\1\1',t[:1500]) or '<|im_' in t:
        return 'I could not produce a reliable answer. Try a shorter question or ask for a manual topic.'
    return answer
