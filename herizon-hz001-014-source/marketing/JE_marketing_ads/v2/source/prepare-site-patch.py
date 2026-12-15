from pathlib import Path
import hashlib, json, difflib

base=Path('E:/Lead_rescue')
out=Path('E:/JE_marketing_review/site-patch')
relatives=[
 'landing-deploy/index.html',
 'landing-deploy/legal/privacy.html',
 'contractor-command-center/src/components/marketing/nav.tsx',
 'contractor-command-center/src/components/marketing/footer.tsx',
 'contractor-command-center/src/app/(marketing)/page.tsx',
 'contractor-command-center/src/components/app-shell.tsx',
]
receipt=[]
patch=[]
if (out/'source-manifest.json').exists():
    for row in json.loads((out/'source-manifest.json').read_text(encoding='utf-8')):
        if hashlib.sha256(Path(row['source']).read_bytes()).hexdigest()!=row['source_sha256']:
            raise RuntimeError('Concurrent source change; rebase and review before replacing staged patch: '+row['source'])
for relative in relatives:
    source=base/relative
    data=source.read_bytes()
    old=data.decode('utf-8-sig')
    new=old.replace('Command Center','JE Horizon Desk').replace('Lead Rescue','JE Horizon Line')
    if relative.endswith('privacy.html'):
        new=new.replace(' (Path A tier $32/mo)','').replace('(Path A tier $32/mo)','')
    new=new.replace('<span class="grad-text">Lead</span> Rescue','<span class="grad-text">JE Horizon</span> Line')
    new=new.replace('<span class="grad-text">Command</span> Center','<span class="grad-text">JE Horizon</span> Desk')
    new=new.replace('<span className="text-gradient-brand">Command</span> Center','<span className="text-gradient-brand">JE Horizon</span> Desk')
    if relative.endswith('index.html'):
        new=new.replace("JE Horizon Line is the shop's phone line, answered. Missed-call SMS text-back for US contractors. Waitlist until the US number clears carriers. Starter $29/mo, Pro $49/mo. Not JE Horizon Line — unrelated sites own that name.",
                        'Missed-call SMS text-back for US contractors. JE Horizon Line is on the waitlist while the US number is in carrier review. Starter listed at $29/mo.')
        new=new.replace('60-second missed-call text-back over SMS.','Missed-call SMS text-back; currently waitlisted pending carrier approval.')
        new=new.replace('When a call goes unanswered, the AI texts the caller within 60 seconds, qualifies them on-platform with consent, and alerts the owner via SMS and email.',
                        'Designed to text missed callers, capture consented details, and alert the owner. SMS service is waitlisted pending carrier approval and delivery testing.')
        new=new.replace('JE Horizon Line texts the caller — typically under a minute after the webhook fires — captures consented details, and pings your phone.',
                        'JE Horizon Line is designed to text the caller, capture consented details, and alert the owner. SMS service is pending carrier approval and delivery testing.')
        new=new.replace('<h3>AI does not sleep.</h3>','<h3>A useful next step for missed callers.</h3>')
        new=new.replace('It does not miss calls, forget follow-ups, or wait until morning. Adapt now while faster response is still an advantage, before your competitor makes it the baseline.',
                        'A text reply gives the caller a way to explain what they need. The owner receives details to review and follow up. Service is waitlisted while the US number is in carrier review.')
        new=new.replace('Quote draft $1,957 · awaiting approval','Desk Pro quote draft $1,957 · awaiting approval')
        new=new.replace('texts back in 41s','text reply example')
        new=new.replace('~60s','SMS')
        new=new.replace('typical text-back after our webhook fires — not a legal SLA until the number is live','missed-call text-back; delivery testing follows carrier approval')
        replacements={
          'Full CCC comparison':'Full Desk comparison',
          'CCC Starter':'Desk Starter',
          'Join CCC waitlist':'Join Desk waitlist',
          'CCC inbox + AI drafts':'Desk inbox + qualification drafts',
          'Real questions from real conversations with real owners. No marketing fluff.':'Availability, plans, and what to expect during onboarding.',
          'The next missed lead is the most expensive one.':'Give your next missed caller a way to reply.',
          'One recovered $400 job covers more than a year of Starter at $29/mo.':'Illustrative gross revenue only. Job costs, taxes and service costs determine the actual contribution.',
          'Estimated recoverable revenue:':'Illustrative revenue scenario:',
          ' after JE Horizon Line)':' after subscription only; before job costs and taxes)',
          'Change the numbers to match your business. The math is intentionally simple: missed leads times close rate times average job value.':'Explore a scenario using missed leads, an assumed close rate and average job value. This is not measured recovery, guaranteed revenue or profit.',
          'We only respond to inbound calls - never make outbound robocalls. The text-back is to a customer who just dialed your number, which is express invitation under TCPA. We log consent + revocation and honor opt-outs within 10 business days per FCC rules. No grey areas.':'SMS onboarding must confirm caller consent and a working opt-out process before service goes live. We will review the setup with each business; a missed call alone is not treated here as proof of SMS permission.',
          'Is JE Horizon Line TCPA-compliant?':'How is SMS consent handled?',
          'We only text callers who just dialed your number (express invitation under TCPA), never outbound robocalls, log consent and STOP, and honor opt-outs. TLS 1.3 in transit.':'SMS onboarding must confirm caller consent and a working opt-out process before service goes live. A missed call alone is not treated here as proof of SMS permission.',
          'No. Voicemail and after-hours calls are transcribed and routed through the same triage pipeline as live calls. High-urgency leads (e.g. no-heat in winter, burst pipe) are tagged HOT and pushed to the owner\'s SMS and email in real time — including overnight on the Pro tier.':'After-hours voice is a listed Pro feature awaiting carrier approval and delivery testing. No guarantee is made that every call or urgent request will be captured. This service is not emergency dispatch.',
          'Yes. JE Horizon Line is vertical-aware for home services — plumbing, HVAC, electrical, roofing, landscaping, pest control, general contracting — and is also used by med-spas, dental practices, legal intake teams, real estate agents, auto repair shops, and locksmiths. Any business that loses revenue when a phone goes unanswered fits.':'JE Horizon Line is designed for home-service contractors, including plumbing, HVAC, electrical, roofing and landscaping. Suitability and routing are reviewed during onboarding. The service is currently waitlisted.',
        }
        for before,after in replacements.items():
            if before not in new:
                raise RuntimeError('Expected copy not found; review before staging: '+before[:90])
            new=new.replace(before,after)
    target=out/'files'/relative
    target.parent.mkdir(parents=True,exist_ok=True)
    target.write_text(new,encoding='utf-8',newline='')
    (out/'originals'/relative).parent.mkdir(parents=True,exist_ok=True)
    (out/'originals'/relative).write_bytes(data)
    receipt.append({'source':str(source),'relative':relative,'source_sha256':hashlib.sha256(data).hexdigest(),'staged_sha256':hashlib.sha256(target.read_bytes()).hexdigest(),'changed':old!=new})
    patch.extend(difflib.unified_diff(old.splitlines(True),new.splitlines(True),fromfile='a/'+relative,tofile='b/'+relative))
(out/'marketing-copy.patch').write_text(''.join(patch),encoding='utf-8')
(out/'source-manifest.json').write_text(json.dumps(receipt,indent=2),encoding='utf-8')
print(json.dumps({'staged_files':len(receipt),'changed':sum(r['changed'] for r in receipt),'source_modified':False}))
