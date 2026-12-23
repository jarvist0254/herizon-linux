import subprocess,inspect
from li import assistance_apps
assert '"/usr/bin/systemd-run", "--user", "--scope"' in inspect.getsource(assistance_apps)
a=subprocess.run(['systemctl','--user','show-environment'],stdout=subprocess.DEVNULL,capture_output=False)
print('systemctl --user show-environment',a.returncode)
assert a.returncode!=0
