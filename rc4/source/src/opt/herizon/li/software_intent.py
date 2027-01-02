"""Explicit user text only. Returns a local review window, never a privileged action."""
import re
def review_target(text):
    text=' '.join(text.split())
    if re.fullmatch(r'(?:check for |open |show )?(?:debian|package|system|software) updates?|update (?:my |all )?(?:debian|packages|system|software)(?: and (?:debian|packages))?',text,re.I):
        return '/usr/local/bin/herizon-updates',[]
    match=re.fullmatch(r'(?:(?:search|open|download|install)(?: from)? )?git ?hub(?: for)?(?: (.{1,140}))?',text,re.I)
    if match:query=match[1] or ''
    else:
        match=re.fullmatch(r'(?:search(?: for)?|download|install) (.{1,140}) (?:on|from) git ?hub',text,re.I)
        if not match:
            match=re.fullmatch(r'(?:download|install|search) https://github\.com/([\w.-]+/[\w.-]+)/?',text,re.I)
        if not match:return None
        query=match[1]
    return '/usr/bin/herizon-software',[query]

