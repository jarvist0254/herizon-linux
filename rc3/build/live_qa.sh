#!/bin/bash
set -euo pipefail
test "$(id -u)" = 1000
test "$USER" = herizon
test -z "$(ls /sys/class/net | grep -vx lo || true)"
test "$(findmnt -n -o FSTYPE /)" = overlay
cd /tmp/p0
test "$(findmnt -n -o LABEL /media/herizon/P0QA)" = P0QA
dest=/media/herizon/P0QA
mkdir outputs
pack() {
  tar czf "$dest/out.tgz" outputs
  sync
}
trap pack EXIT
export PYTHONDONTWRITEBYTECODE=1
echo "Checking the live ISO files as $USER"
bash check.sh >outputs/live-proof.log 2>&1 || tail -12 outputs/live-proof.log
tail -1 outputs/live-proof.log
test -r /opt/herizon/controller/Qwen3-0.6B-Q8_0.gguf
python3 -c 'import gi,pexpect,PIL'
command -v xdotool
herizon --status | tee outputs/cold-status.log
systemctl --user set-environment HERIZON_CHAT_METRICS=1
systemctl --user restart herizon-assistance.service
systemctl --user is-active herizon-assistance.service
echo "Desktop trial starting..."
python3 -Bu gui_e2e.py gui-live.json /tmp/gui-livegui16 >outputs/gui.log 2>&1 || tail -8 outputs/gui.log
cp -r /tmp/gui-livegui16 outputs/
tail -1 outputs/gui.log
echo "Terminal trial starting..."
python3 -Bu pty_chat.py tty-live.json /tmp/chat-liveterm16 >outputs/tty.log 2>&1 || tail -8 outputs/tty.log
cp -r /tmp/chat-liveterm16 outputs/
tail -1 outputs/tty.log
journalctl --user --no-pager -u herizon-assistance.service -o cat | grep '^Herizon request ' > outputs/requests.log || true
systemctl --user unset-environment HERIZON_CHAT_METRICS
echo "P0 live capture finished"
