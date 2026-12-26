#!/usr/bin/env python3
"""Пересобирает docs/Расчеты/: по одному файлу на модель карты для рига из 8 карт.

Запуск из корня репозитория: python3 scripts/raschet_8_kart.py
Ставки берутся из открытых API Lium. Хешрейт, доход Pearl и потребление заданы
ниже константами, их надо обновлять руками.
"""

import json
import statistics
import time
import urllib.parse
import urllib.request
from pathlib import Path

GPUS = 8
KWH = 0.10
VPS_MONTH = 10
PRL_PER_TH_DAY = 0.0088
PRL_USD = 1.45
POOL_FEE = 0.03
LIUM_FEE = 0.05
# Аккаунт по почте не имеет своего hotkey: всё от Lium приходит в USDT за вычетом конвертации.
USDT_FEE = 0.05
MIN_CARDS_FOR_RENT = 10
OUT = Path(__file__).resolve().parent.parent / "docs" / "Расчеты"

# модель, TH/s Pearl (None: замеров нет), Вт на карту, ГБ памяти,
# ставка $/час для карт вне списка Lium (по эталонной модели)
CARDS = [
    ("RTX 5090", 417.9, 575, 32, None),
    ("RTX 5090 D", 280, 575, 32, None),
    ("RTX 5080", 207.1, 360, 16, None),
    ("RTX 5070 Ti", 170.6, 300, 16, None),
    ("RTX 5070", 117.8, 250, 12, None),
    ("RTX 5060 Ti", 89.0, 180, 16, None),
    ("RTX 5060", 74.0, 145, 8, None),
    ("RTX 5050", 48.7, 130, 8, None),
    ("RTX 4090", 308.2, 450, 24, None),
    ("RTX 4090 D", 280, 425, 24, None),
    ("RTX 4080 SUPER", 175, 320, 16, None),
    ("RTX 4080", 159.3, 320, 16, None),
    ("RTX 4070 Ti SUPER", 159.5, 285, 16, None),
    ("RTX 4070 Ti", 144.8, 285, 12, None),
    ("RTX 4070 SUPER", 135.1, 220, 12, None),
    ("RTX 4070", 124.6, 200, 12, None),
    ("RTX 4060 Ti", 92.5, 160, 16, None),
    ("RTX 4060", 65.2, 115, 8, None),
    ("RTX 3090 Ti", 141.5, 450, 24, None),
    ("RTX 3090", 125.1, 350, 24, None),
    ("RTX 3080 Ti", 128.1, 350, 12, None),
    ("RTX 3080", 106.9, 320, 12, None),
    ("RTX 3070 Ti", 75.4, 290, 8, None),
    ("RTX 3070", 72.0, 220, 8, None),
    ("RTX 3060 Ti", 59.6, 200, 8, None),
    ("RTX 3060", 43.8, 170, 12, None),
    ("RTX 3050", 31.3, 130, 8, None),
    ("RTX 2080 Ti", 92.3, 250, 11, None),
    ("RTX 2080 SUPER", 70.9, 250, 8, None),
    ("RTX 2080", 67.6, 215, 8, 0.03),
    ("RTX 2070 SUPER", 59.0, 215, 8, None),
    ("RTX 2070", 52.9, 175, 8, 0.03),
    ("RTX 2060 SUPER", 41.2, 175, 8, None),
    ("RTX 2060", 41.3, 160, 6, None),
    ("GTX 1660 Ti", 0.8, 120, 6, None),
    ("GTX 1660 SUPER", 0.7, 125, 6, None),
    ("GTX 1660", 0.65, 120, 6, None),
    ("GTX 1080 Ti", None, 250, 11, None),
    ("GTX 1080", None, 180, 8, None),
    ("GTX 1070 Ti", None, 180, 8, None),
    ("GTX 1070", None, 150, 8, None),
    ("GTX 1060", None, 120, 6, None),
    ("CMP 170HX", 144.5, 250, 10, None),
    ("CMP 90HX", 74.4, 320, 10, 0.04),
    ("CMP 70HX", 44.8, 220, 8, 0.03),
    ("CMP 50HX", 79.3, 250, 10, 0.04),
    ("CMP 40HX", 47.9, 185, 8, 0.03),
    ("CMP 30HX", None, 125, 6, 0.04),
]


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.load(resp)


def short(name):
    return name.replace("NVIDIA ", "").replace("GeForce ", "")


def fetch():
    cap = get("https://lium.io/api/machines/capacity")
    spot = get("https://lium.io/api/machines/spot-idle-rates")
    machines = get("https://lium.io/api/machines")
    economics = get("https://provider-api.lium.io/public/provider-economics")
    hotkeys = {e["miner_hotkey"] for e in get("https://lium.io/api/executors")}
    nodes = {}
    for hotkey in hotkeys:
        for node in get(f"https://lium.io/api/provider-stats/{hotkey}/executors"):
            nodes[node["id"]] = node
        time.sleep(1.1)
    return {
        "date": time.strftime("%d.%m.%Y %H:%M UTC", time.gmtime()),
        "cap": {short(c.get("gpu_model") or c["base_model"]): c["buckets"] for c in cap},
        "spot": {(s["gpu_model"], s["gpu_count"]): s["spot_usd_per_gpu_hour"] for s in spot},
        "machines": {short(m["name"]): m for m in machines},
        "economics": {short(c["gpu_model"]): c for c in economics["classes"]},
        "nodes": list(nodes.values()),
    }


def num(x, digits=2):
    return f"{x:.{digits}f}".replace(".", ",")


def money(x):
    return ("−" if round(x, 2) < 0 else "") + num(abs(x))


def whole(x):
    return ("−" if round(x) < 0 else "") + str(abs(round(x)))


def plural(n, one, few, many):
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def file_name(card):
    return f"Расчет 8 х {card.lower()}.md"


def calculate(data, card, th, watt, vram, ref):
    r = dict(card=card, th=th, watt=watt, vram=vram, ref=ref)
    r["pearl"] = None if th is None else th * PRL_PER_TH_DAY * PRL_USD * (1 - POOL_FEE)

    bucket = data["cap"].get(card, {}).get("8")
    if ref is not None:
        r["idle"] = ref * 24
    elif bucket:
        share = min(1, bucket["max_cap"] / (bucket["unrented_count"] + GPUS))
        r["idle"] = bucket["hourly_rate"] * share * 24
    else:
        r["idle"] = None
    spot = data["spot"].get((card, 8))
    r["spot_idle"] = None if spot is None else spot * 24

    economics = data["economics"].get(card, {})
    actual = economics.get("idle_pay_usd_per_idle_gpu_hour")
    r["actual"] = None if actual is None else actual * 24

    machine = data["machines"].get(card)
    r["cards_on_lium"] = machine["total_gpu_count"] if machine else 0
    r["rent"] = None
    if r["cards_on_lium"] >= MIN_CARDS_FOR_RENT:
        tiers = economics.get("tiers") or {}
        price = machine.get("median_price") or machine["price"]
        share = machine.get("avg_rental_rate_30d")
        rent = {}
        for tier in ("secure", "spot"):
            t = tiers.get(tier) or {}
            split = (tiers.get("spot") or {}).get("utilisation")
            tier_price = t.get("rental_price_usd_per_gpu_hour") if split else None
            tier_share = t.get("utilisation") if split else None
            rent[tier] = (tier_price or price, share if tier_share is None else tier_share)
        if all(s is not None for _, s in rent.values()):
            r["rent"] = rent

    eight = [
        n for n in data["nodes"]
        if short(n["executor_info"]["machine_name"]) == card and n["executor_info"]["gpu_count"] == GPUS
    ]
    r["eight_nodes"] = len(eight)
    r["eight_rented"] = sum((n.get("rented_gpu_count") or 0) for n in eight if n.get("rented"))
    r["eight_price"] = statistics.median(n["executor_info"]["price_per_gpu"] for n in eight) if eight else None

    r["overhead"] = 400 if watt >= 300 else 200
    r["total_watt"] = GPUS * watt + r["overhead"]
    r["power"] = r["total_watt"] * 24 / 1000 * KWH
    r["vps"] = VPS_MONTH / 30
    r["cost"] = r["power"] + r["vps"]
    r["rows"] = scenarios(r)
    return r


def best_pause(lium, pearl):
    """Что приносит больше, пока нет аренды: задача Lium или свой Pearl (за 1 карту)."""
    lium = None if lium is None else lium * (1 - USDT_FEE)
    if lium is not None and lium >= (pearl or 0):
        return lium, "задача Lium"
    if pearl is not None:
        return pearl, "свой Pearl"
    return 0, "ничего"


def scenarios(r):
    rows = {}

    def add(key, label, per_card):
        rows[key] = (label, per_card * GPUS)

    def rented(tier, idle):
        price, share = r["rent"][tier]
        return share * price * 24 * (1 - LIUM_FEE) * (1 - USDT_FEE) + (1 - share) * idle

    if r["rent"]:
        idle, what = best_pause(r["idle"], r["pearl"])
        add("secure_rent", f"Secure, аренды в среднем по Lium, в паузах {what}", rented("secure", idle))
    if r["idle"] is not None:
        add("secure_idle", "Secure, аренд нет, за простой платят по ставке Lium", r["idle"] * (1 - USDT_FEE))
    if r["rent"]:
        idle, what = best_pause(r["spot_idle"], r["pearl"])
        pause = "за паузы ничего не платят" if what == "ничего" else f"в паузах {what}"
        add("spot_rent", f"Spot, аренды в среднем по Lium, {pause}", rented("spot", idle))
    if r["pearl"] is not None:
        add("pearl", "Аренд нет, только свой Pearl", r["pearl"])
    if r["actual"] is not None:
        add("actual", "Secure, аренд нет, за простой платят как по факту за 30 дней", r["actual"] * (1 - USDT_FEE))
    add("nothing", "Аренд нет и за простой не платят", 0)
    return rows


def card_file(data, r):
    card = r["card"]
    out = [
        f"# Расчёт: {GPUS} × {card}",
        "",
        f"Ставки Lium на {data['date']}. Электричество ${num(KWH)} за кВт·ч. Серый IP через VPS. "
        "[Все модели в одной таблице](README.md), [как подключить](../lium-grey-ip.md).",
        "",
        "## Доход",
        "",
        f"Все суммы в $ **за весь риг из {GPUS} карт**.",
        "",
        "| Вариант | Доход за сутки, $ за риг | Свет и VPS за сутки, $ за риг | Остаётся за сутки, $ за риг | Остаётся за 30 дней, $ за риг |",
        "|---|---|---|---|---|",
    ]
    for label, income in r["rows"].values():
        left = income - r["cost"]
        out.append(f"| {label} | {money(income)} | {money(r['cost'])} | {money(left)} | {whole(left * 30)} |")

    if not r["rent"]:
        n = r["cards_on_lium"]
        if not n:
            why = "на Lium сейчас нет ни одной такой карты"
        elif n < MIN_CARDS_FOR_RENT:
            why = f"на Lium всего {n} {plural(n, 'такая карта', 'такие карты', 'таких карт')}, по такой выборке доход не считаю"
        else:
            why = "Lium не публикует долю аренды для этой модели"
        out += ["", f"Строк с арендой нет: {why}."]

    out += ["", "## Из чего посчитано", ""]
    out.append(
        "- **Выплата в USDT:** из всего, что платит Lium (простой и аренда), в таблице уже вычтено 5% за конвертацию. "
        "Ставки ниже указаны до вычета. Свой Pearl идёт на ваш кошелёк Pearl, эта комиссия на него не действует."
    )
    if r["idle"] is None:
        out.append("- **Простой на Secure:** ставки для этой модели в открытых данных Lium нет.")
    else:
        note = " Модели нет в списке Lium, ставка взята по эталонной модели с близкой памятью." if r["ref"] else ""
        out.append(f"- **Простой на Secure:** ${num(r['idle'])} за сутки за 1 карту (нода с {GPUS} картами).{note}")
    if r["spot_idle"] is None:
        out.append(f"- **Простой на Spot:** ставки для ноды с {GPUS} картами нет, задача Lium за простой ничего не приносит.")
    else:
        out.append(f"- **Простой на Spot:** ${num(r['spot_idle'])} за сутки за 1 карту.")
    if r["pearl"] is None:
        out.append("- **Свой Pearl:** замеров хешрейта для этой карты нет.")
    else:
        th = f"{r['th']:g}".replace(".", ",")
        out.append(f"- **Свой Pearl:** {th} TH/s на карту, ${num(r['pearl'])} за сутки за 1 карту (после комиссии пула 3%).")
    if r["actual"] is not None:
        out.append(f"- **Фактическая оплата простоя** по всем нодам этой модели за 30 дней: ${num(r['actual'])} за сутки за 1 карту.")
    if r["rent"]:
        (sp, ss), (pp, ps) = r["rent"]["secure"], r["rent"]["spot"]
        if (sp, ss) == (pp, ps):
            out.append(f"- **Аренда:** ${num(sp)} за час за 1 карту, занято {ss:.0%} времени (среднее за 30 дней). Lium берёт 5%.")
        else:
            out.append(
                f"- **Аренда:** Secure ${num(sp)} за час за 1 карту и {ss:.0%} времени, "
                f"Spot ${num(pp)} и {ps:.0%} (среднее за 30 дней). Lium берёт 5%."
            )
    if r["eight_nodes"]:
        n = r["eight_nodes"]
        out.append(
            f"- **Ноды с {GPUS} такими картами на Lium сейчас:** {n}, занято {r['eight_rented']} из {n * GPUS} карт, "
            f"медианная цена ${num(r['eight_price'])} за час за 1 карту."
        )
    else:
        out.append(f"- **Нод с {GPUS} такими картами на Lium сейчас нет.** Берут ли их в аренду целиком, неизвестно.")
    if r["rent"] and (not r["eight_nodes"] or r["eight_rented"] < r["eight_nodes"] * GPUS * r["rent"]["secure"][1] / 2):
        out.append(
            "- **Строки с арендой могут быть завышены:** доля аренды взята по всем нодам модели, в основном небольшим. "
            "Включите [GPU splitting](../lium-grey-ip.md), чтобы сдавать карты по одной."
        )
    out.append(
        f"- **Свет:** {GPUS} × {r['watt']} Вт и {r['overhead']} Вт на остальное железо (моя оценка), всего "
        f"{num(r['total_watt'] / 1000)} кВт, ${num(r['power'])} за сутки. Каждые $0,01 за кВт·ч меняют расход "
        f"на ${num(r['total_watt'] * 24 / 1000 * 0.01)} за сутки."
    )
    out.append(f"- **VPS:** ${VPS_MONTH} в месяц, ${num(r['vps'])} за сутки (моё допущение).")

    if r["rent"]:
        price = r["rent"]["secure"][0]
        penalty = GPUS * price * 24
        diff = r["rows"]["secure_rent"][1] - r["rows"]["spot_rent"][1]
        out += ["", "## Secure или Spot", ""]
        if diff > 0.005:
            days = penalty / diff
            out.append(
                f"Secure приносит больше на ${num(diff)} за сутки за риг. Одна сорванная аренда всего рига стоит "
                f"${num(penalty)}. Если срывы случаются чаще раза в {num(days, 1)} дня, берите Spot."
            )
        else:
            out.append("По этим ставкам Spot приносит не меньше Secure и штрафов на нём нет.")

    ram = max(4 * GPUS, round(r["vram"] * GPUS / 2))
    disk = max(150, round(1.5 * r["vram"] * GPUS))
    out += [
        "",
        "## Что нужно",
        "",
        f"- Все {GPUS} карт одной модели, в одном компьютере.",
        f"- RAM от {ram} ГБ, диск от {disk} ГБ (при {r['vram']} ГБ памяти на карте), интернет от 100 Мбит/с.",
        f"- Питание: {num(r['total_watt'] / 1000)} кВт круглые сутки, это около {round(r['total_watt'] / 230)} А при 230 В.",
    ]
    if card.startswith("GTX"):
        out.append("- **Своим Pearl эта карта почти не зарабатывает** (нет тензорных ядер).")
    if card.startswith("GTX 10"):
        out.append("- Нужен драйвер ветки 580: более новые ветки GTX 10-й серии не поддерживают.")
    if r["ref"]:
        out.append("- **Пройдёт ли эта карта проверку Lium, не проверено:** её нет в списке поддерживаемых.")
    out += [
        "",
        "## Оговорки",
        "",
        "- Это расчёт по открытым данным, на настоящем риге он не проверялся.",
        "- Оплата за простой начисляется в alpha и переводится в USDT, поэтому в долларах зависит от курса alpha.",
    ]
    if r["actual"] is None and r["idle"] is not None:
        out.append("- Данных о том, сколько за простой этой модели платят на деле, Lium не публикует.")
    out.append("")
    return "\n".join(out)


def index_file(data, results):
    keys = ["secure_rent", "secure_idle", "spot_rent", "pearl"]
    out = [
        f"# Расчёты для рига из {GPUS} карт",
        "",
        f"Ставки Lium на {data['date']}, электричество ${num(KWH)} за кВт·ч, VPS ${VPS_MONTH} в месяц. "
        "Выплата в USDT, из доходов от Lium вычтено 5% за конвертацию.",
        "",
        f"В таблице то, что **остаётся за сутки в $ за весь риг из {GPUS} карт** после света и VPS. "
        "Подробности в файле каждой модели.",
        "",
        "| Модель | Secure с арендами, $/сутки за риг | Secure без аренд, $/сутки за риг | Spot с арендами, $/сутки за риг | Только свой Pearl, $/сутки за риг |",
        "|---|---|---|---|---|",
    ]
    for r in results:
        cells = [money(r["rows"][k][1] - r["cost"]) if k in r["rows"] else "—" for k in keys]
        link = urllib.parse.quote(file_name(r["card"]))
        out.append(f"| [{r['card']}]({link}) | " + " | ".join(cells) + " |")
    out += [
        "",
        "**—** значит, что считать не из чего: нет ставки, замеров или на Lium меньше 10 таких карт.",
        "",
        "Пересчитать по свежим ставкам: `python3 scripts/raschet_8_kart.py`.",
        "",
    ]
    return "\n".join(out)


def main():
    data = fetch()
    OUT.mkdir(parents=True, exist_ok=True)
    results = [calculate(data, *card) for card in CARDS]
    for r in results:
        (OUT / file_name(r["card"])).write_text(card_file(data, r), encoding="utf-8")
    (OUT / "README.md").write_text(index_file(data, results), encoding="utf-8")
    print(f"{len(results)} файлов в {OUT}")


if __name__ == "__main__":
    main()
