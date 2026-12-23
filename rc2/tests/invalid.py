from baseline import *
from li import rc_artifact as a
from unittest.mock import patch
from pathlib import Path
import os
desktop=Path.home()/'Desktop'
desktop.mkdir()
src=a._SOURCES['task_report']
for cause,broken in [('line29','\n'*28+'Input handling and validation.\n'),('truncated',src[:len(src)//2]),('prose','Python source:\n'+src),('fenced','~~~python\n'+src+'~~~'),('dependency',src.replace('import json','')),('indent','  '+src.replace('#!/usr/bin/env python3','x = 1'))]:
 try:a.validate(broken)
 except ValueError as e:
  print('REFUSED',cause,e)
  if cause=='line29':assert 'line 29' in str(e)
 else:raise AssertionError(cause)
p=start()
try:
 text='/goal suprise me with a 300 line python script saved on desktop.'
 r=c.request(text,allow_project=False)
 assert r.get('error') and not r.get('project_id')
 def interrupt(q):
  c.cancel_pending()
  return '{"project":"word_counter"}'
 try:a.generate('a word counter',interrupt,c._stop_goal.is_set)
 except InterruptedError:print('PASS cancellation during model callback')
 else:raise AssertionError('cancelled')
 c._stop_goal.clear()
 def missing(q):raise RuntimeError('unavailable')
 result=a.generate('task report',missing,lambda:False)
 assert result['diagnostics']['model_status']=='unavailable'
 print('DECLARED TEMPLATE FALLBACK',result['diagnostics'])
 for case in ('no_review','draft_changed','after_cancel','after_reset','stale_approval'):
  r=c.request(text)
  key=r['project_id']
  if case!='no_review':assert c.request('/run '+key)['confirm_project']==key
  if case=='draft_changed':c._project[3].write_text('bad')
  if case=='after_cancel':c.request('/cancel')
  if case=='after_reset':c.request('/new')
  if case=='stale_approval':c.request('/status')
  r=c.finish_project(key,True)
  assert not list(desktop.iterdir()) and r.get('error'),r
  print('REFUSED',case,r['answer'])
 print('PASS')
finally:stop(p)
