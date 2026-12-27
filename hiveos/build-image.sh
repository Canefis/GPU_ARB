#!/bin/bash
# Собирает из официального образа HiveOS образ, готовый под ноду Lium.
# Запуск (Ubuntu 22.04 или новее, x86_64):  sudo ./build-image.sh [-k ключ.pub] [-o hive-lium.img.zst]
# Готовый образ содержит ПО HiveOS: лицензия Hiveon запрещает его распространять.
set -euo pipefail

IMG_URL="https://download.hiveos.farm/history/2.4/hiveos-0.6-230-jammy@260708.img.xz"
IMG_SHA256="f3f10611247b62ce08b1083efd5bded499e53b6d6d8838429ae833a03ebc7fea"
KERNEL="6.14.0-hiveos"
DRIVER="580.178.04"
DRIVER_URL="http://download.hiveos.farm/drivers/NVIDIA-Linux-x86_64-$DRIVER.run"
IMG_SIZE="14G"

key="" out="hive-lium.img.zst"
while getopts "k:o:" opt; do
    case $opt in
        k) key=$OPTARG ;;
        o) out=$OPTARG ;;
        *) echo "usage: $0 [-k key.pub] [-o out.img.zst]" >&2; exit 2 ;;
    esac
done

[[ $EUID -eq 0 ]] || { echo "Нужен root: sudo $0" >&2; exit 1; }
[[ -z $key || -r $key ]] || { echo "Нет файла ключа: $key" >&2; exit 1; }

apt_need=()
for pair in curl:curl xz:xz-utils zstd:zstd sgdisk:gdisk growpart:cloud-guest-utils resize2fs:e2fsprogs; do
    command -v "${pair%:*}" >/dev/null || apt_need+=("${pair#*:}")
done
if ((${#apt_need[@]})); then
    apt-get update -qq
    apt-get install -y -qq "${apt_need[@]}"
fi

work=$(mktemp -d "${TMPDIR:-/var/tmp}/hive-build.XXXXXX")
mnt="$work/root"
loop=""
cleanup() {
    set +e
    mountpoint -q "$mnt" && umount -R -l "$mnt"
    [[ -n $loop ]] && losetup -d "$loop"
    rm -rf "$work"
}
trap cleanup EXIT

# Узлы разделов (loopNp4) появляются не везде, поэтому раздел подключается по смещению.
attach_root() {
    local first last
    first=$(sgdisk -i 4 "$1" | awk '/^First sector/{print $3}')
    last=$(sgdisk -i 4 "$1" | awk '/^Last sector/{print $3}')
    losetup -f --show -o $((first * 512)) --sizelimit $(((last - first + 1) * 512)) "$1"
}

echo "== 1/6 официальный образ HiveOS"
if [[ -n ${HIVE_XZ:-} ]]; then
    cp "$HIVE_XZ" "$work/hive.img.xz"
else
    curl -fL --retry 3 -o "$work/hive.img.xz" "$IMG_URL"
fi
echo "$IMG_SHA256  $work/hive.img.xz" | sha256sum -c -
xz -T0 -d "$work/hive.img.xz"
img="$work/hive.img"

echo "== 2/6 увеличиваю корневой раздел"
truncate -s "$IMG_SIZE" "$img"
sgdisk -e "$img" >/dev/null
growpart "$img" 4
loop=$(attach_root "$img")
e2fsck -fp "$loop" || (($? <= 1))
resize2fs "$loop"
mkdir "$mnt"
mount "$loop" "$mnt"

for d in dev dev/pts proc sys; do mount --bind "/$d" "$mnt/$d"; done
mount -t tmpfs tmpfs "$mnt/run"
mount -t tmpfs tmpfs "$mnt/tmp"
mv "$mnt/etc/resolv.conf" "$work/resolv.orig"
cp -L /etc/resolv.conf "$mnt/etc/resolv.conf"
printf '#!/bin/sh\nexit 101\n' >"$mnt/usr/sbin/policy-rc.d"
chmod +x "$mnt/usr/sbin/policy-rc.d"
# update-grub внутри chroot увидел бы диски сборочной машины, поэтому grub.cfg правится вручную.
cp "$mnt/boot/grub/grub.cfg" "$work/grub.cfg.orig"
mv "$mnt/usr/sbin/update-grub" "$work/update-grub"
ln -s /bin/true "$mnt/usr/sbin/update-grub"

in_img() {
    chroot "$mnt" /usr/bin/env DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a \
        PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin "$@"
}
apt_in_img() { in_img apt-get install -y -qq --ignore-hold --allow-change-held-packages "$@"; }

echo "== 3/6 ядро $KERNEL"
in_img apt-get update -qq || true
apt_in_img hiveos-kernel-6.14
[[ -f $mnt/boot/vmlinuz-$KERNEL && -f $mnt/boot/initrd.img-$KERNEL ]]
old=$(grep -oP -m1 'vmlinuz-\K[0-9.]+-hiveos' "$work/grub.cfg.orig")
sed -e "s/${old//./\\.}/$KERNEL/g" \
    -e '/^\s*linux\s.*vmlinuz/ s/$/ console=tty1 console=ttyS0,115200/' \
    "$work/grub.cfg.orig" >"$mnt/boot/grub/grub.cfg"

echo "== 4/6 драйвер NVIDIA $DRIVER (открытые модули ядра, RTX 20xx и новее)"
curl -fL --retry 3 -o "$mnt/root/nvidia.run" "$DRIVER_URL"
in_img sh /root/nvidia.run --accept-license --no-questions --ui=none --dkms \
    --no-opengl-files --no-install-compat32-libs \
    --kernel-name="$KERNEL" --kernel-module-type=open \
    --skip-module-load --no-x-check --no-nouveau-check
rm "$mnt/root/nvidia.run"
in_img dkms status -k "$KERNEL" | grep -q "nvidia.*$DRIVER.*installed"

echo "== 5/6 Docker и пакеты для установщика Lium"
apt_in_img ca-certificates curl git gnupg xfsprogs
install -d -m 755 "$mnt/etc/apt/keyrings"
curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o "$mnt/etc/apt/keyrings/docker.asc"
echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu jammy stable" \
    >"$mnt/etc/apt/sources.list.d/docker.list"
in_img apt-get update -qq || true
apt_in_img docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
in_img apt-mark hold docker-ce docker-ce-cli containerd.io docker-compose-plugin >/dev/null
in_img apt-get clean

echo "== 6/6 настройки и защита"
# X-сервер HiveOS для Lium считается посторонним процессом на карте, веб-консоль доступна арендатору.
for unit in hivex hive-ttyd unattended-upgrades apt-daily-upgrade.timer; do
    [[ $unit == *.timer ]] || unit="$unit.service"
    rm -f "$mnt"/etc/systemd/system/*.wants/"$unit" "$mnt/etc/systemd/system/$unit"
    ln -s /dev/null "$mnt/etc/systemd/system/$unit"
done
printf 'PasswordAuthentication no\nPermitRootLogin prohibit-password\n' >"$mnt/etc/ssh/sshd_config.d/00-keys-only.conf"
pw=$(head -c 24 /dev/urandom | base64)
printf 'root:%s\nuser:%s\n' "$pw" "$pw" | in_img chpasswd
if [[ -n $key ]]; then
    for d in "$mnt/root" "$mnt/home/user"; do
        install -d -m 700 "$d/.ssh"
        install -m 600 "$key" "$d/.ssh/authorized_keys"
    done
    chown -R --reference="$mnt/home/user" "$mnt/home/user/.ssh"
fi
# git clone репозитория Lium однажды завис по HTTP/2.
in_img git config --system http.version HTTP/1.1

rm "$mnt/usr/sbin/update-grub" "$mnt/usr/sbin/policy-rc.d" "$mnt/etc/resolv.conf"
mv "$work/update-grub" "$mnt/usr/sbin/update-grub"
mv "$work/resolv.orig" "$mnt/etc/resolv.conf"
df -h "$mnt" | tail -1
umount -R "$mnt"
e2fsck -fp "$loop" || (($? <= 1))
losetup -d "$loop"
loop=""

zstd -q -T0 -9 -f "$img" -o "$out"
[[ -n ${SUDO_UID:-} ]] && chown "$SUDO_UID:$SUDO_GID" "$out"
ls -lh "$out"
[[ -n $key ]] || echo "Ключ не задан: войти в систему можно только после flash-vast.sh, он добавит ключ сам."
echo BUILD-OK
