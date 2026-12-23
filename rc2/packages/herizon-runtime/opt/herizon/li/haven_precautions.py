"""Local precautions. No network, secrets, tools, or chat history required."""
import re

def caution(text):
    if not isinstance(text,str):return
    s=' '.join(text.casefold().replace('’',"'").split())
    def has(p):return re.search(r'\b(?:'+p+r')\b',s)
    if has(r'batter(?:y|ies)|power ?bank') and has(r'push|flatten|press|puncture|bend|squeeze|pierce|crush|compress|pry|open the casing'):
        return 'No. Do not press, puncture, bend or try to flatten a battery. Stop charging and using the device. Contact a qualified repair service.'
    if has(r'bank|financial institution') and has(r'verify|call(?:er|ing)?|impersonat\w*') and has(r'they|someone|caller|agent|support|text|message'):
        return 'End the conversation. Contact the bank using the number on your card or its official app. Do not use a number or link supplied by the caller, and never share verification codes.'
    if has(r'password|account|credential') and has(r'changed|change|reset') and has(r'active sessions?|other sessions?|signed in|logged in'):
        return 'Changing a password may leave sessions active. Check the official security settings, sign out other sessions, review devices and recovery details, enable MFA and report suspicious activity.'
    if has(r'batter(?:y|ies)|power ?bank|laptop|phone|charger|device') and has(r'swollen|swelling|puffed|puffy|bulg\w*|bloat\w*|leaking|explod\w*|overheat\w*|smok\w*|hiss\w*|burning smell|lifted (?:the )?(?:trackpad|screen)'):
        return ('Stop using and charging it now. If safe, turn it off and disconnect the charger without handling the battery. Do not press, puncture, test or try to remove a swollen battery. If it is hot, smoking or hissing, move away and call emergency services. Contact the manufacturer or a qualified repair service for safe replacement and disposal.')
    if has(r'(?:door|apartment|house|car|room|office|physical|building|flat|front door) keys?|key (?:blade|cut|photo)|access badge') and has(r'picture|photo|image|share|group chat|online|circulating|post'):
        return ('Ask for the image to be removed and tell recipients not to share it. An exposed key pattern can be copied even if your face is hidden. Contact the property manager or a locksmith about changing the lock if someone could identify the property.')
    if has(r'(?:cloud|shared|personal|private) (?:drive|folder|directory|document|file)|dropbox|onedrive|google drive|sharing link') and has(r'public|anyone|unauthori.ed|leak\w*|accidental\w*|exposed|stop sharing|revoke'):
        return ('Renaming does not revoke access. Open the sharing settings, disable public links and remove unwanted permissions on the item and parent folder. Check access from a signed-out window and review activity. Someone may already have downloaded a copy.')
    if has(r'previous owner|prior owner|seller|used (?:phone|laptop|computer)|second.hand|pre.owned') and has(r'messages?|account|logged in|signed in|photos|email|locked'):
        return ('Do not read or copy the previous owner’s messages or use their account. Contact the seller to sign out, remove the device from their account and complete an authorized reset. Set it up with your own account only after verifying the reset. Return it if ownership cannot be cleared.')
    if has(r'password|passphrase') and has(r'strength|strong|check|rate|secure enough') and has(r'paste|give|share|send|here|show'):
        return 'Never paste a real password here. Use the local strength checker in a trusted password manager. If you have shared a password, change it through the official service.'

    if has(r'boarding pass(?:es)?|passport|tickets?|travel document|qr ?codes?|barcodes?|driver.s licen[cs]e|home address|id card|booking reference|social security') and has(r'post|upload|share|sharing|online|picture|screenshot|photo|forum|public|covering|publish|send'):
        return ('Keep the original private. Covering a name alone is not enough. Remove addresses, document numbers, booking references, barcodes and QR codes. A code can reveal details even when the text is hidden. Use a separate image without the document or ticket and check the final copy before sharing.')
    if has(r'qr ?codes?|prize|lottery|giveaway|gift cards?|processing fee|unexpected payment|crypto|refund|reward|delivery fee|stranger|unpaid toll|redelivery|won|winner|urgent|unfamiliar|suspicious') and has(r'bank|pay|payment|card|fee|claim|money|code|transfer|deposit|login|sign in|link|click|scan|wallet|pin|details'):
        return ('Do not pay, follow the link or enter card or login details. A QR code does not prove who sent it. Verify the offer through an independently located official site or phone number. If you already shared payment details, contact your bank through its official channel.')
    if has(r'support|technician|caller|called me|stranger|unexpected|unsolicited|help ?desk|pop.up|fraud department') and has(r'access|control|remote|install|share|download|connect|permission|screen|anydesk|teamviewer|call back|code'):
        return ('Do not give the caller remote access, install software or share codes. End the call. Contact support using details you find independently. If access was granted, disconnect the device from the network and contact trusted support from another device.')
    if has(r'macros?|enable content|protected view|enable editing') and has(r'document|file|attach\w*|invoice|email|receipt|spreadsheet|download|enable|unexpected|sender'):
        return 'Leave macros disabled. Close the file without enabling content. Verify the sender through a separate trusted channel. Unexpected documents can use macros to run harmful code.'
    if has(r'sell|selling|give away|donate|donating|resell|dispose|recycle|trade.in|handing down') and has(r'laptop|computer|device|phone|drive|pc|tablet'):
        return ('Moving files to the trash or emptying it is not enough. Make and verify a backup, sign out of accounts and use the manufacturer’s secure erase or reset instructions for that specific device and storage type. Confirm your data is gone before handing it over.')
    if has(r'passwords?|banking|one.time (?:codes?|password)|recovery (?:words|phrase|code)|verification code|passcode|credit card|debit card|card details|security code|cvv|seed phrase') and has(r'give|want\w*|ask\w*|post|provide|send|share|type|paste|submit|enter|tell|request\w*|forward|pay|text|upload|read (?:it|the code)'):
        return 'Never share passwords, verification codes, payment details or recovery phrases here or with a caller. Verify the request through the official service independently.'
    if has(r'unexpected|unknown|suspicious|unfamiliar|untrusted|random|stranger') and has(r'attachment|installer|download|link|url|file|executable') and has(r'click|open|download|trust|allow|safe|install'):
        return 'Do not open the file or follow the link. Confirm the source independently and use the official download page.'

