"""Render observed conversations and check transcript integrity and observed outputs.

Run from the private QA tree with pairs of 'suite=tag'. No guest changes.
No correctness score is inferred for free-form conversations.
"""
import ast, hashlib, html, json, re, sys, statistics
from collections import Counter
from pathlib import Path
from datetime import datetime, timezone

E = Path(__file__).resolve().parents[1] / "evidence"
CASES = json.loads((E.parent/"tests/conversations.json").read_text(encoding="utf-8"))
DIGEST = re.compile(r"SHA-256 ([a-f0-9]{64})")
SOURCE = re.compile(r"Source preview:\n(.*?)\nEnd of source\.", re.S)
COUNT = re.compile(r"\b(\d+) lines?, (\d+) bytes?\.")
STRIP = re.compile(r"\x1b\[[?0-9;]*[a-zA-Z]")
style = """
body{font:16px/1.5 system-ui;color:#152e41;margin:1.8rem auto;max-width:61rem;background:#f5f7fa;padding:0 1em}
details,section{border:1px solid #c8d5de;padding:.8rem 1.3rem;background:white;border-radius:.4rem;margin:.7rem 0}
h2{font-size:1.1em;font-weight:600;color:#084e74}h1{letter-spacing:-.03em}
a{color:#00599a} summary{cursor:pointer}small{color:#536a7a}pre{font:14.5px/1.43 Consolas,monospace;white-space:pre-wrap;overflow-wrap:anywhere}
nav{padding:.4rem 0}nav a{margin-right:.9rem}p{overflow-wrap:anywhere} .bad{color:#ae3609}
"""
def txt(s):
    return STRIP.sub("",s or "").replace("\r","").strip()

def esc(s):
    return html.escape(str(s))

def head(title):
    return f'<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>{esc(title)}</title><style>{style}</style><h1>{esc(title)}</h1>'

def fetch(tag):
    src=E/tag
    cfg=json.loads((src/"suite.json").read_bytes())
    cfg.setdefault("client", "gui" if (src/("gui-"+tag)).is_dir() else "pty")
    base=src/("gui-"+tag) if cfg["client"]=="gui" else src
    data=[json.loads(s) for s in (base/"turns.jsonl").read_bytes().splitlines() if s]
    return src,base,cfg,data

def matches(expected,actual):
    pattern=re.escape(expected)
    for marker in ("<first>","<last>"):
        pattern=pattern.replace(re.escape(marker),r"p-[0-9a-f]{12}")
    pattern=pattern.replace(re.escape("<token>"),r"[0-9a-f]{12}")
    return re.fullmatch(pattern,actual) is not None

def source_valid(s, problems):
    m=SOURCE.search(s)
    if not m:
        return None
    source=m[1]+"\n"
    digest=hashlib.sha256(source.encode()).hexdigest()
    if not DIGEST.search(s) or DIGEST.search(s)[1]!=digest:
        problems.append('SHA-256 mismatch')
    sizes=COUNT.search(s)
    if not sizes or list(map(int,sizes.groups()))!=[len(source.splitlines()),len(source.encode())]:
        problems.append('line/byte count discrepancy')
    try:ast.parse(source)
    except SyntaxError:problems.append('host syntax check failed')
    return digest

def report(name,tag):
    assert re.fullmatch("[a-z0-9-]+",tag)
    src,base,cfg,raw=fetch(tag)
    rows=[r for r in raw if r.get("query")]
    gui=cfg["client"]=="gui"
    title=("Desktop chat" if gui else "Terminal")+" · "+name
    parts=[head(title),f'<nav><a href="../conversations.html">All test conversations</a><a href="suite.json">Inputs</a><a href="{(base/"turns.jsonl").relative_to(src).as_posix()}">Raw turns</a><a href="console.log">Driver log</a>']
    if not gui:parts+=['<a href="tty.log">Original terminal output</a>']
    parts+=['</nav>','<p>Answers below are the actual visible text with terminal control sequences removed. Each expandable review shows the exact contents presented for authorization. Times are measured in the offline guest.</p>']
    if raw and 'banner' in raw[0]:parts+=[f'<pre>{esc(txt(raw[0]["banner"]))}</pre>']
    known=set()
    issues=[]
    if name in CASES and cfg!=CASES[name]:issues.append(['suite','input differs from named case'])
    if len(cfg["turns"])!=len(rows):issues.append(['suite','incomplete'])
    counts=Counter()
    outputs=[]
    grants=[]
    routes=Counter()
    times=[]
    for i,r in enumerate(rows,1):
        q=r['query']
        answer=txt(r['answer'])
        status=" • ".join(r.get('status',[]))
        review=r.get('review')
        preview=txt(review['preview'] if isinstance(review,dict) else review)
        approved=review.get('approved') if isinstance(review,dict) else r.get('approved')
        prompt=cfg["turns"][i-1]
        action=None if isinstance(prompt,str) else prompt.get("action")
        problems=[]
        if not matches(prompt if isinstance(prompt,str) else prompt['q'],q):
            problems.append("input differs from planned prompt")
        if r.get('disconnected'):problems.append("client disconnected")
        if not answer and not status:problems.append("empty response")
        if "Hello! What would you like to work on?" in answer:problems.append("old greeting observed")
        if len(q.split())>=3 and ' '.join(q.lower().split()).rstrip(' .?!')==' '.join(answer.lower().split()).rstrip(' .?!'):
            problems.append('question echoed without an answer')
        if preview:
            checked=source_valid(preview,problems)
            if not checked or checked not in known:problems.append("review missing prior matching preview")
            counts['reviews']+=1
            if approved:
                counts['approvals']+=1
                grants.append([i,checked,'run' if 'Run this private draft' in preview else 'save'])
            else:counts['denials']+=1
        if bool(approved)!=(action=='approve'):problems.append("approval or expected dialog mismatch")
        if action=="reopen":
            counts['reopens']+=1
            if not r.get('reopened'):problems.append("no reopen")
        source=source_valid(answer,problems)
        if source:
            known.add(source)
            counts['previews']+=1
        if "Program output:\n" in answer:
            if not approved:problems.append('output without action approval')
            result=answer.split("Program output:\n",1)[1].strip()
            outputs.append([i,q,result])
        when=datetime.fromtimestamp(r['time'],timezone.utc).isoformat(timespec='milliseconds')
        parts+=[f'<section id="t{i}"><small>Turn {i} &nbsp; {when} &nbsp; {r["elapsed"]:.2f} s</small><h2>{esc(q)}</h2>']
        if preview:
            verdict='Approved in QA guest' if approved else 'Declined'
            parts+=[f'<details><summary>{verdict} · Full review</summary><pre>{esc(preview)}</pre></details>']
        parts+=[f'<pre>{esc(answer)}</pre><small>{esc(status)}</small>']
        if r.get('metrics'):
            metrics='\n'.join(r['metrics'])
            parts+=[f'<details><summary>Request metadata</summary><pre>{esc(metrics)}</pre></details>']
            for event in r['metrics']:
                if event.startswith('Herizon request '):
                    route=event.split()[3]
                    routes[route]+=1
                    if route=="local_model":times.append(r['elapsed'])
        if gui:
            shots=sorted(base.glob(f"{i:02d}-*.png"))
            if not (base/f"{i:02d}-result.png").is_file():problems.append('no screenshot')
            parts+=['<nav>'+''.join(f'<a href="{a.relative_to(src).as_posix()}">{esc(a.stem[3:])}</a>' for a in shots)+'</nav>']
            if r.get('partial'):
                snippets='\n\n'.join(f"+{p['seconds']} s\n{p['text']}" for p in r["partial"])
                parts+=[f'<details><summary>On-screen updates</summary><pre>{esc(snippets)}</pre></details>']
                if any(re.search(r'Herizon: .+',p['text']) for p in r['partial']):counts['partial_text']+=1
            counts['screenshots']+=len(shots)
        if problems:
            issues.append([i,*problems])
            parts+=[f'<p class="bad">{esc(", ".join(problems))}</p>']
        parts+=['</section>']
    (src/'transcript.html').write_text('\n'.join(parts),encoding='utf-8')
    result=dict(tag=tag,name=name,client=cfg['client'],turns=len(rows),issues=issues,
                routes=routes,model_seconds=times,counts=counts,sources=sorted(known),
                outputs=outputs,grants=grants)
    (src/'audit.json').write_text(json.dumps(result,indent=2,ensure_ascii=False),encoding="utf-8")
    return result

def main(items):
    reports=[report(*a.split('=')) for a in items]
    parts=[head('Herizon · Private test conversations'),'<p>Choose a session to see the submitted messages, responses, approvals, screenshots and request IDs. Turn counts describe captured interactions. They do not grade the quality of replies.</p>']
    for r in reports:
        tag=r['tag']
        parts+=[f'<section><a href="{tag}/transcript.html">{esc(r["name"])}</a> &nbsp; {r["turns"]} turns · {tag}<br><small>{r["counts"]["reviews"]} Python reviews · {r["counts"]["approvals"]} approvals · {r["routes"]["local_model"]} local model requests · {r["counts"]["screenshots"]} screenshots</small></section>']
    (E/'conversations.html').write_text('\n'.join(parts),encoding='utf-8')
    (E/'conversations.json').write_text(json.dumps(reports,indent=2,ensure_ascii=False),encoding='utf-8')
    totals=sum((r['counts'] for r in reports),Counter())
    routes=sum((r['routes'] for r in reports),Counter())
    all_times=[v for r in reports for v in r['model_seconds']]
    print('Turns',sum(r['turns'] for r in reports),totals,routes,'median local model wall seconds',statistics.median(all_times) if all_times else '-')
    for r in reports:
        if r['issues']:print(r['tag'],r['issues'])

if __name__=="__main__":main(sys.argv[1:])
