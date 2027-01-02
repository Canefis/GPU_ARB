---
name: rent-lium-node
description: Rent a Vast.ai or OctaSpace GPU VM and install it as a Lium provider node. Use this whenever the user asks to rent a rig, put a machine on Lium, change Spot or Secure, or fix ports on a rented node.
---

# Аренда GPU и установка на Lium

Читать этот файл до аренды и до любой команды `lium mine`. Порты брать только из живой карты проброса. Не подставлять 8080, 2200 и 40000 как публичные порты, пока карта это не подтвердила.

Секреты не печатать: ключи API, register token, SSH private key, пароли веб-терминала, Jupyter token. Ключи лежат в `GPU_VAST`, `GPU_lium`, `OCTA_API`. Civo не арендовать.

## Порты

У каждого проброса два числа:

- порт VM: куда провайдер доставляет трафик внутри машины, на нём должен слушать Lium;
- публичный порт: его видят портал, валидатор и арендатор.

`EXTERNAL_PORT` в `.env` executor — это публичный порт. Регистрация читает именно его. Docker по умолчанию публикует `${EXTERNAL_PORT}:8080`. Если провайдер ведёт публичный порт на другой порт VM, этот publish неверный.

Проверенные случаи:

| Машина | Порт VM executor | Публичный порт | Что слушает Docker |
|---|---|---|---|
| Vast 2× RTX 3060 | 28676 | 28676 | 28676, порты совпали |
| Octa RTX 5090 | 8080 | 51943 | порт VM 8080, в портале 51943 |
| Vast GTX 1660 SUPER | 8080 | 64625 | порт VM 8080, в портале 64625 |

Порядок:

1. После загрузки VM снять карту: `python3 scripts/lium_port_plan.py vast <id>` либо `env` по файлу с `VAST_TCP_PORT_*` или `OCTA_PORT_*`. Если в карте нет портов VM 8080 и 2200, роли не угадывать по порядку номеров: задать их явно командой `pairs`.
2. SSH для управления — проброс порта VM 22. Это не SSH Lium.
3. В `lium mine` передавать публичный executor как `--external-port`, порт VM для SSH Lium как `--ssh-port`, публичный SSH Lium как `--ssh-public-port`, аренду как `--renting-port-mappings '[[порт_VM,публичный],...]'`.
4. Не передавать `--port`. Актуальный CLI понимает `--internal-port`. Неизвестный `--port` уходит в preflight, проверка падает с `unrecognized arguments: --port`.
5. Сразу после установки смотреть `docker ps`. Executor должен быть опубликован на порту VM из карты. Если опубликован публичный порт, а провайдер ведёт его на другой порт VM: оставить `EXTERNAL_PORT` публичным и переопубликовать executor на порт VM. Compose лежит у runner: `/root/executor/docker-compose.yml` внутри `executor-executor-runner-1`, строка `${EXTERNAL_PORT}:${INTERNAL_PORT}` меняется на `<порт VM>:${INTERNAL_PORT}`. Публичный порт можно оставить вторым publish, чтобы локальные проверки на `EXTERNAL_PORT` продолжали отвечать. Порт VM в портал не регистрировать. Переадресацию iptables вместо publish не оставлять: после перезагрузки или обновления runner она пропадает.
6. Нода не установлена, пока снаружи `GET http://IP:публичный_порт/miner-identity?nonce=` из 32 hex-символов не вернул 200. Локальный ответ на публичном порту VM этого не доказывает: снаружи трафик приходит на порт VM.

`--renting-port-range` годится только когда порт VM и публичный порт совпадают. Иначе пары `[порт VM, публичный порт]`.

## Аренда Vast

- Список машин: `GET https://console.vast.ai/api/v1/instances/`. Путь `/api/v0/instances/` отвечает 410.
- Создание: `PUT https://console.vast.ai/api/v0/asks/{offer_id}/`, `vm: true`, образ `docker.io/vastai/kvm:ubuntu_terminal`, `runtype: ssh_direct`, диск не меньше 150 ГБ. Для запаса под свободное место Lium лучше 200 ГБ. Диск после создания не увеличить. Том к Vast VM не подключается.
- Брать on-demand. Interruptible для Secure не подходит.
- В env создания запросить порты `8080`, `2200` и `40000`–`40007`. После загрузки всё равно перечитать фактическую карту: Vast может выдать другие номера.
- Один SSH-ключ на все арендованные Vast VM. Публичный ключ добавить в аккаунт и на instance. На уже запущенной VM гостевой `authorized_keys` обновляется после reboot.
- Если `apt` падает на `update-info-dir`, проверить `/etc/environment`: Vast иногда пишет туда многострочный ключ. Нужны однострочные `KEY="value"`, затем `dpkg --configure -a`.
- Драйвер ниже `580.178.04` обновить внутри VM и перезагрузить до установки Lium. Ubuntu 22.04 нужен с ядром HWE, иначе 24.04.
- Уничтожать или пересоздавать VM только после явного согласия. На машине может уже стоять Lium.

## Аренда OctaSpace

При создании запросить порты `8080`, `2200` и `40000`–`40007`. На VM карта лежит в `OCTA_PORT_<порт VM>=<публичный порт>`. Octa обычно ведёт публичный порт на 8080, 2200 и 40000 внутри VM, поэтому после `lium mine` почти всегда нужна переопубликация executor на порт VM.

До `lium mine` проверить исходящий HTTPS из Docker, не только с самой VM. На Octa RTX 4090 `curl` с хоста открывал Hugging Face и PyPI, а контейнер на bridge и sysbox обрывался по таймауту. VerifyX тогда падает на range probe или download, хотя порты executor уже отвечают снаружи.

Проверка:

```bash
curl -4 -sS -m 12 -o /dev/null -w '%{http_code}\n' https://1.1.1.1
docker run --rm --network bridge curlimages/curl:8.11.1 -4 -sS -m 12 -o /dev/null -w '%{http_code}\n' https://1.1.1.1
```

Если sysbox уже стоит, ту же команду повторить с `--runtime=sysbox-runc`.

Если хост отвечает, а контейнер нет, снять `tcpdump` на внешнем интерфейсе. На этой Octa после Client Hello приходил пакет с пустыми TCP-флагами, TTL 255 и верной контрольной суммой. Сокет хоста его пропускал, а соединение из Docker VM сбрасывала через RST. Отключение GRO это не чинило.

Рабочее правило — отбросить такие пакеты до conntrack:

```bash
iptables -t raw -C PREROUTING -p tcp --tcp-flags ALL NONE -j DROP 2>/dev/null || \
  iptables -t raw -I PREROUTING -p tcp --tcp-flags ALL NONE -j DROP
```

Правило сохранить сервисом, который поднимается до Docker, иначе после перезагрузки VerifyX снова упадёт:

```bash
cat > /etc/systemd/system/drop-null-tcp.service << 'EOF'
[Unit]
Description=Drop TCP packets with no flags
After=network-pre.target
Before=docker.service

[Service]
Type=oneshot
ExecStart=/bin/sh -c '/usr/sbin/iptables -t raw -C PREROUTING -p tcp --tcp-flags ALL NONE -j DROP 2>/dev/null || /usr/sbin/iptables -t raw -I PREROUTING -p tcp --tcp-flags ALL NONE -j DROP'
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable --now drop-null-tcp.service
```

После правила контейнерный `curl` должен вернуть код ответа. `lium mine` запускать только после этой проверки. Публичный IP Octa не сканировать: на одном адресе могут висеть несколько арендованных VM.

## Установка Lium

Токен: `POST https://provider-api.lium.io/executors/register-token?tier=secure` или `tier=spot`. Токен лежит в `data.token`, живёт около часа. Сохранить в файл `600`, на VM не печатать, после запуска удалить.

```bash
lium mine --auto --register "$TOKEN" --price <цена> \
  --ip <публичный IP> --internal-port 8080 --external-port <публичный executor> \
  --ssh-port <порт VM для SSH Lium> --ssh-public-port <публичный SSH Lium> \
  --renting-port-mappings '[[порт VM,публичный],...]'
```

Цену и тариф брать из просьбы пользователя. Установка идёт в фоне, лог перед показом очищать от токена. Если VerifyX пишет `Range probe failed` или `Download request failed`, сначала повторить проверку HTTPS из Docker выше, а не пересоздавать VM.

После установки проверить через API `GET https://provider-api.lium.io/executors?all=true`: нода есть, тариф и цена те, `listing_state` = `listed`, статус `AVAILABLE`. `executor_ip_port` должен совпасть с публичным портом executor.

## Secure и простой

- Оплата за простой на Secure нужна для ступени 1 GPU и 8 GPU. Для 2–7 GPU нужен GPU splitting с минимумом 1.
- Splitting требует Docker overlay2 на XFS с pquota. После переноса данных должно остаться не меньше 100 ГиБ свободно. Сначала `lium gpu-splitting check`. Если проверка не проходит, тариф сам по себе не переключать и диск не выдумывать.
- Свой Pearl на GTX 16 почти ничего не даёт. Настоящий пул — Kryptex, не локальная заглушка.
- Pearl, майнер и Default Job не запускать на GPU в обход Lium: проверка снимет оплату.

Подробности тарифов и серого IP: `docs/lium-grey-ip.md`. HiveOS: `docs/lium-hiveos.md`.
