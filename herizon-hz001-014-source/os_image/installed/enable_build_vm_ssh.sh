#!/bin/bash
# One disposable live guest only; never included in the production filesystem.
set -euo pipefail
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
[[ $(id -u) == 0 && $(systemd-detect-virt) == oracle ]] || exit 2
[[ $(lsblk -dn -o SERIAL /dev/sda) == VB1492fc1e-8ce0d12c ]] || exit 2
mkdir -p /etc/ssh/sshd_config.d /home/herizon/.ssh
printf 'PasswordAuthentication no\nKbdInteractiveAuthentication no\nPermitRootLogin no\nAllowUsers herizon\n' > /etc/ssh/sshd_config.d/90-herizon-vm.conf
curl --fail http://10.0.2.2:61390/vm-operator.pub -o /home/herizon/.ssh/authorized_keys
chown -R herizon:herizon /home/herizon/.ssh
chmod 700 /home/herizon/.ssh
chmod 600 /home/herizon/.ssh/authorized_keys
apt-get update --error-on=any
DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends e2fsprogs openssh-server
systemctl start ssh
echo HERIZON_VM_SSH_READY
