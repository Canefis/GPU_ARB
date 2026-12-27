#!/bin/bash
# usage: lium_install.sh PRICE_PER_GPU   (токен регистрации лежит в /root/reg.tok)
. /etc/environment
cd /root
export HOME=/root
ports=""
for i in 03 04 05 06 07 08 09 10 11 12; do
  v=VAST_TCP_PORT_700$i
  [ -n "${!v}" ] && ports="$ports${ports:+,}${!v}"
done
curl -fsSL https://lium.io/mine.sh | bash -s -- --register "$(cat /root/reg.tok)" --auto --price "$1" \
  --ip "$PUBLIC_IPADDR" --external-port "$VAST_TCP_PORT_70001" --ssh-port "$VAST_TCP_PORT_70002" \
  --renting-port-range "$ports"
echo "EXIT $?"
rm -f /root/reg.tok
