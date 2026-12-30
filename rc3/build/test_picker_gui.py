"""Operate Qt's visible command list in the disposable QA guest."""
import gui_e2e as ui
from pathlib import Path
import re,json,sys,time
target=Path('/tmp')/('picker-'+sys.argv[1])
assert re.fullmatch('picker-[a-z0-9-]+',target.name)
target.mkdir()
out=(target/'events.jsonl').open('x',buffering=1)
def event(**record):
    print(json.dumps(record,ensure_ascii=False),file=out)
    print(record.get('operation'),record.get('typed'),flush=True)
def type_entry(value):
    ui.click(entry)
    ui.xdo('key','--clearmodifiers','ctrl+a','BackSpace')
    ui.wait(lambda:not ui.txt(entry))
    ui.xdo('type','--delay','28','--',value)
    ui.wait(lambda:ui.txt(entry)==value)
    return ui.wait(lambda:ui.find('Herizon commands'))
try:
    ui.open_panel()
    entry=ui.wait(lambda:ui.find('Message Herizon'))
    assert not ui.txt(entry)
    start=ui.view()
    picker=type_entry('/')
    ui.grab(target,'full')
    options=[item.get_name() for item in ui.children(picker)]
    event(operation='inventory',typed='/',options=options)
    ui.xdo('key','Escape')
    ui.wait(lambda:not ui.find('Herizon commands'))
    for n,(q,expected,key) in enumerate([
         ('/goals','/goals','Tab'),('/diag','/diagnostics','Return'),('/noc','/noca','Tab'),
         ('/can','/cancel','Return'),('/rev','/review','Tab'),('/run','/run','Tab'),
         ('/res','/reset','Return'),('/help','/help','Tab')]):
        picker=type_entry(q)
        assert ui.view()==start
        ui.grab(target,'typed-'+str(n))
        choices=[x.get_name() for x in ui.children(picker)]
        ui.xdo('key','--clearmodifiers',key)
        ui.wait(lambda:ui.txt(entry)==expected+' ')
        assert ui.view()==start
        event(operation='insert',typed=q,key=key,options=choices,actual=ui.txt(entry))
    ui.click(ui.wait(lambda:ui.find('Send message')))
    ui.wait(lambda:ui.view()!=start and not ui.find('Cancel request') and not ui.txt(entry))
    time.sleep(.4)
    after=ui.view()
    help_text=after[len(start):] if after.startswith(start) else after
    ui.grab(target,'help')
    visible=re.findall(r"^(/\w+)(?: |$)",help_text,re.M)
    listed=[s.split()[0] for s in options]
    event(operation='help',actual=help_text,help_names=visible,listed=listed)
    assert visible and len(listed)==len(set(listed)) and visible==listed,(visible,listed)
    print('PICKER_FINISHED',len(visible))
except Exception:
    ui.grab(target,'failure')
    raise
finally:out.close()
