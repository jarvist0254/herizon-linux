export PATH=/usr/sbin:/usr/bin:/bin:/sbin
mountpoint -q /proc || mount -t proc proc /proc
mountpoint -q /sys || mount -t sysfs sys /sys
modprobe virtio_console
echo "QA kernel $(uname -r)"
ls -l /dev/vport* /lib/modules/
dpkg-query -W herizon-runtime herizon-system
command -v bwrap prlimit xdotool xprop xfce4-terminal mousepad python3
for i in $(seq 40); do test -c /dev/vport0p1 && break; sleep .25; done
python3 -B /p0/guest.py </dev/null >/p0/guest.log 2>&1 &
sleep 1
cat /p0/guest.log
exec /sbin/init
