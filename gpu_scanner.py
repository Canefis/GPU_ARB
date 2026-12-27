import os, re, json, time, requests

VAST_API_KEY = os.environ.get("VAST_API_KEY") or os.environ.get("GPU", "")
CLORE_API_KEY = os.environ.get("CLORE_API_KEY", "")
DISK_GB = 150
MIN_PORTS = 5              # 8080, 2200 и минимум 3 порта под аренду
MIN_RELIABILITY = 0.97
MIN_DOWN_MBPS, MIN_UP_MBPS = 100, 10
PAYOUT_FEE = 0.95          # конвертация выплат в USDT
PASSES = 6                 # Vast отдает разный набор на одинаковый запрос
SPOT_PASSES = 2
SPOT_ROWS = 8
SPOT_BID_MARGIN = 0.2      # надбавка к минимальной ставке interruptible, чтобы реже перебивали
HEADERS = {"User-Agent": "Mozilla/5.0 SN51-Scanner/11.0", "Accept": "*/*"}
VAST_MODELS = [
    "RTX 3090", "RTX 4090", "RTX 5090", "RTX A6000", "RTX 6000Ada", "RTX PRO 6000 WS",
    "RTX PRO 6000 S", "L40S", "A100 SXM4", "A100 PCIE", "H100 SXM", "H100 NVL",
    "H200", "H200 NVL", "B200", "B300", "RTX PRO 6000 Max-Q", "L40",
    "RTX 3090 Ti", "RTX 4070S Ti", "RTX 4080S", "RTX 5060 Ti", "RTX 5070 Ti", "RTX 5080",
    "RTX A4000", "RTX PRO 4500", "RTX PRO 5000",
]


def key(name):
    k = name.upper().replace("NVIDIA ", "").replace("GEFORCE ", "").replace(" ", "").replace("_", "").replace("-", "")
    aliases = {
        "RTX6000ADA": "RTX6000ADAGENERATION", "A6000": "RTXA6000",
        "RTXPRO6000WS": "RTXPRO6000BLACKWELLWORKSTATIONEDITION",
        "RTXPRO6000S": "RTXPRO6000BLACKWELLSERVEREDITION", "RTXPRO6000": "RTXPRO6000BLACKWELLSERVEREDITION",
        "H100SXM": "H10080GBHBM3", "H100": "H10080GBHBM3", "B300": "B300SXM6AC",
        "A100SXM4": "A100SXM480GB", "A100": "A100SXM480GB", "H200SXM": "H200",
        "RTXPRO6000MAXQ": "RTXPRO6000BLACKWELLMAXQWORKSTATIONEDITION",
        "RTXPRO6000BLACKWELL": "RTXPRO6000BLACKWELLSERVEREDITION", "A10080G": "A100SXM480GB", "A10080GB": "A100SXM480GB", "A100PCIE": "A10080GBPCIE",
        "RTX4070STI": "RTX4070TISUPER", "RTX4080S": "RTX4080SUPER",
        "RTXPRO4500": "RTXPRO4500BLACKWELL", "RTXPRO5000": "RTXPRO5000BLACKWELL",
    }
    return aliases.get(k, k)


def expected(rate, c):
    """Выплата Secure-ноде за час одной карты: аренда, простой, надбавка, комиссия вывода."""
    return (rate * 0.95 * c["util"] + c["idle"] * (1 - c["util"]) + c["extra"] * c["util"]) * PAYOUT_FEE


def fetch_spot_idle():
    """Оплата простоя на тарифе Spot, $/ч за карту: {(модель, 1 или 8 карт): ставка}."""
    r = requests.get("https://lium.io/api/machines/spot-idle-rates", headers=HEADERS, timeout=30)
    r.raise_for_status()
    return {(key(x["gpu_model"]), x["gpu_count"]): x["spot_usd_per_gpu_hour"] for x in r.json()}


def spot_idle_rate(rates, model, n):
    k = key(model)
    if k.startswith("RTXPRO6000BLACKWELL"):
        k = key("RTX PRO 6000")  # на Lium это один класс для Server, Workstation и Max-Q
    # 2-7 карт получают ставку одной карты и только с GPU splitting
    return rates.get((k, 8 if n == 8 else 1), 0)


def spot_expected(c, idle):
    """Выплата Spot-ноде за час одной карты. Надбавки за аренду на Spot нет,
    простой оплачивается только пока на ноде идет Lium Default Job."""
    util = c["spot_util"] or 0
    return (c["spot_rate"] * 0.95 * util + idle * (1 - util)) * PAYOUT_FEE


def spot_breakeven(cost, c, idle):
    """Доля времени в аренде, при которой Spot-нода окупает карту."""
    rented, free = c["spot_rate"] * 0.95 * PAYOUT_FEE, idle * PAYOUT_FEE
    if cost <= free:
        return 0
    return (cost - free) / (rented - free) if rented > free else float("inf")


def fetch_current_rates():
    """Средняя ставка идущих сейчас аренд по каждой модели (страницы провайдеров на lium.io)."""
    def get(url):
        r = requests.get(url, headers=HEADERS, timeout=60)
        r.raise_for_status()
        return r.json()

    nodes = {}
    for hotkey in {e["miner_hotkey"] for e in get("https://lium.io/api/executors")}:
        for n in get(f"https://lium.io/api/provider-stats/{hotkey}/executors"):
            nodes[n["id"]] = n
        time.sleep(1.1)
    sums = {}
    for n in nodes.values():
        k = int(n.get("rented_gpu_count") or 0)
        if n.get("rented") and k and n.get("revenue_per_hour"):
            total = sums.setdefault(key(n["executor_info"]["machine_name"]), [0, 0])
            total[0] += float(n["revenue_per_hour"]) / 0.95
            total[1] += k
    print(f"[+] Lium: идущих аренд {sum(v[1] for v in sums.values())} GPU")
    return {m: (usd / k, k) for m, (usd, k) in sums.items()}


def fetch_lium(with_current=True):
    r = requests.get("https://provider-api.lium.io/public/provider-economics", headers=HEADERS, timeout=30)
    r.raise_for_status()
    current = fetch_current_rates() if with_current else {}
    rates = {}
    for c in r.json()["classes"]:
        if not c.get("total_usd_per_gpu_month"):
            continue
        secure = (c.get("tiers") or {}).get("secure") or {}
        spot = (c.get("tiers") or {}).get("spot") or {}
        for m in [c["gpu_model"]] + (c.get("gpu_models") or []):
            row = {
                "rate30": secure.get("rental_price_usd_per_gpu_hour") or c.get("rental_price_usd_per_gpu_hour") or 0,
                "util": secure.get("utilisation") or c.get("utilisation") or 0,
                "extra": c.get("secure_bonus_usd_per_rented_gpu_hour") or c.get("rented_extra_usd_per_rented_gpu_hour") or 0,
                "idle": c.get("idle_pay_usd_per_idle_gpu_hour") or 0,
                "now": current.get(key(m), (None, 0))[0],
                "spot_rate": spot.get("rental_price_usd_per_gpu_hour") or 0,
                "spot_util": spot.get("utilisation"),
            }
            row["rent"] = min(row["rate30"], row["now"] or row["rate30"])
            row["net"] = expected(row["rent"], row)
            rates[key(m)] = row
    return rates


def vast_query(model, verified_any, kind="on-demand"):
    q = {"rentable": {"eq": True}, "rented": {"eq": False}, "vms_enabled": {"eq": True}, "static_ip": {"eq": True},
         "gpu_name": {"eq": model}, "type": kind, "limit": 1000, "allocated_storage": DISK_GB}
    if verified_any:
        q["verified"] = {}
    for attempt in range(4):
        r = requests.get("https://console.vast.ai/api/v0/bundles/", params={"q": json.dumps(q)},
                         headers={**HEADERS, "Authorization": f"Bearer {VAST_API_KEY}"}, timeout=30)
        if r.status_code != 429:
            r.raise_for_status()
            return r.json().get("offers", [])
        time.sleep(2 ** attempt)
    raise RuntimeError("rate limit")


def vast_offer(o):
    """(модель, число карт, цена $/ч с диском) или None, если машина не годится под ноду Lium."""
    n = o["num_gpus"]
    vram_gb = o["gpu_ram"] * n / 1024
    gpu = o["gpu_name"]
    if gpu == "A100 SXM4" and o["gpu_ram"] < 70000:
        return None
    if gpu == "RTX 4090" and o["gpu_ram"] > 40000:
        gpu = "RTX 4090 48GB"
    if (o.get("direct_port_count", 0) < MIN_PORTS or o.get("reliability2", 0) < MIN_RELIABILITY
            or o.get("inet_down", 0) < MIN_DOWN_MBPS or o.get("inet_up", 0) < MIN_UP_MBPS
            or o.get("cpu_ram", 0) / 1024 < 0.5 * vram_gb or o.get("disk_space", 0) < max(DISK_GB, 1.5 * vram_gb)):
        return None
    extra_disk_hr = max(0, 1.5 * vram_gb - DISK_GB) * o.get("storage_cost", 0.2) / 730
    return gpu, n, o["dph_total"] + extra_disk_hr


def fetch_vast(kind="on-demand", passes=PASSES):
    best = {}
    failed = 0
    for _ in range(passes):
        for model in VAST_MODELS:
            for verified_any in (False, True):
                try:
                    found = vast_query(model, verified_any, kind)
                except Exception:
                    failed += 1
                    continue
                for o in found:
                    slot = (o["machine_id"], o["num_gpus"])
                    if slot not in best or o["dph_total"] < best[slot]["dph_total"]:
                        best[slot] = o
    offers = []
    for o in best.values():
        fit = vast_offer(o)
        if not fit:
            continue
        gpu, n, price_hr = fit
        note = f"m={o['machine_id']} {o.get('geolocation')} {o.get('verification')} rel={o['reliability2']:.3f} net={o['inet_down']:.0f}/{o['inet_up']:.0f}"
        if kind == "bid":
            # при ставке dph_base равен минимальной; диск оплачивается сверху и на паузе
            offers.append(("Vast spot", gpu, n, price_hr, note, o["dph_base"]))
        else:
            offers.append(("Vast VM", gpu, n, price_hr, note))
    label = "Vast spot" if kind == "bid" else "Vast"
    print(f"[+] {label}: {len(best)} конфигураций, прошли фильтры {len(offers)}, неудачных запросов {failed}")
    return offers


def fetch_shadeform():
    offers = []
    r = requests.get("https://api.shadeform.ai/v1/instances/types", headers=HEADERS, timeout=30)
    r.raise_for_status()
    for it in r.json().get("instance_types", []):
        c = it.get("configuration", {})
        n = c.get("num_gpus") or 0
        if n and any(a.get("available") for a in it.get("availability", [])):
            offers.append((it.get("cloud", "?"), c.get("gpu_type", ""), n, it["hourly_price"] / 100, "облако из Shadeform"))
    print(f"[+] Shadeform (Verda и другие): {len(offers)}")
    return offers


def fetch_vast_spot():
    return fetch_vast("bid", SPOT_PASSES)


def fetch_verda_spot():
    r = requests.get("https://api.verda.com/v1/instance-types", headers=HEADERS, timeout=30)
    r.raise_for_status()
    offers = []
    for it in r.json():
        if (it.get("gpu") or {}).get("number_of_gpus") == 1 and it.get("spot_price"):
            note = f"{it['instance_type']}, наличие не проверяется; перепродажа запрещена условиями Verda"
            offers.append(("Verda spot", it["model"], 1, float(it["spot_price"]), note, 0))
    print(f"[+] Verda spot: {len(offers)} цен")
    return offers


def fetch_clore():
    if not CLORE_API_KEY:
        print("[-] Clore.ai: не проверен, ключ не задан (CLORE_API_KEY)")
        return []
    offers = []
    r = requests.get("https://api.clore.ai/v1/marketplace", headers={**HEADERS, "auth": CLORE_API_KEY}, timeout=30)
    r.raise_for_status()
    for s in r.json().get("servers", []):
        gpus = s.get("gpu_array") or []
        if s.get("rented") or len(set(gpus)) != 1:
            continue
        specs, n = s.get("specs", {}), len(gpus)
        net = specs.get("net") or {}
        vram_gb = (specs.get("gpuram") or 0) * n
        disk = re.search(r"([\d.]+)\s*GB\s*$", str(specs.get("disk", "")))
        if ((s.get("reliability") or 0) < MIN_RELIABILITY or (net.get("down") or 0) < MIN_DOWN_MBPS
                or (net.get("up") or 0) < MIN_UP_MBPS or (specs.get("ram") or 0) < 0.5 * vram_gb
                or not disk or float(disk.group(1)) < max(DISK_GB, 1.5 * vram_gb)):
            continue
        usd = s.get("price", {}).get("usd", {})
        per_day = [float(usd[k]) for k in ("on_demand_usd", "on_demand_clore", "on_demand_btc") if usd.get(k)]
        if per_day:
            # цена за сервер в сутки; 5% — доля арендатора в комиссии on-demand
            note = f"id={s.get('id')} {net.get('cc')} rel={s['reliability']:.3f} net={net['down']:.0f}/{net['up']:.0f}"
            offers.append(("Clore", gpus[0], n, min(per_day) * 1.05 / 24, note))
    print(f"[+] Clore.ai (только справочно, это контейнеры): прошли фильтры {len(offers)}")
    return offers


def fetch_clore_bare_metal():
    """Долгосрочная аренда целых серверов, от 8 карт, предоплата за весь срок."""
    r = requests.post("https://clore.ai/webapi/bare_metal/config", json={}, headers=HEADERS, timeout=30)
    r.raise_for_status()
    best = {}
    for region, items in r.json()["form_config"]["regions"].items():
        for it in items:
            qty = min(it["quantity"])
            for p in it["pricing"]:
                slot = (key(it["gpu"]), p["days"])
                if slot not in best or p["usd_per_hour"] < best[slot][3]:
                    note = f"{region}, срок {p['days']} дн, от {qty} карт, предоплата ${p['usd_per_hour'] * qty * 24 * p['days']:,.0f}"
                    best[slot] = ("Clore BM", it["gpu"], 1, p["usd_per_hour"], note)
    print(f"[+] Clore Bare Metal: {len(best)} тарифов")
    return list(best.values())


def run_spot(lium):
    try:
        idle_rates = fetch_spot_idle()
    except Exception as e:
        print(f"[!] fetch_spot_idle: {type(e).__name__}. Spot не посчитан")
        return
    offers = []
    for fetch in (fetch_vast_spot, fetch_verda_spot):
        try:
            offers += fetch()
        except Exception as e:
            print(f"[!] {fetch.__name__}: {type(e).__name__}")
    best = {}
    for provider, gpu, n, price_hr, note, bid_hr in offers:
        c = lium.get(key(gpu))
        if not c:
            continue
        cost = price_hr / n
        idle = spot_idle_rate(idle_rates, gpu, n)
        if not c["spot_rate"] and not idle:
            continue
        day = (spot_expected(c, idle) - cost) * 24
        slot = (provider, key(gpu))
        if slot not in best or day > best[slot][0]:
            best[slot] = (day, provider, gpu, n, cost, c, idle, bid_hr / n, note)
    rows = sorted(best.values(), key=lambda r: -r[0])
    plus = sum(r[0] > 0 for r in rows)
    print(f"\nSpot-аренда и сдача на тарифе Lium Spot (штрафов за прерывание нет). "
          f"Лучшее по каждой модели, плюсовых: {plus}")
    print("Простой оплачивается, только пока на ноде идет Lium Default Job; у 2-7 карт еще нужен GPU splitting.")
    print("Vast: пересдачу могут счесть нарушением условий; при пополнении картой майнинг запрещен.")
    show_spot(rows[:max(SPOT_ROWS, plus)])


def show_spot(rows):
    for day, provider, gpu, n, cost, c, idle, bid, note in rows:
        income = spot_expected(c, idle)
        no_idle = (spot_expected(c, 0) - cost) * 24
        need = spot_breakeven(cost, c, idle)
        need = "неизвестно" if not c["spot_rate"] else f"{need * 100:.0f}%" if need <= 1 else ">100%"
        util = (f"Spot в среднем {c['spot_util'] * 100:.0f}%" if c["spot_util"] is not None
                else "загрузка Spot неизвестна, в доходе только простой")
        margin = f"; при ставке +{SPOT_BID_MARGIN * 100:.0f}%: {day - bid * SPOT_BID_MARGIN * 24:+.2f}" if bid else ""
        print(f"{provider:<10} {n}x {gpu:<16} аренда ${cost:.3f}/ч  доход ${income:.3f}/ч  "
              f"итог {day:+.2f} $/сут на карту ({day * n:+.2f} $/сут за сервер)\n"
              f"           $/сут на карту без оплаты простоя: {no_idle:+.2f}{margin}; "
              f"ноль при аренде {need} ({util})\n           {note}")


def run():
    lium = fetch_lium()
    offers = []
    for fetch in (fetch_vast, fetch_shadeform, fetch_clore, fetch_clore_bare_metal):
        try:
            offers += fetch()
        except Exception as e:
            print(f"[!] {fetch.__name__}: {type(e).__name__}")
    rows = []
    for provider, gpu, n, price_hr, note in offers:
        c = lium.get(key(gpu))
        if not c:
            continue
        cost = price_hr / n
        day = (c["net"] - cost) * 24
        slope = c["rent"] * 0.95 + c["extra"] - c["idle"]
        breakeven = (cost / PAYOUT_FEE - c["idle"]) / slope if slope > 0 else float("inf")
        rows.append((day, provider, gpu, n, cost, c, breakeven, note))
    rows.sort(key=lambda r: -r[0])
    hosts = [r for r in rows if not r[1].startswith("Clore")]
    plus = [r for r in hosts if r[0] > 0]
    print(f"\nПлюсовых предложений: {len(plus)}" + ("" if plus else ". Ниже 5 ближайших к нулю."))
    show(plus or hosts[:5])
    clore = [r for r in rows if r[1] == "Clore"]
    if clore:
        print(f"\nClore, ноду Lium там не поставить (плюсовых по цене: {sum(r[0] > 0 for r in clore)}):")
        show(clore[:5])


    print("\nClore Bare Metal, долгосрочно с предоплатой (лучшее по каждой модели и сроку 30/180/360 дн):")
    bm = [r for r in rows if r[1] == "Clore BM" and r[0] > 0 and any(f"срок {d} дн" in r[7] for d in (30, 180, 360))]
    show(bm) if bm else print("плюсовых нет")

    run_spot(lium)


def show(rows):
    for day, provider, gpu, n, cost, c, breakeven, note in rows:
        need = f"{max(0, breakeven) * 100:.0f}%" if breakeven <= 1 else ">100%"
        print(f"{provider:<10} {n}x {gpu:<16} ${cost:.3f}/ч  Lium ${c['net']:.3f}/ч (ставка ${c['rent']:.2f})  {day / 24:+.3f} $/ч  "
              f"{day:+.2f} $/сут на карту  ноль при аренде {need} (Secure в среднем {c['util'] * 100:.0f}%)\n           {note}")


if __name__ == "__main__":
    run()
