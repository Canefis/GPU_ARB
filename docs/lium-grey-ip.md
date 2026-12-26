# Свои видеокарты на Lium.io с серым IP

Lium нужен публичный IPv4: валидатор и арендаторы сами подключаются к ноде. Если у вас серый адрес, трафик можно принять на дешёвом VPS и передать на свой компьютер через туннель WireGuard. Схему с промежуточным VPS [упоминает документация Lium](https://docs.lium.io/providers/portal/managing-nodes) («relay, port-forwarding VPS or CGNAT»).

```
валидатор и арендаторы -> VPS (белый IP) -> WireGuard -> ваш компьютер с GPU
```

Исходящий трафик компьютера (скачивание образов и моделей) идёт напрямую через вашего провайдера, VPS он не нагружает.

## 0. Нужен ли вам VPS

Сравните адрес WAN в настройках роутера с ответом команды:

```bash
curl -4 ifconfig.me
```

| Что видите | Что делать |
|---|---|
| Адреса совпадают | IP уже белый. Пробросьте на роутере TCP 8080, 2200 и 40000–40050 на компьютер. Нужны только разделы 1, 3 (команда без `--ip`), 5 и 6 |
| Адреса разные, провайдер продаёт белый IP | Купите его и сделайте то же, что в строке выше |
| Адреса разные, белый IP не дают | Делайте всё по порядку |

## 1. Что понадобится

Компьютер с видеокартами:

- Ubuntu 24.04 или 26.04, либо 22.04 с ядром HWE, на железе или в ВМ с проброшенными картами. Windows и WSL не подходят.
- Драйвер NVIDIA (`nvidia-smi` работает) и Docker.
- Все карты одной модели и заняты только Lium.
- От 8 ГБ RAM и 150 ГБ диска, интернет от 100 Мбит/с.
- Для оплаты за простой (тариф Secure): диск от 1,5 × суммарной памяти карт, RAM от 0,5 × этой памяти.

VPS:

- Ubuntu с белым IPv4, доступ root.
- Канал от 100 Мбит/с и большой лимит трафика: всё, что арендатор загружает и скачивает через SSH и порты пода, идёт через VPS.
- Ближе к вам географически.
- Порты 8080, 2200 и 40000–40050 на нём не заняты своими службами.

Аккаунт: регистрация на [provider.lium.io/signup](https://provider.lium.io/signup) по почте или через Google. Кошелёк Bittensor для этого пути не нужен. Для выплат добавьте адрес USDT в Settings → Payout.

## 2. Туннель WireGuard

### 2.1. Ключи (на VPS и на компьютере)

```bash
sudo apt update && sudo apt install -y wireguard
(umask 077; wg genkey | tee private.key | wg pubkey > public.key)
cat private.key public.key
```

### 2.2. VPS: `/etc/wireguard/wg0.conf`

Узнайте имя внешнего интерфейса командой `ip route get 1.1.1.1` (слово после `dev`). Если это не `eth0`, замените `eth0` во всех строках.

<!-- vps-config -->
```ini
[Interface]
Address = 10.66.0.1/24
ListenPort = 51820
PrivateKey = <приватный ключ VPS>

PostUp = sysctl -w net.ipv4.ip_forward=1
PostUp = iptables -t nat -A PREROUTING -i eth0 -p tcp --dport 8080 -j DNAT --to-destination 10.66.0.2
PostUp = iptables -t nat -A PREROUTING -i eth0 -p tcp --dport 2200 -j DNAT --to-destination 10.66.0.2
PostUp = iptables -t nat -A PREROUTING -i eth0 -p tcp --dport 40000:40050 -j DNAT --to-destination 10.66.0.2
PostUp = iptables -t nat -A POSTROUTING -o wg0 -j MASQUERADE
PostUp = iptables -I FORWARD -i eth0 -o wg0 -j ACCEPT
PostUp = iptables -I FORWARD -i wg0 -o eth0 -j ACCEPT

PostDown = iptables -t nat -D PREROUTING -i eth0 -p tcp --dport 8080 -j DNAT --to-destination 10.66.0.2
PostDown = iptables -t nat -D PREROUTING -i eth0 -p tcp --dport 2200 -j DNAT --to-destination 10.66.0.2
PostDown = iptables -t nat -D PREROUTING -i eth0 -p tcp --dport 40000:40050 -j DNAT --to-destination 10.66.0.2
PostDown = iptables -t nat -D POSTROUTING -o wg0 -j MASQUERADE
PostDown = iptables -D FORWARD -i eth0 -o wg0 -j ACCEPT
PostDown = iptables -D FORWARD -i wg0 -o eth0 -j ACCEPT

[Peer]
PublicKey = <публичный ключ компьютера>
AllowedIPs = 10.66.0.2/32
```

В файрволе VPS и в панели хостера откройте UDP 51820 и TCP 8080, 2200, 40000–40050.

### 2.3. Компьютер: `/etc/wireguard/wg0.conf`

<!-- node-config -->
```ini
[Interface]
Address = 10.66.0.2/24
PrivateKey = <приватный ключ компьютера>

[Peer]
PublicKey = <публичный ключ VPS>
Endpoint = <IP VPS>:51820
AllowedIPs = 10.66.0.1/32
PersistentKeepalive = 25
```

### 2.4. Запуск (на обеих машинах)

```bash
sudo chmod 600 /etc/wireguard/wg0.conf
sudo systemctl enable --now wg-quick@wg0
sudo wg show
```

В выводе `wg show` должна появиться строка `latest handshake`.

### 2.5. Проверка портов до установки Lium

На компьютере:

```bash
python3 -m http.server 8080 --directory "$(mktemp -d)"
```

С другой сети (например, телефон без домашнего Wi-Fi) откройте `http://<IP VPS>:8080/`. Должен появиться пустой список файлов. Затем остановите сервер (Ctrl+C), иначе установщик увидит занятый порт. Так же можно проверить порт 40000.

## 3. Установка ноды

На [provider.lium.io](https://provider.lium.io) нажмите **Add Node**, выберите тариф и нажмите **Generate command**. В команде будет токен, он действует час. На компьютере выполните, добавив два последних параметра:

```bash
cd ~
curl -fsSL https://lium.io/mine.sh | bash -s -- --register <token> --ip <IP VPS> --renting-port-range 40000-40050
```

Со схемой через VPS `--ip` обязателен: без него установщик зарегистрирует адрес вашего провайдера, до которого снаружи не достучаться.

## 4. Обязательная правка для туннеля

```bash
printf '\nEXECUTOR_SSH_SOURCE_PIN=false\nEXECUTOR_SSH_SOURCE_LIMITS=false\n' >> ~/compute-subnet/neurons/executor/.env
cd ~/compute-subnet/neurons/executor && docker compose up -d --force-recreate
```

VPS подменяет адрес отправителя (`MASQUERADE`), поэтому нода видит все подключения с 10.66.0.1. Без этой правки валидатор может не войти по SSH. Минус: ключи валидатора перестают быть привязаны к его IP, защита слабее.

## 5. Проверка

С другой сети:

```bash
curl -m 10 -X POST http://<IP VPS>:8080/ping -H 'content-type: application/json' -d '{}'
nc -vz -w 5 <IP VPS> 2200
```

В портале нода сначала в статусе **VALIDATION PENDING**, затем **AVAILABLE**: обычно примерно через 5 минут, иногда до 40.

## 6. Тариф и штрафы

- Начните со **Spot** (стоит по умолчанию): за простой не платят.
- **Secure** платит за простой (нужен подключённый Discord), но за сорванную аренду берёт стоимость 24 часов этой аренды, и все выплаты за аренду идут в счёт долга, пока он не погашен. Обрыв домашнего интернета, света или VPS может стоить именно столько. [Подробнее](https://docs.lium.io/providers/rewards/penalties).

## 7. Если не работает

| Признак | Что проверить |
|---|---|
| Нет `latest handshake` | UDP 51820 в файрволе VPS и хостера, ключи не перепутаны местами, `Endpoint` на компьютере |
| Туннель есть, порт снаружи не отвечает | Имя интерфейса в правилах VPS, файрвол хостера, запущен ли сервис на компьютере |
| `EXECUTOR_SSH_UNREACHABLE` | Выполнен ли раздел 4, открыт ли порт 2200 |
| `INSUFFICIENT_PORTS` | Открыты и проброшены минимум 3 порта из 40000–40050 |
| Нода в статусе OFFLINE | `sudo wg show` на обеих машинах, затем `curl` из раздела 5 |

## Несколько компьютеров за одним VPS

Каждому нужен свой адрес в туннеле и свои порты, например для второго: `10.66.0.3`, порты 8081, 2201 и 41000–41100. На VPS добавьте для него `[Peer]` и правила DNAT, а при установке передайте `--external-port 8081 --ssh-port 2201 --renting-port-range 41000-41100`.

## Что проверено

Проверено 26.12.2026:

- Конфиги из разделов 2.2 и 2.3 подняты на тестовом стенде с NAT между компьютером и VPS: порты 8080, 2200 и 40000–40050 доходят до компьютера.
- Флаги `--ip`, `--ssh-port`, `--renting-port-range` есть в `lium.io` 0.56.4.

Не проверено на настоящей ноде с GPU: установка Lium и прохождение валидатора через такой туннель. Разделы об установке, тарифах и требованиях составлены по документации и коду Lium, условия у них меняются.
