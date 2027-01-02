"""Monitor crypto: alerte Telegram (creșteri rapide) + RADAR (semne dinainte) cu auto-verificare. Rulează la 5 minute."""
import os, json, time, random, requests

TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT = str(os.environ["TELEGRAM_CHAT_ID"])
STATE_FILE = "state.json"
API = f"https://api.telegram.org/bot{TOKEN}"
DEFAULTS = {"t15": 30.0, "t1h": 50.0, "t4h": 80.0, "t24": 100.0, "vol": 2.0, "minvol": 300_000.0,
            "cooldown": 7200, "paused": False,
            "pacct": 100.0, "psize": 5.0, "pstep": 95.0, "ptp": 25.0, "pconf": 10.0, "psl": 30.0, "prisk": 2.0,
            "t7": 100.0, "wcool": 172800, "report": False, "w7on": False, "paperon": False,
            "radar": True, "rmax": 3, "rcnt": 30.0, "rvol": 15.0, "rprice": 3.0, "rminvol": 500_000.0}
STABLES = {"USDC", "FDUSD", "TUSD", "USDP", "DAI", "EUR", "AEUR", "USDE", "XUSD", "BUSD", "PYUSD"}
LEVERAGED = ("UP", "DOWN", "BULL", "BEAR")
DAY = 86400
PK = ("pacct", "psize", "pstep", "ptp", "pconf", "psl", "prisk")
FEE = 0.0010          # 0,05% la intrare + 0,05% la ieșire


def load_state():
    try:
        with open(STATE_FILE) as f:
            s = json.load(f)
    except Exception:
        s = {}
    s.setdefault("cfg", {})
    for k, v in DEFAULTS.items():
        s["cfg"].setdefault(k, v)
    for k, v in (("snap", {}), ("last", {}), ("last_r", {}), ("offset", 0),
                 ("track", []), ("done", []), ("ctrl_ts", 0), ("known", []), ("newlog", []), ("paper", []), ("paper_done", []), ("last_p", {}),
                 ("runs", []), ("cnt", {}), ("hb_ts", 0), ("w7", {}), ("w7_ts", 0), ("last_w", {}), ("w7_err_ts", 0), ("r_sent", [])):
        s.setdefault(k, v)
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
        out[base] = (float(t["lastPrice"]), float(t["quoteVolume"]),
                     float(t["priceChangePercent"]), int(t.get("count", 0)))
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
                               float(c.get("price_change_percentage_24h") or 0), 0))
    return out, "CoinGecko"


def fetch():
    for f in (fetch_binance, fetch_coingecko):
        try:
            return f()
        except Exception as e:
            print(f.__name__, "failed:", e)
    return None, None


def ref(hist, now, minutes, tol=0.4):
    """Snapshot-ul cel mai apropiat de `minutes` în urmă (toleranță implicită ±40%)."""
    best, bd = None, None
    for h in hist:
        d = abs((now - h[0]) / 60 - minutes)
        if d <= minutes * tol and (bd is None or d < bd):
            best, bd = h, d
    return best


def stats_text(s):
    lines = []
    for g, name in (("radar", "RADAR volum"), ("radar_t", "RADAR tranzacții"),
                    ("new", "MONEDE NOI"), ("ctrl", "CONTROL (monede la întâmplare)")):
        d = sorted(x[1] for x in s["done"] if x[0] == g)
        n = len(d)
        if n == 0:
            lines.append(f"{name}: încă nicio măsurătoare terminată (fiecare durează 24h).")
            continue
        p = lambda t: 100 * sum(v >= t for v in d) / n
        lines.append(f"{name}: {n} cazuri\n  au urcat cel puțin +10% (vârf în 24h): {p(10):.0f}%\n"
                     f"  cel puțin +30%: {p(30):.0f}%\n  cel puțin +80%: {p(80):.0f}%\n  creșterea mediană la vârf: {d[n//2]:+.1f}%")
    lines.append("Radarul merită doar dacă ARATĂ clar mai bine decât CONTROLUL și are cel puțin 30-50 de cazuri.")
    return "\n".join(lines)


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
        if time.time() - m.get("date", 0) > 1800:
            continue
        parts = (m.get("text") or "").strip().split()
        if not parts:
            continue
        cmd = parts[0].split("@")[0].lower()
        if cmd in ("/start", "/help"):
            send("Comenzi:\n/status - setările curente\n/top - cele mai mari creșteri pe 1h\n"
                 "/stats - cât de bun e radarul (față de monede alese la întâmplare)\n"
                 "/pause și /resume - oprește sau pornește alertele\n/radar on sau /radar off\n"
                 "/set 15m 30 - prag creștere 15 min (%)\n/set 1h 50 - prag creștere 1h (%)\n/set 4h 80 - prag creștere 4h (%)\n/set 24h 100 - prag creștere 24h (%)\n/set 7d 100 - prag creștere 7 zile (%)\n/set wcool 48 - ore între alerte pe 7 zile pentru aceeași monedă\n"
                 "/set vol 2 - creștere minimă volum 24h în 15 min (%)\n/set minvol 300000 - volum minim 24h (USDT)\n"
                 "/set cooldown 120 - minute între alerte pe aceeași monedă\n"
                 "/paper - rezultatele simulării pe hârtie (/paper on și /paper off pornesc sau opresc simularea)\n/report on sau /report off - raportul zilnic\n/weekly on sau /weekly off - alertele pe 7 zile\n/new - ultimele monede noi apărute pe Binance\n/set ptp 25 (câștig țintă %), psl 30 (stop %), pconf 10 (confirmare %), pstep 95, psize 5, pacct 100, prisk 2\n/set rvol 15 - radar: creștere volum în 2h (%)\n/set rcnt 30 - radar: creștere tranzacții în 2h (%)\n/set rmax 3 - radar: câte mesaje maxim pe oră (restul sunt măsurate fără mesaj)\n/set rprice 3 - radar: preț maxim mișcat în 2h (%)\n"
                 "/set rminvol 500000 - radar: volum minim 24h\nComenzile sunt citite la fiecare ~5 minute.")
        elif cmd == "/status":
            send(f"{'PAUZĂ' if c['paused'] else 'ACTIV'}\nPrag 15 min: +{c['t15']}%\nPrag 1h: +{c['t1h']}%\nPrag 4h: +{c['t4h']}%\nPrag 24h: +{c['t24']}%\nPrag 7 zile: +{c['t7']}%\n"
                 f"Creștere volum: +{c['vol']}%\nVolum minim 24h: {c['minvol']:,.0f} USDT\n"
                 f"Pauză între alerte: {c['cooldown']//60} min\n"
                 f"Radar: {'pornit' if c['radar'] else 'oprit'} (max {c['rmax']:.0f} mesaje/oră; volum +{c['rvol']}% în 2h, preț sub ±{c['rprice']}%, volum minim {c['rminvol']:,.0f})\n"
                 f"{run_stats(s)}\nRaport zilnic: {'pornit' if c['report'] else 'oprit'} | Alerte 7 zile: {'pornite' if c['w7on'] else 'oprite'} | Simulare pe hârtie: {'pornită' if c['paperon'] else 'oprită'}\nMonede urmărite: {len(s['snap'])} | monede noi găsite: {len(s['newlog'])} | măsurători în curs: {len(s['track'])} | terminate: {len(s['done'])}")
        elif cmd == "/pause":
            c["paused"] = True; send("Alertele sunt oprite. /resume pentru repornire.")
        elif cmd == "/resume":
            c["paused"] = False; send("Alertele sunt pornite.")
        elif cmd == "/radar" and len(parts) == 2 and parts[1].lower() in ("on", "off"):
            c["radar"] = parts[1].lower() == "on"; send(f"Radar {'pornit' if c['radar'] else 'oprit'}.")
        elif cmd == "/new":
            rows = []
            for ts, sym, p0 in s["newlog"][-10:][::-1]:
                h = s["snap"].get(sym)
                now_p = h[-1][1] if h else None
                ch = "" if not now_p or not p0 else f" ({(now_p / p0 - 1) * 100:+.0f}% de la apariție)"
                rows.append(f"{sym}: apărută acum {(time.time() - ts) / 3600:.1f}h{ch}")
            send("Ultimele monede noi:\n" + "\n".join(rows) if rows else "Nicio monedă nouă găsită încă.")
        elif cmd in ("/report", "/weekly", "/paper") and len(parts) == 2 and parts[1].lower() in ("on", "off"):
            key = {"/report": "report", "/weekly": "w7on", "/paper": "paperon"}[cmd]
            name = {"/report": "Raportul zilnic", "/weekly": "Alertele pe 7 zile", "/paper": "Simularea pe hârtie"}[cmd]
            c[key] = parts[1].lower() == "on"
            send(f"{name}: {'pornit' if c[key] else 'oprit'}.")
        elif cmd == "/paper":
            send(paper_text(s))
        elif cmd == "/stats":
            send(stats_text(s))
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
            key = {"15m": "t15", "1h": "t1h", "4h": "t4h", "24h": "t24", "7d": "t7", "wcool": "wcool", "vol": "vol", "minvol": "minvol", "cooldown": "cooldown",
                   "rvol": "rvol", "rcnt": "rcnt", "rmax": "rmax", "pacct": "pacct", "psize": "psize", "pstep": "pstep", "ptp": "ptp", "pconf": "pconf", "psl": "psl", "prisk": "prisk", "rprice": "rprice", "rminvol": "rminvol"}.get(parts[1].lower())
            try:
                val = float(parts[2])
                if key is None or val < 0:
                    raise ValueError
                c[key] = val * 60 if key == "cooldown" else val * 3600 if key == "wcool" else val
                send(f"Setat {parts[1]} = {parts[2]}")
            except ValueError:
                send("Format: /set 15m 10  (chei: 15m, 1h, 4h, 24h, 7d, wcool, vol, minvol, cooldown, rvol, rcnt, rprice, rminvol)")


def scan(s, data, source):
    now, c = time.time(), s["cfg"]
    alerts = []
    for sym, (price, qv, ch24, cnt) in data.items():
        hist = s["snap"].get(sym, [])
        a15, a60, a240 = ref(hist, now, 15, 1.0), ref(hist, now, 60), ref(hist, now, 240)
        c15 = (price / a15[1] - 1) * 100 if a15 and a15[1] > 0 else None
        c1h = (price / a60[1] - 1) * 100 if a60 and a60[1] > 0 else None
        c4h = (price / a240[1] - 1) * 100 if a240 and a240[1] > 0 else None
        base = a15 or a60 or a240
        volg = (qv / base[2] - 1) * 100 if base and base[2] > 0 else None
        hit = ((c15 is not None and c15 >= c["t15"]) or (c1h is not None and c1h >= c["t1h"])
               or (c4h is not None and c4h >= c["t4h"]))
        hit24 = ch24 >= c["t24"]
        if (((hit and volg is not None and volg >= c["vol"]) or hit24) and qv >= c["minvol"]
                and now - s["last"].get(sym, 0) >= c["cooldown"]):
            alerts.append((max(x for x in (c15, c1h, c4h, 0) if x is not None), sym, price, c15, c1h, c4h, ch24, volg, qv))
            s["last"][sym] = now
        if c["paperon"] and hit24 and qv >= c["minvol"] and now - s["last_p"].get(sym, 0) >= 3 * DAY:
            paper_new(s, sym, price, now)
            s["last_p"][sym] = now
        if not hist or now - hist[-1][0] >= 120:         # nu salva două puncte la mai puțin de 2 minute
            hist.append([now, price, qv, cnt])
        s["snap"][sym] = [h for h in hist if now - h[0] <= 18000]
    for k in [k for k in s["snap"] if k not in data]:
        del s["snap"][k]
    if not c["paused"]:
        for _, sym, price, c15, c1h, c4h, ch24, volg, qv in sorted(alerts, reverse=True)[:8]:
            f = lambda v: "n/a" if v is None else f"{v:+.1f}%"
            send(f"🚀 {sym}  {price:g} USDT\n15 min: {f(c15)} | 1h: {f(c1h)} | 4h: {f(c4h)} | 24h: {ch24:+.1f}%\n"
                 f"Volum 24h: {qv/1e6:.2f}M USDT" + ("" if volg is None else f" (în creștere cu {volg:.1f}% față de ultima verificare)") + "\n"
                 f"Atenție: mișcarea a avut deja loc, verifică înainte să intri.\n"
                 f"https://www.binance.com/en/trade/{sym}_USDT   [{source}]")
    return len(alerts)


def radar(s, data):
    """Semn: volumul crește mult în ultimele ~2h, dar prețul abia s-a mișcat și moneda nu a explodat deja."""
    now, c = time.time(), s["cfg"]
    # 1) actualizează măsurătorile în curs și închide-le după 24h
    still = []
    for t in s["track"]:
        d = data.get(t["sym"])
        if d:
            t["mx"] = max(t["mx"], d[0]); t["last"] = d[0]
        if now - t["ts"] >= DAY:
            s["done"].append([t["g"], (t["mx"] / t["p0"] - 1) * 100, (t["last"] / t["p0"] - 1) * 100, t.get("f")])
        else:
            still.append(t)
    s["track"] = still
    s["done"] = s["done"][-3000:]
    if not c["radar"]:
        return 0
    ok = lambda ch24, qv: -5 <= ch24 <= 15 and qv >= c["rminvol"]
    found = []
    for sym, (price, qv, ch24, cnt) in data.items():
        a = ref(s["snap"].get(sym, []), now, 120, 0.6)
        if not a or a[2] <= 0 or a[1] <= 0 or not ok(ch24, qv):
            continue
        volg = (qv / a[2] - 1) * 100
        pchg = (price / a[1] - 1) * 100
        cntg = (cnt / a[3] - 1) * 100 if len(a) > 3 and a[3] > 0 and cnt > 0 else None
        grp = "radar" if volg >= c["rvol"] else ("radar_t" if cntg is not None and cntg >= c["rcnt"] else None)
        if grp and abs(pchg) <= c["rprice"] and now - s["last_r"].get(sym, 0) >= 12 * 3600:
            found.append((volg, sym, price, pchg, ch24, qv, cntg))
            s["last_r"][sym] = now
            s["track"].append({"sym": sym, "ts": now, "p0": price, "mx": price, "last": price, "g": grp,
                               "f": {"vol": round(volg, 1), "trades": None if cntg is None else round(cntg, 1), "pr": round(pchg, 2), "d24": round(ch24, 1), "qv": round(qv)}})
    # 2) grup de control (30 de monede la întâmplare), la fiecare 12h, care trec doar filtrele de bază
    if now - s["ctrl_ts"] >= 12 * 3600:
        pool = [k for k, v in data.items() if ok(v[2], v[1]) and k not in {t["sym"] for t in s["track"]}]
        for sym in random.sample(pool, min(30, len(pool))):
            p = data[sym][0]
            s["track"].append({"sym": sym, "ts": now, "p0": p, "mx": p, "last": p, "g": "ctrl"})
        s["ctrl_ts"] = now
    if not c["paused"] and found:
        s["r_sent"] = [t for t in s["r_sent"] if now - t < 3600]
        room = max(0, int(c["rmax"]) - len(s["r_sent"]))
        ordered = sorted(found, reverse=True)
        msgs = []
        for volg, sym, price, pchg, ch24, qv, cntg in ordered[:room]:
            msgs.append(f"👀 RADAR: {sym}  {price:g} USDT\nVolum 24h: {qv/1e6:.2f}M USDT, în creștere cu {volg:.0f}% în ultimele ~2h\n"
                        f"Prețul s-a mișcat doar {pchg:+.1f}% în 2h (24h: {ch24:+.1f}%)" +
                        ("" if cntg is None else f"\nNumărul de tranzacții: {cntg:+.0f}% în 2h") +
                        f"\nNu e o promisiune: e doar un semn de interes neobișnuit. Rezultatul se măsoară automat (/stats).\n"
                        f"https://www.binance.com/en/trade/{sym}_USDT")
        extra = len(ordered) - len(msgs)
        if msgs and extra > 0:
            msgs[-1] += f"\n\n(+{extra} semnale radar în plus nu au fost trimise ca mesaj; sunt măsurate automat)"
        for m in msgs:
            send(m); s["r_sent"].append(now)
    return len(found)


def paper_new(s, sym, price, now, src="24h"):
    c = s["cfg"]
    s["paper"].append({"sym": sym, "ts": now, "src": src, "p0": price, "peak": price, "mx": price, "last": price,
                       "k": {k: c[k] for k in PK},
                       "A": {"st": "open", "e": [price], "pnl": None},
                       "B": {"st": "wait", "e": None, "n": 0, "pnl": None}})


def paper(s, data):
    """Simulare pe hârtie (fără bani): A = planul cu adăugări la +95%, B = intrare confirmată + stop-loss."""
    now, keep = time.time(), []
    for z in s["paper"]:
        d = data.get(z["sym"])
        if d is None and now - z["ts"] <= 7 * DAY:
            keep.append(z); continue
        price = d[0] if d else z["last"]
        k = z["k"]
        z["last"] = price; z["peak"] = max(z["peak"], price); z["mx"] = max(z["mx"], price)
        A, B = z["A"], z["B"]
        if A["st"] == "open":
            n, step = k["psize"], 1 + k["pstep"] / 100
            while price >= A["e"][-1] * step:
                A["e"].append(A["e"][-1] * step)
            tot = n * len(A["e"]); units = sum(n / e for e in A["e"]); avg = tot / units
            pnl = sum(n * (1 - price / e) for e in A["e"]); fees = tot * FEE
            if k["pacct"] + pnl <= 0:
                A["st"], A["pnl"] = "liq", -k["pacct"]
            elif price <= avg * (1 - k["ptp"] / 100):
                A["st"], A["pnl"] = "tp", tot * k["ptp"] / 100 - fees
            elif now - z["ts"] > 7 * DAY:
                A["st"], A["pnl"] = "timeout", pnl - fees
        if B["st"] == "wait":
            if price <= z["peak"] * (1 - k["pconf"] / 100):
                B["st"], B["e"] = "open", price
                B["n"] = min(k["pacct"], k["prisk"] / 100 * k["pacct"] / (k["psl"] / 100))
            elif now - z["ts"] > 2 * DAY:
                B["st"], B["pnl"] = "none", 0.0
        elif B["st"] == "open":
            e, n = B["e"], B["n"]; fee = n * FEE
            if price >= e * (1 + k["psl"] / 100):
                B["st"], B["pnl"] = "sl", -n * k["psl"] / 100 - fee
            elif price <= e * (1 - k["ptp"] / 100):
                B["st"], B["pnl"] = "tp", n * k["ptp"] / 100 - fee
            elif now - z["ts"] > 7 * DAY:
                B["st"], B["pnl"] = "timeout", n * (1 - price / e) - fee
        if A["st"] != "open" and B["st"] not in ("wait", "open"):
            rec = {"sym": z["sym"], "src": z.get("src", "24h"), "mx": (z["mx"] / z["p0"] - 1) * 100, "A": [A["st"], A["pnl"], len(A["e"])], "B": [B["st"], B["pnl"]]}
            s["paper_done"].append(rec)
            if not s["cfg"]["paused"]:
                name = {"tp": "câștig", "liq": "LICHIDAT", "timeout": "închis la 7 zile", "sl": "stop-loss", "none": "fără intrare"}
                send(f"📝 Simulare {z['sym']} încheiată (prețul a urcat cel mult {rec['mx']:+.0f}% după alertă)\n"
                     f"Planul A (adăugări): {name[A['st']]}, {A['pnl']:+.2f}$ ({len(A['e'])} poziții)\n"
                     f"Planul B (confirmare + stop): {name[B['st']]}, {B['pnl']:+.2f}$")
        else:
            keep.append(z)
    s["paper"] = keep
    s["paper_done"] = s["paper_done"][-1000:]


def paper_block(d, k, title):
    n = len(d)
    cnt = lambda g, st: sum(1 for x in d if x[g][0] == st)
    A = [x["A"][1] for x in d]
    B = [x["B"][1] for x in d if x["B"][0] != "none"]
    more = lambda t: 100 * sum(1 for x in d if x["mx"] >= t) / n
    out = [f"{title}: {n} cazuri terminate",
           f"  după alertă prețul a mai urcat ≥ +95%: {more(95):.0f}% din cazuri, ≥ +200%: {more(200):.0f}%",
           f"  PLAN A (adăugări la +{k['pstep']:.0f}%): câștig {cnt('A','tp')}, lichidat {cnt('A','liq')}, 7 zile {cnt('A','timeout')}"
           f" | total {sum(A):+.2f}$ | cel mai rău {min(A):+.2f}$"]
    if B:
        out.append(f"  PLAN B (intrare după -{k['pconf']:.0f}%, stop +{k['psl']:.0f}%): {len(B)} intrări, câștig {cnt('B','tp')}, "
                   f"stop {cnt('B','sl')}, 7 zile {cnt('B','timeout')} | total {sum(B):+.2f}$ | cel mai rău {min(B):+.2f}$")
    else:
        out.append("  PLAN B: nicio intrare încă.")
    return out


def paper_text(s):
    d, k = s["paper_done"], s["cfg"]
    if not d:
        return f"Simulare pe hârtie: încă niciun caz terminat ({len(s['paper'])} în curs). Fiecare durează de la câteva ore până la 7 zile."
    out = [f"SIMULARE PE HÂRTIE (cont {k['pacct']:.0f}$, fără bani reali)"]
    for src, title in (("24h", "Alerte pe 24 de ore"), ("7d", "Alerte pe 7 zile")):
        sub = [x for x in d if x.get("src", "24h") == src]
        if sub:
            out += [""] + paper_block(sub, k, title)
    out.append("\nFolosește cifrele doar după cel puțin 30 de cazuri pe grup. Simularea vede prețul doar din 5 în 5 minute și nu e perfectă.")
    return "\n".join(out)


def run_stats(s):
    now = time.time()
    r = [t for t in s["runs"] if now - t <= DAY]
    if len(r) < 2:
        return f"Rulări în ultimele 24h: {len(r)}"
    gaps = sorted((b - a) / 60 for a, b in zip(r, r[1:]))
    return f"Rulări în 24h: {len(r)} | pauză mediană: {gaps[len(gaps)//2]:.0f} min | cea mai lungă: {gaps[-1]:.0f} min"


def refresh_w7(s, data, source):
    """Variația pe 7 zile, cerută direct de la Binance (nu depinde de istoricul scriptului). Reînnoită la ~30 min."""
    now = time.time()
    if source != "Binance" or now - s["w7_ts"] < 1800:
        return
    syms = [k for k, v in data.items() if v[1] >= s["cfg"]["minvol"]]
    out = {}
    try:
        for i in range(0, len(syms), 100):
            chunk = [x + "USDT" for x in syms[i:i + 100]]
            r = requests.get("https://data-api.binance.vision/api/v3/ticker",
                             params={"symbols": json.dumps(chunk, separators=(",", ":")), "windowSize": "7d"}, timeout=30)
            r.raise_for_status()
            for t in r.json():
                pc = t.get("priceChangePercent")
                out[t["symbol"][:-4]] = float(pc) if pc is not None else (float(t["lastPrice"]) / float(t["openPrice"]) - 1) * 100
        s["w7"], s["w7_ts"] = out, now
    except Exception as e:
        print("7d failed:", e)
        s["w7_ts"] = now - 1200                      # încearcă din nou peste ~10 minute
        if now - s["w7_err_ts"] > DAY:
            s["w7_err_ts"] = now
            send("⚠️ Nu pot lua variația pe 7 zile de la Binance. Alertele pe 7 zile sunt oprite temporar (restul merge).")


def weekly_alerts(s, data):
    now, c, n = time.time(), s["cfg"], 0
    for sym, w in sorted(s["w7"].items(), key=lambda kv: -kv[1]):
        d = data.get(sym)
        if not d or w < c["t7"] or d[1] < c["minvol"]:
            continue
        if now - s["last_w"].get(sym, 0) < c["wcool"] or now - s["last"].get(sym, 0) < DAY:
            continue
        s["last_w"][sym] = now; n += 1
        price, qv, ch24, _ = d
        if c["paperon"] and now - s["last_p"].get(sym, 0) >= 3 * DAY:
            paper_new(s, sym, price, now, "7d"); s["last_p"][sym] = now
        if not c["paused"] and n <= 8:
            send(f"📅 SĂPTĂMÂNĂ: {sym}  {price:g} USDT\n7 zile: {w:+.0f}%" + (" (peste 150%!)" if w >= 150 else "") +
                 f" | azi (24h): {ch24:+.1f}%\nVolum 24h: {qv/1e6:.2f}M USDT\n"
                 f"Atenție: o parte din mișcare s-a petrecut deja, poate acum câteva zile. Uită-te la grafic înainte să intri.\n"
                 f"https://www.binance.com/en/trade/{sym}_USDT")
    return n


def radar_summary(s):
    def rate(groups):
        d = [x[1] for x in s["done"] if x[0] in groups]
        return len(d), (100 * sum(v >= 10 for v in d) / len(d) if d else 0)
    nr, pr = rate(("radar", "radar_t")); nc, pc = rate(("ctrl",))
    if nr < 10 or nc < 10:
        return f"Radar: {nr} cazuri terminate, control: {nc} (încă prea puține pentru concluzii)"
    return f"Radar vs control (au urcat ≥10% în 24h): radar {pr:.0f}% din {nr} cazuri, control {pc:.0f}% din {nc}"


def heartbeat(s):
    now = time.time()
    if s["hb_ts"] == 0:
        s["hb_ts"] = now; return
    if now - s["hb_ts"] < DAY or s["cfg"]["paused"]:
        return
    c = s["cnt"]
    send(f"📊 Raport zilnic: monitorul este activ.\n{run_stats(s)}\n"
         f"Alerte în ultimele 24h: pump {c.get('a', 0)} | 7 zile {c.get('w', 0)} | radar {c.get('r', 0)} | monede noi {c.get('n', 0)}\n"
         f"{radar_summary(s)}\nSimulări terminate: {len(s['paper_done'])}\n(/status, /stats, /paper pentru detalii)")
    s["cnt"], s["hb_ts"] = {}, now


def new_listings(s, data, source):
    """Monede apărute pe Binance de la ultima verificare (doar cu date Binance)."""
    if source != "Binance":
        return 0
    now, known = time.time(), set(s["known"])
    if not known:                       # prima rulare: doar memorăm ce există deja
        s["known"] = sorted(data)
        return 0
    new = [k for k in data if k not in known]
    s["known"] = sorted(known | set(data))
    if not new or len(new) > 15:        # prea multe deodată = probabil defecțiune de date
        return 0
    for sym in new:
        price, qv, ch24, cnt = data[sym]
        s["newlog"].append([now, sym, price])
        s["track"].append({"sym": sym, "ts": now, "p0": price, "mx": price, "last": price, "g": "new"})
        if not s["cfg"]["paused"]:
            send(f"🆕 MONEDĂ NOUĂ pe Binance: {sym}  {price:g} USDT\nVolum 24h: {qv/1e6:.2f}M USDT | tranzacții: {cnt}\n"
                 f"Primele ore sunt foarte nesigure: prețul poate urca sau cădea brusc, iar mulți pierd bani aici.\n"
                 f"Rezultatul se măsoară automat în 24h (/stats).\nhttps://www.binance.com/en/trade/{sym}_USDT")
    s["newlog"] = s["newlog"][-200:]
    return len(new)


def main():
    s = load_state()
    commands(s)
    data, source = fetch()
    if data:
        s["runs"].append(time.time()); s["runs"] = s["runs"][-400:]
        cfg = s["cfg"]
        if cfg["w7on"]: refresh_w7(s, data, source)
        n = scan(s, data, source)
        w = weekly_alerts(s, data) if cfg["w7on"] else 0
        r = radar(s, data)
        nw = new_listings(s, data, source)
        if cfg["paperon"]: paper(s, data)
        else: s["paper"] = []                      # simulare oprită: nu ținem cazuri deschise
        for k, v in (("a", n), ("w", w), ("r", r), ("n", nw)):
            s["cnt"][k] = s["cnt"].get(k, 0) + v
        if cfg["report"]: heartbeat(s)
        print(f"{source}: {len(data)} monede, {n} alerte, {w} alerte 7 zile (date 7d: {len(s['w7'])} monede), {r} semnale radar, {nw} monede noi, "
              f"{len(s['track'])} măsurători în curs | {run_stats(s)}")
    else:
        print("Nu am putut prelua datele.")
    save_state(s)


if __name__ == "__main__":
    main()
