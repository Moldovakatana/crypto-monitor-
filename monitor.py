"""Monitor crypto: alerte Telegram pentru monede care cresc rapid. Rulează o dată la 5 minute (GitHub Actions)."""
import os, json, time, requests

TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT = str(os.environ["TELEGRAM_CHAT_ID"])
STATE_FILE = "state.json"
API = f"https://api.telegram.org/bot{TOKEN}"
DEFAULTS = {"t15": 10.0, "t1h": 20.0, "t24": 80.0, "vol": 2.0, "minvol": 300_000.0,
            "cooldown": 7200, "paused": False}
STABLES = {"USDC", "FDUSD", "TUSD", "USDP", "DAI", "EUR", "AEUR", "USDE", "XUSD", "BUSD", "PYUSD"}
LEVERAGED = ("UP", "DOWN", "BULL", "BEAR")


def load_state():
    try:
        with open(STATE_FILE) as f:
            s = json.load(f)
    except Exception:
        s = {}
    s.setdefault("cfg", {})
    for k, v in DEFAULTS.items():
        s["cfg"].setdefault(k, v)
    s.setdefault("snap", {}); s.setdefault("last", {}); s.setdefault("offset", 0)
    return s


def save_state(s):
    with open(STATE_FILE, "w") as f:
        json.dump(s, f)


def send(text):
    try:
        requests.post(f"{API}/sendMessage", data={"chat_id": CHAT, "text": text,
                      "disable_web_page_preview": True}, timeout=20)
    except Exception as e:
        print("telegram error", e)


def fetch_binance():
    r = requests.get("https://data-api.binance.vision/api/v3/ticker/24hr", timeout=30)
    r.raise_for_status()
    out = {}
    for t in r.json():
        sym = t["symbol"]
        if not sym.endswith("USDT"):
            continue
        base = sym[:-4]
        if base in STABLES or base.endswith(LEVERAGED):
            continue
        out[base] = (float(t["lastPrice"]), float(t["quoteVolume"]), float(t["priceChangePercent"]))
    return out, "Binance"


def fetch_coingecko():
    out = {}
    for page in (1, 2):
        r = requests.get("https://api.coingecko.com/api/v3/coins/markets",
                         params={"vs_currency": "usd", "order": "market_cap_desc",
                                 "per_page": 250, "page": page}, timeout=30)
        r.raise_for_status()
        for c in r.json():
            b = c["symbol"].upper()
            if b in STABLES or not c.get("current_price"):
                continue
            out.setdefault(b, (float(c["current_price"]), float(c.get("total_volume") or 0),
                               float(c.get("price_change_percentage_24h") or 0)))
    return out, "CoinGecko"


def fetch():
    for f in (fetch_binance, fetch_coingecko):
        try:
            return f()
        except Exception as e:
            print(f.__name__, "failed:", e)
    return None, None


def ref(hist, now, minutes):
    """Snapshot-ul cel mai apropiat de `minutes` în urmă (toleranță ±40%)."""
    best, bd = None, None
    for ts, p, qv in hist:
        d = abs((now - ts) / 60 - minutes)
        if d <= minutes * 0.4 and (bd is None or d < bd):
            best, bd = (ts, p, qv), d
    return best


def commands(s):
    try:
        r = requests.get(f"{API}/getUpdates", params={"offset": s["offset"], "timeout": 0}, timeout=20).json()
    except Exception as e:
        print("getUpdates error", e); return
    c = s["cfg"]
    for u in r.get("result", []):
        s["offset"] = u["update_id"] + 1
        m = u.get("message") or {}
        if str((m.get("chat") or {}).get("id")) != CHAT:
            continue
        if time.time() - m.get("date", 0) > 1800:      # ignoră comenzi vechi
            continue
        parts = (m.get("text") or "").strip().split()
        if not parts:
            continue
        cmd = parts[0].split("@")[0].lower()
        if cmd in ("/start", "/help"):
            send("Comenzi:\n/status - setările curente\n/top - cele mai mari creșteri pe 1h\n"
                 "/pause și /resume - oprește sau pornește alertele\n"
                 "/set 15m 10 - prag creștere 15 min (%)\n/set 1h 20 - prag creștere 1h (%)\n/set 24h 80 - prag creștere 24h (%)\n"
                 "/set vol 2 - creștere minimă a volumului 24h în 15 min (%)\n"
                 "/set minvol 1000000 - volum minim 24h (USDT)\n/set cooldown 120 - minute între alerte pe aceeași monedă\n"
                 "Comenzile sunt citite la fiecare ~5 minute.")
        elif cmd == "/status":
            send(f"{'PAUZĂ' if c['paused'] else 'ACTIV'}\nPrag 15 min: +{c['t15']}%\nPrag 1h: +{c['t1h']}%\nPrag 24h: +{c['t24']}%\n"
                 f"Creștere volum: +{c['vol']}%\nVolum minim 24h: {c['minvol']:,.0f} USDT\n"
                 f"Pauză între alerte: {c['cooldown']//60} min\nMonede urmărite: {len(s['snap'])}")
        elif cmd == "/pause":
            c["paused"] = True; send("Alertele sunt oprite. /resume pentru repornire.")
        elif cmd == "/resume":
            c["paused"] = False; send("Alertele sunt pornite.")
        elif cmd == "/top":
            rows = []
            now = time.time()
            for sym, h in s["snap"].items():
                a = ref(h, now, 60)
                if a and h and a[1] > 0:
                    rows.append(((h[-1][1] / a[1] - 1) * 100, sym))
            rows.sort(reverse=True)
            send("Top 1h:\n" + "\n".join(f"{x:+.1f}%  {n}" for x, n in rows[:10]) if rows else
                 "Încă nu am destule date (sunt necesare ~1h de la pornire).")
        elif cmd == "/set" and len(parts) == 3:
            key = {"15m": "t15", "1h": "t1h", "24h": "t24", "vol": "vol", "minvol": "minvol", "cooldown": "cooldown"}.get(parts[1].lower())
            try:
                val = float(parts[2])
                if key is None or val < 0:
                    raise ValueError
                c[key] = val * 60 if key == "cooldown" else val
                send(f"Setat {parts[1]} = {parts[2]}")
            except ValueError:
                send("Format: /set 15m 4  (chei: 15m, 1h, 24h, vol, minvol, cooldown)")


def scan(s, data, source):
    now, c = time.time(), s["cfg"]
    alerts = []
    for sym, (price, qv, ch24) in data.items():
        hist = s["snap"].get(sym, [])
        a15, a60 = ref(hist, now, 15), ref(hist, now, 60)
        c15 = (price / a15[1] - 1) * 100 if a15 and a15[1] > 0 else None
        c1h = (price / a60[1] - 1) * 100 if a60 and a60[1] > 0 else None
        base = a15 or a60
        volg = (qv / base[2] - 1) * 100 if base and base[2] > 0 else None
        hit = (c15 is not None and c15 >= c["t15"]) or (c1h is not None and c1h >= c["t1h"])
        hit24 = ch24 >= c["t24"]
        if (((hit and volg is not None and volg >= c["vol"]) or hit24) and qv >= c["minvol"]
                and now - s["last"].get(sym, 0) >= c["cooldown"]):
            alerts.append((c15 if c15 is not None else 0, sym, price, c15, c1h, ch24, volg, qv))
            s["last"][sym] = now
        hist.append([now, price, qv])
        s["snap"][sym] = [h for h in hist if now - h[0] <= 9000]
    for k in [k for k in s["snap"] if k not in data]:
        del s["snap"][k]
    if not c["paused"]:
        for _, sym, price, c15, c1h, ch24, volg, qv in sorted(alerts, reverse=True)[:8]:
            f = lambda v: "n/a" if v is None else f"{v:+.1f}%"
            send(f"🚀 {sym}  {price:g} USDT\n15 min: {f(c15)} | 1h: {f(c1h)} | 24h: {ch24:+.1f}%\n"
                 f"Volum 24h: {qv/1e6:.2f}M USDT" + ("" if volg is None else f" (în creștere cu {volg:.1f}% în 15 min)") + "\n"
                 f"Atenție: mișcarea a avut deja loc, verifică înainte să intri.\n"
                 f"https://www.binance.com/en/trade/{sym}_USDT   [{source}]")
    return len(alerts)


def main():
    s = load_state()
    commands(s)
    data, source = fetch()
    if data:
        n = scan(s, data, source)
        print(f"{source}: {len(data)} monede, {n} alerte")
    else:
        print("Nu am putut prelua datele.")
    save_state(s)


if __name__ == "__main__":
    main()
