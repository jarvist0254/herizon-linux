"""Herizon Adaptive Performance. Local hints only, no system tuning privileges."""
import functools
import os
import stat
from pathlib import Path
import shutil
import tempfile
import threading
import time

MODES = ('auto','eco','game','off')
CONFIG = Path.home()/'.config/herizon'
PROC = Path('/proc')
SYS = Path('/sys/class')
INTERVAL = 15
SERVICE_IDLE = 60

def read(p):
    try:
        fd=os.open(p,os.O_RDONLY|os.O_NONBLOCK|os.O_NOFOLLOW|os.O_NOCTTY)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return ''
            return os.read(fd,4096).decode('utf-8').strip()
        finally:
            os.close(fd)
    except (OSError, UnicodeError):
        return ''

def save(name,value):
    CONFIG.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w',dir=CONFIG,delete=False) as f:
        f.write(value+'\n')
    os.replace(f.name,CONFIG/name)

def snapshot():
    mode=read(CONFIG/'performance-mode')
    if mode not in MODES:
        mode='auto'
    mem={}
    for line in read(PROC/'meminfo').splitlines():
        parts=line.split()
        if len(parts)>1 and parts[1].isdigit():
            mem[parts[0].rstrip(':')]=int(parts[1])//1024
    free,total=mem.get('MemAvailable'),mem.get('MemTotal')
    low=free is not None and free<max(512,min(2048,(total or 0)//8))
    power_states=[read(p) for p in (SYS/'power_supply').glob('*/status')]
    battery='Discharging' in power_states
    temps=[]
    for p in (SYS/'thermal').glob('thermal_zone*/temp'):
        value=read(p)
        if value.isdigit() and 1000<=int(value)<=130000:
            temps.append(int(value)//1000)
    peak=max(temps,default=None)
    hot=peak is not None and peak>=85
    cores=len(os.sched_getaffinity(0)) if hasattr(os,'sched_getaffinity') else os.cpu_count() or 1
    small=cores<=2 or bool(total and total<=4096)
    reasons=[name for name,test in (('low memory',low),('battery',battery),('heat',hot),
            ('small system',small),('gaming',mode=='game'),('economy',mode=='eco')) if test]
    limited=bool(reasons) and mode!='off'
    idle=None
    if mode!='off':
        if low or hot or mode=='game':
            idle=30
        elif battery or small or mode=='eco':
            idle=300
    # The session owner also retires unneeded models after one minute.
    # Use one effective deadline in status, the worker and the IPC service.
    effective=min(SERVICE_IDLE,idle) if idle is not None else SERVICE_IDLE
    threads=min(4,cores)
    if mode!='off' and cores<=4:
        threads=max(1,cores//2)
        reasons.append('leave CPU time for the desktop')
    return dict(mode=mode,cores=cores,total_mib=total,available_mib=free,peak_c=peak,
                constrained=limited or threads<min(4,cores),reasons=reasons,idle_seconds=effective,
                idle_reason='adaptive' if effective<SERVICE_IDLE else 'session idle limit',
                adaptive_idle_seconds=idle,service_idle_seconds=SERVICE_IDLE,
                battery_status='discharging' if battery else ('not discharging' if any(
                    state in ('Charging','Full','Not charging') for state in power_states) else 'unknown'),
                head_threads=1 if limited else min(2,cores),
                controller_threads=1 if limited else threads)

def advice(state):
    tips=[]
    if 'low memory' in state['reasons']:
        tips.append('Save work and close unused applications. Check memory in Task Manager.')
    if 'heat' in state['reasons']:
        tips.append('Pause heavy jobs and check ventilation. Inspect the hot sensor before resuming.')
    if 'battery' in state['reasons']:
        tips.append('Connect power for sustained work.')
    try:
        if shutil.disk_usage(Path.home()).free < 2*1024**3:
            tips.append('Less than 2 GiB free on your home volume. Review large files before updating.')
    except OSError:
        pass
    return tips

_sample=None
_sample_lock=threading.Lock()
def policy(*, refresh=False):
    global _sample
    now=time.monotonic()
    if refresh or _sample is None or now-_sample[0]>=3:
        with _sample_lock:
            now=time.monotonic()
            if refresh or _sample is None or now-_sample[0]>=3:
                _sample=(now,snapshot())
    return _sample[1]

def effective_idle_policy(*, refresh=False):
    """Return the actual idle deadline, including a safe sensor-error fallback."""
    try:
        state=policy(refresh=refresh)
        seconds=state['idle_seconds']
        reason=state['idle_reason']
        if type(seconds) is not int or seconds <= 0 or reason not in ('adaptive', 'session idle limit'):
            raise ValueError('Invalid idle policy')
        return {'idle_seconds':seconds, 'idle_reason':reason,
                'service_idle_seconds':SERVICE_IDLE}
    except (OSError, ValueError, TypeError, KeyError):
        return {'idle_seconds':SERVICE_IDLE, 'idle_reason':'session idle limit',
                'service_idle_seconds':SERVICE_IDLE, 'fallback':True}

def controller_threads():
    """Keep controller startup bounded if local resource sensors fail."""
    try:
        threads = snapshot()['controller_threads']
        if type(threads) is not int or not 1 <= threads <= 4:
            raise ValueError('Invalid controller thread count')
        return threads
    except (OSError, ValueError, TypeError, KeyError):
        return 1

def monitor(owner,stop,terminate):
    try:
        while not stop.wait(INTERVAL):
            with owner._lock:
                if owner._idle_stop is not stop or owner._disabled:
                    return
                if owner._busy:
                    continue
            current=effective_idle_policy(refresh=True)
            idle=current['idle_seconds']
            with owner._lock:
                if owner._idle_stop is not stop or owner._disabled:
                    return
                if owner._busy or time.monotonic()-owner._last_use<idle:
                    continue
                process = owner.process
                owner._retiring_process = process
                note=getattr(owner,'_note_worker_stop',None)
                if process is not None and callable(note):
                    note(process, 'adaptive_idle', idle_seconds=idle,
                         idle_reason=current.get('idle_reason'))
                owner._idle_stop=None
                if hasattr(owner,'_responses'):
                    owner._responses=None
            try:
                terminate(process)
            except Exception:
                # Keep the retiring worker owned; a later request or close can
                # make a bounded cleanup attempt instead of spawning another.
                return
            with owner._lock:
                if owner.process is process:
                    owner.process = None
                if owner._retiring_process is process:
                    owner._retiring_process = None
            return
    finally:
        with owner._lock:
            if owner._idle_stop is stop:
                owner._idle_stop=None

def cancel(owner):
    if owner._idle_stop is not None:
        owner._idle_stop.set()
        owner._idle_stop=None

def managed(terminate):
    def decorate(fn):
        @functools.wraps(fn)
        def invoke(owner,*args,**kwargs):
            with owner._lock:
                owner._busy+=1
            try:
                return fn(owner,*args,**kwargs)
            finally:
                with owner._lock:
                    owner._busy-=1
                    if (not owner._busy and not owner._disabled and owner.process is not None
                            and getattr(owner, '_retiring_process', None) is None):
                        owner._last_use=time.monotonic()
                        if owner._idle_stop is None:
                            stop=owner._idle_stop=threading.Event()
                            threading.Thread(target=monitor,args=(owner,stop,terminate),
                                             name='Herizon idle check',daemon=True).start()
        return invoke
    return decorate
