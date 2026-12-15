"""Unique disposable no-NIC VM; check guest outcomes, keep evidence, no deletion."""
import argparse
import hashlib
import json
import subprocess
import time
import uuid
from pathlib import Path


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1048576), b''):
            digest.update(block)
    return digest.hexdigest()


def validate_guest(report, firmware, source_sha256=None, models_sha256=None, controller_sha256=None):
    required = ('assets_verified', 'cpu_only', 'cited_answer_checked', 'autofill_checked', 'unsafe_intent_refused')
    ai = report.get('ai', {})
    if (report.get('state') != 'PASS' or report.get('firmware') != firmware
            or report.get('interfaces') != ['lo'] or report.get('container_detected') is not False
            or report.get('live_boot') is not True or report.get('selftest', {}).get('state') != 'PASS'
            or report.get('citations_checked') is not True or report.get('receipt_files_checked') is not True
            or ai.get('state') != 'PASS' or ai.get('trained_outputs_exercised') != (14 if controller_sha256 else 13)
            or ai.get('classifier_cases_passed') != 12
            or ai.get('trained_models_loaded') != 2 or any(ai.get(field) is not True for field in required)):
        raise ValueError('guest boot/model acceptance incomplete or inconsistent')
    if ((source_sha256 and report.get('source_inputs_sha256') != source_sha256)
            or (models_sha256 and ai.get('model_registry_sha256') != models_sha256)):
        raise ValueError('guest inputs do not match built source/model hashes')
    if controller_sha256:
        desktop = report.get('desktop_controller', {})
        checks = ('cpu_only', 'default_off_checked', 'actual_head_preview_checked',
                  'typed_read_checked', 'off_children_stopped', 'xfce4_session_present')
        if (desktop.get('state') != 'PASS' or desktop.get('controller_registry_sha256') != controller_sha256
                or any(desktop.get(key) is not True for key in checks)):
            raise ValueError('guest desktop/controller acceptance incomplete or mismatched')


def verify(iso, firmware, output, vbox):
    iso, output = Path(iso).resolve(strict=True), Path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    name = 'herizon-ai-' + firmware + '-' + uuid.uuid4().hex[:10]
    kernel, serial = output/(name+'-kernel.log'), output/(name+'-acceptance.log')
    identity = None
    def run(*args, check=True):
        result = subprocess.run([str(vbox), *map(str,args)], capture_output=True, text=True, timeout=90)
        if check and result.returncode:
            raise RuntimeError(result.stderr.strip())
        return result.stdout
    outcome = dict(state='FAIL', vm=name, firmware=firmware, vm_created_by_this_run=False)
    try:
        created = run('createvm','--name',name,'--ostype','Debian_64','--register','--basefolder',output/'machines')
        import re
        identity = re.search(r'UUID: ([0-9a-f-]+)', created).group(1)
        outcome.update(vm_uuid=identity, vm_created_by_this_run=True)
        run('modifyvm',identity,'--memory','4096','--cpus','4','--vram','16','--graphicscontroller','vmsvga',
            '--firmware',firmware,'--nic1','none','--nic2','none','--nic3','none','--nic4','none',
            '--boot1','dvd','--boot2','none','--boot3','none','--boot4','none','--audio-driver','none',
            '--uart1','0x3F8','4','--uartmode1','file',kernel,'--uart2','0x2F8','3','--uartmode2','file',serial)
        run('storagectl',identity,'--name','IDE','--add','ide')
        run('storageattach',identity,'--storagectl','IDE','--port','0','--device','0','--type','dvddrive','--medium',iso)
        outcome['iso_sha256'] = sha256_file(iso)
        run('startvm',identity,'--type','headless')
        started = time.monotonic(); report = None
        while time.monotonic()-started < 600:
            if serial.exists():
                content = serial.read_text(encoding='utf-8',errors='replace')
                for line in content.splitlines():
                    if 'HERIZON_ACCEPTANCE_JSON=' in line:
                        try:
                            report = json.loads(line.split('HERIZON_ACCEPTANCE_JSON=',1)[1])
                        except json.JSONDecodeError:
                            continue
            if report is not None:
                break
            print(f'{firmware}: waiting for real guest acceptance ({int(time.monotonic()-started)}s)', flush=True)
            time.sleep(10)
        if report is None:
            raise TimeoutError('guest acceptance missing; inspect serial/kernel logs')
        (output/(firmware+'-guest-acceptance.json')).write_text(json.dumps(report,indent=2)+'\n')
        run('controlvm',identity,'screenshotpng',output/(firmware+'-console.png'),check=False)
        controller_registry = output/'controller-registry.json'
        validate_guest(report,firmware,sha256_file(output/'source-inputs.json'),sha256_file(output/'model-registry.json'),
                       sha256_file(controller_registry) if controller_registry.is_file() else None)
        outcome.update(state='PASS', elapsed_seconds=time.monotonic()-started, guest_checks='all required outcomes observed')
    except Exception as exc:
        outcome['reason']=str(exc)
    finally:
        if identity:
            run('controlvm',identity,'poweroff',check=False)
            outcome['vm_stopped']='VMState="poweroff"' in run('showvminfo',identity,'--machinereadable',check=False)
        (output/(firmware+'-verification.json')).write_text(json.dumps(outcome,indent=2)+'\n')
    print(json.dumps(outcome),flush=True)
    return 0 if outcome['state']=='PASS' and outcome.get('vm_stopped') else 1


if __name__=='__main__':
    parser=argparse.ArgumentParser(); parser.add_argument('--iso',required=True,type=Path)
    parser.add_argument('--firmware',choices=['bios','efi'],required=True); parser.add_argument('--output',required=True,type=Path)
    parser.add_argument('--vbox',type=Path,default=Path(r'C:\Program Files\Oracle\VirtualBox\VBoxManage.exe'))
    args=parser.parse_args(); raise SystemExit(verify(args.iso,args.firmware,args.output,args.vbox))
