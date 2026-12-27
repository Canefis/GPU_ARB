"""Автопилот: ищет машины на Vast, предлагает их в Telegram и сдает на Lium.

Деньги тратит только после нажатия кнопки: аренда и продление. Отключает по сроку сам.
Настройки и запуск: docs/autopilot.md.
"""
import json, os, re, secrets, shlex, subprocess, sys, time
from pathlib import Path

import requests

import gpu_scanner as scanner

ROOT = Path(__file__).resolve().parent
VAST = "https://console.vast.ai/api"
LIUM = "https://provider-api.lium.io"
IMAGE = "docker.io/vastai/kvm:ubuntu_terminal"
VM_PORTS = range(70001, 70013)
VM_DISK_GB = 200
PROPOSAL_TTL = 15 * 60
SKIP_COOLDOWN = 6 * 3600
LIVE_CHECK_EVERY = 5 * 60
# сколько минут шаг настройки может идти, прежде чем машина будет отключена
STEP_LIMITS = {"renting": 10, "booting": 30, "setup": 45, "rebooting": 20, "installing": 75}
FIX_ENVIRONMENT = r"""sed -i -E 's/^([A-Za-z_][A-Za-z0-9_]*)=([^"\x27].*[[:space:]].*)$/\1="\2"/' /etc/environment"""


def log(*args):
    print(time.strftime("%F %T"), *args, flush=True)


class Config:
    def __init__(self, env=os.environ):
        self.vast_key = env.get("VAST_API_KEY") or env.get("GPU_VAST", "")
        self.lium_key = env.get("LIUM_API_KEY") or env.get("GPU_lium", "")
        self.tg_token = env.get("TELEGRAM_BOT_TOKEN", "")
        self.tg_chat = str(env.get("TELEGRAM_CHAT_ID", ""))
        self.ssh_key = os.path.expanduser(env.get("SSH_KEY", "~/.ssh/id_ed25519"))
        self.state_dir = Path(os.path.expanduser(env.get("STATE_DIR", "~/.gpu_arb")))
        self.hours = float(env.get("RENT_HOURS", 24))
        self.max_machines = int(env.get("MAX_MACHINES", 1))
        self.max_usd_hour = float(env.get("MAX_USD_PER_HOUR", 1.5))
        self.min_profit_day = float(env.get("MIN_PROFIT_USD_DAY", 0.5))
        self.scan_every = float(env.get("SCAN_MINUTES", 15)) * 60
        # доход от майнинга в простое, $/ч за карту: {"RTX 5090": 0.3}
        self.idle_income = {scanner.key(k): float(v) for k, v in json.loads(env.get("IDLE_USD_PER_GPU_HOUR") or "{}").items()}

    def missing(self, *names):
        labels = {"vast_key": "VAST_API_KEY", "lium_key": "LIUM_API_KEY",
                  "tg_token": "TELEGRAM_BOT_TOKEN", "tg_chat": "TELEGRAM_CHAT_ID"}
        return [labels[n] for n in names if not getattr(self, n)]


class Vast:
    def __init__(self, key):
        scanner.VAST_API_KEY = key
        # диск в поиске и в аренде один, иначе цена предложения не совпадет с ценой при аренде
        scanner.DISK_GB = VM_DISK_GB
        self.headers = {**scanner.HEADERS, "Authorization": f"Bearer {key}"}

    def _call(self, method, path, **kw):
        r = requests.request(method, VAST + path, headers=self.headers, timeout=60, **kw)
        r.raise_for_status()
        return r.json()

    def offers(self):
        best = {}
        failed = 0
        for model in scanner.VAST_MODELS:
            for verified_any in (False, True):
                try:
                    found = scanner.vast_query(model, verified_any)
                except Exception:
                    failed += 1
                    continue
                for o in found:
                    slot = (o["machine_id"], o["num_gpus"])
                    if slot not in best or o["dph_total"] < best[slot]["dph_total"]:
                        best[slot] = o
        if failed:
            log(f"Vast: неудачных запросов {failed}")
        return list(best.values())

    def offer(self, machine_id, num_gpus):
        q = {"machine_id": {"eq": machine_id}, "type": "on-demand", "rentable": {"eq": True},
             "rented": {"eq": False}, "verified": {}, "allocated_storage": scanner.DISK_GB}
        found = self._call("GET", "/v0/bundles/", params={"q": json.dumps(q)}).get("offers", [])
        found = [o for o in found if o["num_gpus"] == num_gpus]
        return min(found, key=lambda o: o["dph_total"]) if found else None

    def add_ssh_key(self, public_key):
        # повторное добавление того же ключа Vast отклоняет, это не ошибка
        requests.post(VAST + "/v0/ssh/", json={"ssh_key": public_key}, headers=self.headers, timeout=60)

    def create(self, ask_id, label):
        body = {"client_id": "me", "image": IMAGE, "vm": True, "disk": VM_DISK_GB, "runtype": "ssh_direct",
                "label": label, "env": {f"-p {p}:{p}": "1" for p in VM_PORTS},
                "target_state": "running", "cancel_unavail": True}
        r = requests.put(f"{VAST}/v0/asks/{ask_id}/", json=body, headers=self.headers, timeout=60)
        if 400 <= r.status_code < 500:
            return None, str(r.json().get("msg") or r.status_code)
        r.raise_for_status()
        data = r.json()
        return (data.get("new_contract"), None) if data.get("success") else (None, str(data.get("msg")))

    def instance(self, instance_id):
        """None только когда Vast ответил, что такой машины нет; ошибки API поднимаются."""
        return self._call("GET", f"/v0/instances/{instance_id}/")["instances"]

    def find_by_label(self, label):
        for i in self._call("GET", "/v1/instances/")["instances"]:
            if i.get("label") == label:
                return i["id"]
        return None

    def destroy(self, instance_id):
        r = requests.delete(f"{VAST}/v0/instances/{instance_id}/", headers=self.headers, timeout=60)
        if r.status_code != 404:
            r.raise_for_status()


class Lium:
    def __init__(self, key):
        self.headers = {**scanner.HEADERS, "Authorization": f"Bearer {key}"}

    def _call(self, method, path, **kw):
        r = requests.request(method, LIUM + path, headers=self.headers, timeout=60, **kw)
        r.raise_for_status()
        data = r.json()
        return data.get("data", data) if isinstance(data, dict) else data

    def register_token(self):
        return self._call("POST", "/executors/register-token", params={"tier": "spot"})["token"]

    def node(self, node_id):
        return self._call("GET", f"/executors/{node_id}")

    def delete_node(self, node_id):
        r = requests.delete(f"{LIUM}/executors/{node_id}", headers=self.headers, timeout=60)
        if r.status_code != 404:
            r.raise_for_status()

    def set_price(self, node_id, price):
        self._call("POST", f"/executors/{node_id}/update-price", json={"price_per_gpu": price})

    def market(self):
        """({модель: ставки Lium Spot}, {(модель, 1 или 8 карт): простой})."""
        return scanner.fetch_lium(with_current=False), scanner.fetch_spot_idle()


class Telegram:
    def __init__(self, token, chat):
        self.url, self.chat = f"https://api.telegram.org/bot{token}/", chat

    def _call(self, method, body, http_timeout=30):
        try:
            r = requests.post(self.url + method, json=body, timeout=http_timeout)
            data = r.json()
        except (requests.RequestException, ValueError) as e:
            # текст исключения requests содержит URL с токеном бота
            raise RuntimeError(f"Telegram {method}: {type(e).__name__}") from None
        if not data.get("ok"):
            raise RuntimeError(f"Telegram {method}: {data.get('description')}")
        return data["result"]

    def send(self, text, buttons=None):
        body = {"chat_id": self.chat, "text": text}
        if buttons:
            body["reply_markup"] = {"inline_keyboard": [[{"text": t, "callback_data": d} for t, d in row] for row in buttons]}
        self._call("sendMessage", body)

    def updates(self, offset, wait):
        return self._call("getUpdates", {"offset": offset, "timeout": wait}, http_timeout=wait + 15)

    def answer(self, callback_id):
        self._call("answerCallbackQuery", {"callback_query_id": callback_id})


class Host:
    def __init__(self, ssh_key, state_dir):
        self.ssh_key, self.state_dir = ssh_key, state_dir

    def run(self, machine, command, stdin=None, timeout=60):
        args = ["ssh", "-i", self.ssh_key, "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
                "-o", "StrictHostKeyChecking=accept-new",
                "-o", f"UserKnownHostsFile={self.state_dir / ('known_hosts.' + machine['id'])}",
                "-p", str(machine["port"]), f"root@{machine['ip']}", command]
        try:
            p = subprocess.run(args, input=stdin, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return 255, ""
        return p.returncode, p.stdout.strip()


class Autopilot:
    def __init__(self, cfg, vast, lium, telegram, host, clock=time.time):
        self.cfg, self.vast, self.lium, self.tg, self.host, self.clock = cfg, vast, lium, telegram, host, clock
        self.path = cfg.state_dir / "state.json"
        self.state = {"offset": 0, "last_scan": 0, "proposals": {}, "machines": {}, "skipped": {}}
        if self.path.exists():
            self.state.update(json.loads(self.path.read_text()))

    def save(self):
        self.cfg.state_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=1, ensure_ascii=False))
        tmp.replace(self.path)

    def say(self, text, buttons=None):
        log(text.replace("\n", " | "))
        try:
            self.tg.send(text, buttons)
            return True
        except Exception as e:
            log(e)
            return False

    # ---------- поиск и предложения ----------

    def candidates(self):
        rates, idle_rates = self.lium.market()
        rows = []
        for o in self.vast.offers():
            fit = scanner.vast_offer(o)
            if not fit:
                continue
            gpu, n, price = fit
            c = rates.get(scanner.key(gpu))
            if not c or not c["spot_rate"]:
                continue
            # Lium платит за простой Spot только под своим Default Job; свой майнинг задается настройкой
            idle = self.cfg.idle_income.get(scanner.key(gpu), 0)
            income = scanner.spot_expected(c, idle) * n
            rows.append({"machine_id": o["machine_id"], "gpu": gpu, "n": n, "price": price,
                         "where": o.get("geolocation") or "?", "rate": round(c["spot_rate"], 2),
                         "util": c["spot_util"] or 0, "profit": (income - price) * 24,
                         "breakeven": scanner.spot_breakeven(price / n, c, idle)})
        return sorted(rows, key=lambda r: -r["profit"])

    def propose(self, row):
        pid = secrets.token_hex(4)
        self.state["proposals"][pid] = {**row, "at": self.clock()}
        need = f"{row['breakeven'] * 100:.0f}%" if row["breakeven"] <= 1 else "больше 100%"
        self.save()
        self.say(f"{row['n']}x {row['gpu']}, {row['where']} (Vast m={row['machine_id']})\n"
                 f"Аренда ${row['price']:.3f}/ч, на Lium Spot ${row['rate']:.2f}/ч за карту\n"
                 f"Ожидаемый итог {row['profit']:+.2f} $/сут. В ноль при занятости {need}, "
                 f"в среднем по Spot {row['util'] * 100:.0f}%\n"
                 f"Срок {self.cfg.hours:.0f} ч, расход до ${row['price'] * self.cfg.hours:.2f} без трафика",
                 [[("Арендовать", f"rent:{pid}"), ("Пропустить", f"skip:{pid}")]])

    def scan(self):
        self.state["last_scan"] = now = self.clock()
        self.state["proposals"] = {k: p for k, p in self.state["proposals"].items() if now - p["at"] < PROPOSAL_TTL}
        self.state["skipped"] = {k: t for k, t in self.state["skipped"].items() if now - t < SKIP_COOLDOWN}
        if self.state["proposals"] or len(self.state["machines"]) >= self.cfg.max_machines:
            return
        busy = {m["machine_id"] for m in self.state["machines"].values()}
        for row in self.candidates():
            if row["profit"] < self.cfg.min_profit_day:
                return
            if (row["price"] <= self.cfg.max_usd_hour and str(row["machine_id"]) not in self.state["skipped"]
                    and row["machine_id"] not in busy):
                self.state["skipped"][str(row["machine_id"])] = now
                self.propose(row)
                return

    # ---------- команды из Telegram ----------

    def handle(self, update):
        query = update.get("callback_query")
        message = (query or {}).get("message") if query else update.get("message")
        sender = (query or message or {}).get("from") or {}
        chat = str(((message or {}).get("chat") or {}).get("id"))
        # в личном чате id отправителя равен id чата; чужие нажатия не принимаются
        if chat != self.cfg.tg_chat or str(sender.get("id")) != self.cfg.tg_chat:
            return
        if query:
            try:
                self.tg.answer(query["id"])
            except Exception as e:
                log(e)
            action, _, arg = query.get("data", "").partition(":")
            handler = {"rent": self.rent, "skip": self.skip, "extend": self.extend, "stop": self.stop}.get(action)
            if handler:
                handler(arg)
            return
        words = (message.get("text") or "").split()
        if not words:
            return
        if words[0] == "/status":
            self.status()
        elif words[0] == "/scan":
            self.say("Сканирую, это пара минут")
            rows = self.candidates()[:3]
            for row in rows:
                self.propose(row)
            if not rows:
                self.say("Подходящих машин нет")
        elif words[0] == "/price" and len(words) == 3:
            self.price(words[1], words[2])
        else:
            self.say("/scan, /status, /price <id> <цена за карту>")

    def skip(self, pid):
        if self.state["proposals"].pop(pid, None):
            self.say("Пропустил")

    def rent(self, pid):
        p = self.state["proposals"].pop(pid, None)
        if not p or self.clock() - p["at"] >= PROPOSAL_TTL:
            self.say("Предложение устарело, нажмите /scan")
            return
        if len(self.state["machines"]) >= self.cfg.max_machines:
            self.say(f"Уже занято машин: {len(self.state['machines'])} из {self.cfg.max_machines}")
            return
        offer = self.vast.offer(p["machine_id"], p["n"])
        fit = offer and scanner.vast_offer(offer)
        if not fit:
            self.say("Машину уже заняли или она изменилась")
            return
        if fit[2] > p["price"] * 1.03:
            self.say(f"Цена выросла с ${p['price']:.3f} до ${fit[2]:.3f}/ч, не арендую. Нажмите /scan")
            return
        if fit[2] > self.cfg.max_usd_hour:
            self.say(f"${fit[2]:.3f}/ч выше лимита MAX_USD_PER_HOUR=${self.cfg.max_usd_hour}, не арендую")
            return
        self.vast.add_ssh_key(Path(self.cfg.ssh_key + ".pub").read_text().strip())
        now = self.clock()
        m = {"id": pid, "machine_id": p["machine_id"], "gpu": p["gpu"], "n": p["n"], "usd_hour": fit[2],
             "lium_price": p["rate"], "label": f"autopilot-{pid}", "state": "renting", "since": now,
             "expires": now + self.cfg.hours * 3600}
        # запись до запроса: если ответ потеряется, машина найдется по метке
        self.state["machines"][pid] = m
        self.save()
        instance_id, error = self.vast.create(offer["id"], m["label"])
        if error:
            del self.state["machines"][pid]
            self.say(f"Vast не сдал машину: {error[:200]}")
            return
        m["instance_id"] = instance_id
        self.move(m, "booting")
        self.say(f"[{pid}] Арендовал {m['n']}x {m['gpu']} за ${m['usd_hour']:.3f}/ч. Настраиваю, это 20–40 минут")

    def extend(self, mid):
        m = self.state["machines"].get(mid)
        if not m or m["state"] == "teardown" or not m.pop("reminded", False):
            return
        m["expires"] += self.cfg.hours * 3600
        self.say(f"[{mid}] Продлил на {self.cfg.hours:.0f} ч, это еще до ${m['usd_hour'] * self.cfg.hours:.2f}")

    def stop(self, mid):
        m = self.state["machines"].get(mid)
        if m and m["state"] != "teardown":
            self.teardown(m, "по вашей команде")

    def price(self, mid, value):
        m = self.state["machines"].get(mid)
        try:
            price = float(value.replace(",", "."))
        except ValueError:
            price = 0
        if not m or not m.get("node_id") or not 0 < price < 100:
            self.say("Формат: /price <id из /status> <цена за карту в $>")
            return
        self.lium.set_price(m["node_id"], price)
        m["lium_price"] = price
        self.say(f"[{mid}] Цена на Lium ${price}/ч за карту")

    def status(self):
        if not self.state["machines"]:
            self.say("Машин нет")
        for mid, m in self.state["machines"].items():
            left = max(0, m["expires"] - self.clock()) / 3600
            self.say(f"[{mid}] {m['n']}x {m['gpu']}: {m.get('lium_status') or m['state']}, "
                     f"${m['usd_hour']:.3f}/ч, на Lium ${m['lium_price']}, осталось {left:.1f} ч",
                     [[("Отключить", f"stop:{mid}")]])

    # ---------- жизнь машины ----------

    def move(self, m, state):
        m["state"], m["since"] = state, self.clock()
        self.save()

    def teardown(self, m, reason):
        m["reason"] = reason
        self.move(m, "teardown")
        self.step(m)

    def step(self, m):
        now = self.clock()
        if m["state"] == "teardown":
            return self.step_teardown(m)
        if now >= m["expires"]:
            return self.teardown(m, "срок вышел")
        if m["state"] in STEP_LIMITS and now - m["since"] > STEP_LIMITS[m["state"]] * 60:
            return self.teardown(m, f"настройка зависла на шаге {m['state']}")
        if m["state"] == "renting":
            instance_id = self.vast.find_by_label(m["label"])
            if instance_id:
                m["instance_id"] = instance_id
                self.move(m, "booting")
            return
        if now >= m["expires"] - 3600 and not m.get("reminded"):
            m["reminded"] = self.say(f"[{m['id']}] Через час отключу {m['n']}x {m['gpu']}",
                                     [[(f"Продлить на {self.cfg.hours:.0f} ч", f"extend:{m['id']}")]])
        getattr(self, "step_" + m["state"])(m)

    def step_booting(self, m):
        inst = self.vast.instance(m["instance_id"])
        if not inst or inst.get("intended_status") == "stopped":
            return self.teardown(m, "Vast не запустил машину")
        port = ((inst.get("ports") or {}).get("22/tcp") or [{}])[0].get("HostPort")
        if not port or not inst.get("public_ipaddr"):
            return
        m["ip"], m["port"] = inst["public_ipaddr"].strip(), int(port)
        script = (ROOT / "vm" / "setup.sh").read_text()
        # наличие лога значит, что установка уже запускалась: повтор после обрыва связи ее не дублирует
        rc, _ = self.host.run(m, "cat > /root/setup.sh.new && mv /root/setup.sh.new /root/setup.sh && { [ -e /root/setup.log ] || "
                                 "{ nohup bash /root/setup.sh > /root/setup.log 2>&1 < /dev/null & }; }", stdin=script)
        if rc == 0:
            self.move(m, "setup")

    def step_setup(self, m):
        rc, out = self.host.run(m, "if grep -q '^SETUP-OK' /root/setup.log; then echo OK; "
                                   "elif pgrep -f 'bash /root/setup[.]sh' >/dev/null; then echo RUN; else echo FAIL; fi")
        if rc != 0 or out == "RUN":
            return
        if out != "OK":
            return self.teardown(m, "установка драйвера не прошла")
        rc, boot_id = self.host.run(m, "cat /proc/sys/kernel/random/boot_id")
        if rc != 0:
            return
        m["boot_id"] = boot_id
        self.host.run(m, f"{FIX_ENVIRONMENT}; (sleep 2; systemctl reboot) >/dev/null 2>&1 &")
        self.move(m, "rebooting")

    def step_rebooting(self, m):
        rc, out = self.host.run(m, "cat /proc/sys/kernel/random/boot_id; "
                                   "nvidia-smi --query-gpu=driver_version --format=csv,noheader")
        lines = out.split()
        if rc != 0 or len(lines) < 2 or lines[0] == m["boot_id"]:
            return
        script = (ROOT / "vm" / "lium_install.sh").read_text()
        rc, _ = self.host.run(m, f"{FIX_ENVIRONMENT}; dpkg --configure -a >/dev/null 2>&1; cat > /root/lium_install.sh",
                              stdin=script, timeout=300)
        if rc != 0:
            return
        rc, _ = self.host.run(m, "umask 077; cat > /root/reg.tok", stdin=self.lium.register_token())
        if rc != 0:
            return
        rc, _ = self.host.run(m, "[ -e /root/lium_install.log ] || "
                                 f"{{ nohup bash /root/lium_install.sh {shlex.quote(str(m['lium_price']))} "
                                 "> /root/lium_install.log 2>&1 < /dev/null & }")
        if rc == 0:
            self.move(m, "installing")

    def step_installing(self, m):
        rc, out = self.host.run(m, "grep -aoE 'provider.lium.io/nodes/[0-9a-f-]+|^EXIT [0-9]+' /root/lium_install.log")
        if rc == 255:
            return
        node = re.search(r"nodes/([0-9a-f-]{36})", out)
        if node:
            m["node_id"] = node[1]
        done = re.search(r"EXIT (\d+)", out)
        if not done:
            return
        if done[1] != "0" or not m.get("node_id"):
            return self.teardown(m, "установка Lium не прошла")
        self.move(m, "live")
        self.say(f"[{m['id']}] Нода Lium готова: {m['n']}x {m['gpu']}, ${m['lium_price']}/ч за карту\n"
                 f"https://provider.lium.io/nodes/{m['node_id']}")

    def step_live(self, m):
        if self.clock() - m.get("checked", 0) < LIVE_CHECK_EVERY:
            return
        inst = self.vast.instance(m["instance_id"])
        if not inst or inst.get("intended_status") == "stopped":
            return self.teardown(m, "Vast остановил машину")
        node = self.lium.node(m["node_id"])
        m["checked"] = self.clock()
        status = (node.get("computed_status") or {}).get("status") or "?"
        if status != m.get("lium_status"):
            income = f", ${node['revenue_per_hour']:.2f}/ч" if node.get("rented") and node.get("revenue_per_hour") else ""
            self.say(f"[{m['id']}] {m['n']}x {m['gpu']}: {status}{income}")
            m["lium_status"] = status
        if node.get("rented"):
            m["idle_checks"] = 0
            return
        rc, out = self.host.run(m, "nvidia-smi --query-gpu=utilization.gpu --format=csv,noheader,nounits")
        busy = rc == 0 and out and all(int(x) >= 50 for x in out.split())
        m["idle_checks"] = 0 if busy else m.get("idle_checks", 0) + 1
        if m["idle_checks"] == 3:
            self.say(f"[{m['id']}] Машина свободна, а карты 15 минут не загружены. Проверьте майнер",
                     [[("Отключить", f"stop:{m['id']}")]])

    def step_teardown(self, m):
        if m.get("node_id") and not m.get("node_deleted"):
            try:
                self.lium.delete_node(m["node_id"])
                m["node_deleted"] = True
            except Exception as e:
                log(f"[{m['id']}] нода Lium не удалена: {type(e).__name__}")
        if not m.get("instance_id"):
            m["instance_id"] = self.vast.find_by_label(m["label"])
        if m.get("instance_id"):
            self.vast.destroy(m["instance_id"])
            if self.vast.instance(m["instance_id"]):
                return
        leftover = ""
        if m.get("node_id") and not m.get("node_deleted"):
            leftover = f"\nНоду удалите вручную: https://provider.lium.io/nodes/{m['node_id']}"
        del self.state["machines"][m["id"]]
        self.save()
        self.say(f"[{m['id']}] Отключил {m['n']}x {m['gpu']}: {m['reason']}{leftover}")

    # ---------- цикл ----------

    def tick(self, wait=30):
        try:
            updates = self.tg.updates(self.state["offset"], wait)
        except Exception as e:
            # без Telegram машины все равно надо вести и отключать по сроку
            log(e)
            updates = []
            time.sleep(min(wait, 10))
        for update in updates:
            self.state["offset"] = update["update_id"] + 1
            self.save()
            try:
                self.handle(update)
            except Exception as e:
                self.say(f"Команда не выполнена: {type(e).__name__}. Проверьте /status")
            self.save()
        for mid in list(self.state["machines"]):
            m = self.state["machines"].get(mid)
            if not m:
                continue
            try:
                self.step(m)
                m["errors"] = 0
            except Exception as e:
                m["errors"] = m.get("errors", 0) + 1
                log(f"[{mid}] {m['state']}: {type(e).__name__}: {e}")
                if m["errors"] == 10:
                    self.say(f"[{mid}] 10 ошибок подряд на шаге {m['state']}. Проверьте машину в Vast")
            self.save()
        if self.clock() - self.state["last_scan"] >= self.cfg.scan_every:
            try:
                self.scan()
            except Exception as e:
                log(f"скан: {type(e).__name__}: {e}")
            self.save()


def main():
    cfg = Config()
    scan_only = sys.argv[1:] == ["scan"]
    missing = cfg.missing("vast_key") if scan_only else cfg.missing("vast_key", "lium_key", "tg_token", "tg_chat")
    if missing:
        sys.exit("Не заданы переменные: " + ", ".join(missing))
    if not scan_only and not Path(cfg.ssh_key + ".pub").exists():
        sys.exit(f"Нет SSH-ключа {cfg.ssh_key}. Создайте: ssh-keygen -t ed25519 -f {cfg.ssh_key}")
    bot = Autopilot(cfg, Vast(cfg.vast_key), Lium(cfg.lium_key), Telegram(cfg.tg_token, cfg.tg_chat),
                    Host(cfg.ssh_key, cfg.state_dir))
    if scan_only:
        for r in bot.candidates()[:10]:
            print(f"{r['n']}x {r['gpu']:<16} ${r['price']:.3f}/ч  Lium Spot ${r['rate']:.2f}  "
                  f"{r['profit']:+.2f} $/сут  m={r['machine_id']} {r['where']}")
        return
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    bot.say("Автопилот запущен. /scan, /status")
    while True:
        try:
            bot.tick()
        except Exception as e:
            log(f"{type(e).__name__}: {e}")
            time.sleep(10)


if __name__ == "__main__":
    main()
