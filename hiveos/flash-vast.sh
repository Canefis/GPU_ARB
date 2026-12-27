#!/bin/bash
# Заменяет систему на виртуальной машине Vast.ai образом HiveOS из build-image.sh.
# Запуск на самой VM от root:  ./flash-vast.sh /root/hive-lium.img.zst --yes
# Диск VM стирается целиком. SSH-ключи VM и порты Vast переносятся в новую систему.
set -euo pipefail

img=${1:-}
[[ -r $img && ${2:-} == --yes ]] || { echo "usage: $0 hive-lium.img.zst --yes" >&2; exit 2; }
[[ $EUID -eq 0 ]] || { echo "Нужен root" >&2; exit 1; }
[[ -b /dev/vda && -d /sys/firmware/efi ]] || { echo "Ожидается VM с диском /dev/vda и загрузкой UEFI" >&2; exit 1; }
if command -v docker >/dev/null && docker ps --format '{{.Names}}' 2>/dev/null | grep -qE '^pod_'; then
    echo "На ноде идёт аренда, прошивать нельзя" >&2
    exit 1
fi
[[ -s /root/.ssh/authorized_keys ]] || { echo "Нет /root/.ssh/authorized_keys: после прошивки не войти" >&2; exit 1; }

export DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a
apt-get update -qq
apt-get install -y -qq busybox-static zstd gdisk >/dev/null

size=$(zstd -lv "$img" 2>&1 | sed -n 's/.*Decompressed Size.*(\([0-9]*\) B).*/\1/p')
[[ -n $size ]] || { echo "Не удалось узнать размер образа" >&2; exit 1; }
mem_kb=$(awk '/MemAvailable/{print $2}' /proc/meminfo)
((mem_kb * 1024 > size + 4 * 1024 ** 3)) || { echo "Мало памяти: образ $((size >> 30)) ГБ не помещается в RAM" >&2; exit 1; }
mount -o remount,size=$((size + 1024 ** 3)) /dev/shm

echo "== распаковываю образ в память"
zstd -q -d -f "$img" -o /dev/shm/hive.img

echo "== переношу ключи и порты"
first=$(sgdisk -i 4 /dev/shm/hive.img | awk '/^First sector/{print $3}')
mnt=$(mktemp -d)
mount -o loop,offset=$((first * 512)) /dev/shm/hive.img "$mnt"
for d in "$mnt/root" "$mnt/home/user"; do
    install -d -m 700 "$d/.ssh"
    cat /root/.ssh/authorized_keys >>"$d/.ssh/authorized_keys"
    chmod 600 "$d/.ssh/authorized_keys"
done
chown -R --reference="$mnt/home/user" "$mnt/home/user/.ssh"
grep -E '^(export )?(PUBLIC_IPADDR|VAST_[A-Z0-9_]+)=' /etc/environment >"$mnt/root/vast.env" || true
umount "$mnt"
sync

cp /bin/busybox /dev/shm/busybox
cat >/dev/shm/flash.sh <<'EOF'
#!/dev/shm/busybox sh
# Корень замораживается, иначе старая ext4 успевает переписать суперблок поверх образа.
bb=/dev/shm/busybox
$bb sync
$bb fsfreeze --freeze / || exit 1
$bb dd if=/dev/shm/hive.img of=/dev/vda bs=16M conv=fsync
$bb reboot -f -n
EOF

systemctl stop docker docker.socket containerd 2>/dev/null || true
swapoff -a
setsid /dev/shm/busybox sh /dev/shm/flash.sh </dev/null >/dev/shm/flash.log 2>&1 &
echo "Прошивка запущена. Если через 3 минуты HiveOS не отвечает по SSH, нажмите Reboot у машины в панели Vast."
