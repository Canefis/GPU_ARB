# Автопилот: Vast → Lium с подтверждением в Telegram

`autopilot.py` раз в 15 минут ищет машины on-demand на Vast и сравнивает их со ставками Lium Spot. Про выгодную пишет в Telegram. Арендует только после кнопки «Арендовать», дальше сам ставит драйвер и ноду Lium, следит и отключает по сроку.

| Что делает сам | Что только после кнопки |
|---|---|
| Поиск, настройка машины, слежение | Аренда |
| Отключение по сроку, при сбое настройки и остановке машины | Продление на следующий срок |

Майнинг в простое настраивается один раз в портале Lium (Default Jobs → Pearl Mining, назначить на новые ноды).

## Что нужно

- Небольшой VPS с Linux (Ubuntu 24.04), который не выключается. GPU не нужна.
- Ключ API Vast и ключ Lium Provider API.
- Telegram-бот: создайте у [@BotFather](https://t.me/BotFather) и получите токен. Напишите боту любое сообщение, затем откройте `https://api.telegram.org/bot<токен>/getUpdates` и возьмите `chat.id`. Это `TELEGRAM_CHAT_ID`, нужен личный чат.

## Установка

```bash
sudo apt update && sudo apt install -y git python3-requests openssh-client
sudo git clone https://github.com/Canefis/GPU_ARB /opt/GPU_ARB
sudo ssh-keygen -t ed25519 -N "" -f /root/.ssh/id_ed25519
sudo install -m 600 /opt/GPU_ARB/deploy/autopilot.env.example /etc/gpu_arb.env
sudo nano /etc/gpu_arb.env          # ключи и лимиты
sudo cp /opt/GPU_ARB/deploy/autopilot.service /etc/systemd/system/
sudo systemctl enable --now autopilot
journalctl -u autopilot -f
```

Проверить поиск без аренды и без Telegram: `VAST_API_KEY=... python3 autopilot.py scan`.

## Команды в Telegram

- `/scan` — три лучшие машины прямо сейчас, даже если они в минус.
- `/status` — ваши машины и кнопка «Отключить».
- `/price <id> <цена>` — цена ноды на Lium за карту.

## Как считается выгода

`(ставка Spot × 0.95 × занятость + простой × (1 − занятость)) × 0.95 − цена Vast`. Ставка и занятость берутся средние по Lium, они не гарантированы. Простой по умолчанию 0: Lium платит за него на Spot только под своим Default Job, а свой доход от Pearl впишите в `IDLE_USD_PER_GPU_HOUR`. Трафик Vast в расчет не входит.

Выгодных предложений on-demand бывает мало, бот может долго молчать.

## Риски

- Если VPS выключится, арендованная машина продолжит списывать деньги. Держите на Vast небольшой баланс без автопополнения.
- Бот видит только машины, которые арендовал сам (`STATE_DIR/state.json`).
- Vast может счесть пересдачу нарушением условий, а при пополнении картой запрещает майнинг.

## Тесты

```bash
python3 -m unittest discover -s tests
```
