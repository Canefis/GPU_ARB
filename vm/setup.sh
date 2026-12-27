#!/bin/bash
# Ядро и драйвер для ноды Lium на VM Vast (Ubuntu 22.04).
# Автообновления выключены: unattended-upgrades обновляет Docker прямо под идущей арендой.
systemctl disable --now apt-daily-upgrade.timer unattended-upgrades >/dev/null 2>&1
trap "apt-mark hold docker.io containerd docker-compose-v2 >/dev/null 2>&1" EXIT
set -ex
export DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a
while fuser /var/lib/dpkg/lock-frontend >/dev/null 2>&1; do sleep 5; done
apt-get purge -y -qq 'nvidia-driver-535*' 'nvidia-dkms-535*' 'nvidia-kernel-*535*' 'libnvidia-*535*' 'nvidia-compute-utils-535*' 'nvidia-utils-535*' 'xserver-xorg-video-nvidia-535*' 'nvidia-firmware-535*' || true
apt-get update -qq
apt-get install -y -qq linux-generic-hwe-22.04
apt-get install -y -qq nvidia-driver-595-server-open nvidia-utils-595-server
echo SETUP-OK
