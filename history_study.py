#!/usr/bin/env python3
"""Studiu istoric Binance (spot, perechi USDT, lumânări de 1 oră).
Întrebare: ce se vede ÎNAINTE ca o monedă să urce mult într-un interval scurt, comparat cu toate celelalte ore normale?
Regulile sunt alese pe prima parte a perioadei (70%) și verificate pe ultima parte (30%), pe care nu au fost „văzute".
"""
import os, sys, time, itertools
import numpy as np, pandas as pd, requests

BASE = "https://data-api.binance.vision"
STABLES = {"USDC", "FDUSD", "TUSD", "USDP", "DAI", "EUR", "AEUR", "USDE", "XUSD", "BUSD", "PYUSD"}
LEVERAGED = ("UP", "DOWN", "BULL", "BEAR")
CFG = dict(days=int(os.environ.get("STUDY_DAYS") or 120), pre=float(os.environ.get("MAX_PRE24") or 10),
           min_vol=float(os.environ.get("MIN_DAILY_VOL") or 500_000), events=[(24, float(os.environ.get("EVENT_PCT") or 30)), (6, 15.0)],
           rvol=15.0, rprice=3.0)
NAMES = {"vol_2h": "volum ultimele 2h față de normal (×)", "vol_6h": "volum ultimele 6h față de normal (×)",
         "vol_24h": "volum ultimele 24h față de normal (×)", "trades_2h": "nr. tranzacții 2h față de normal (×)",
         "roll24_growth_2h": "creștere volum pe 24h în ultimele 2h (%)", "range_ratio": "cât de agitat e prețul față de normal (×)",
         "ret_2h": "mișcare preț 2h (%)", "ret_6h": "mișcare preț 6h (%)", "ret_24h": "mișcare preț 24h (%)",
         "ret_7d": "mișcare preț 7 zile (%)", "dist_high_7d": "distanța față de maximul pe 7 zile (%)", "liq_usdt": "volum zilnic mediu (USDT)"}
FEATS = list(NAMES)


def get_json(url, params, tries=4):
    for k in range(tries):
        try:
            r = requests.get(url, params=params, timeout=30)
            if r.status_code in (418, 429):
                time.sleep(30 * (k + 1)); continue
            r.raise_for_status()
            return r.json()
        except Exception:
            if k == tries - 1: raise
            time.sleep(2 * (k + 1))


def list_symbols():
    out = []
    for x in get_json(BASE + "/api/v3/ticker/24hr", {}):
        s = x["symbol"]
        if not s.endswith("USDT"): continue
        b = s[:-4]
        if b in STABLES or b.endswith(LEVERAGED) or float(x["quoteVolume"]) < 100_000: continue
        out.append(s)
    return sorted(out)


def fetch_klines(sym, hours):
    end, rows, now = int(time.time() * 1000), [], int(time.time() * 1000)
    while len(rows) < hours:
        k = get_json(BASE + "/api/v3/klines", {"symbol": sym, "interval": "1h", "limit": 1000, "endTime": end})
        if not k: break
        rows = k + rows; end = k[0][0] - 1
        if len(k) < 1000: break
        time.sleep(0.12)
    rows = [r for r in rows if r[6] < now][-hours:]
    if not rows: return None
    df = pd.DataFrame({"o": [float(r[1]) for r in rows], "h": [float(r[2]) for r in rows], "l": [float(r[3]) for r in rows],
                       "c": [float(r[4]) for r in rows], "q": [float(r[7]) for r in rows], "n": [float(r[8]) for r in rows]},
                      index=pd.to_datetime([r[0] for r in rows], unit="ms"))
    return df[~df.index.duplicated()].sort_index()


def build(df, cfg, win_start):
    df = df.reindex(pd.date_range(df.index[0], df.index[-1], freq="h"))
    for col in ("o", "h", "l", "c"): df[col] = df[col].ffill()
    df["q"], df["n"] = df["q"].fillna(0), df["n"].fillna(0)
    c, h, l, q, n = df.c, df.h, df.l, df.q, df.n
    base = lambda s, w: s.shift(w).rolling(168, min_periods=120).mean() * w
    f = pd.DataFrame(index=df.index)
    for w in (2, 6, 24): f[f"vol_{w}h"] = q.rolling(w).sum() / base(q, w).replace(0, np.nan)
    f["trades_2h"] = n.rolling(2).sum() / base(n, 2).replace(0, np.nan)
    f["roll24_growth_2h"] = (q.rolling(24).sum() / q.shift(2).rolling(24).sum().replace(0, np.nan) - 1) * 100
    for nm, w in (("2h", 2), ("6h", 6), ("24h", 24), ("7d", 168)): f[f"ret_{nm}"] = (c / c.shift(w) - 1) * 100
    rng = (h - l) / c
    f["range_ratio"] = rng.rolling(24).mean() / rng.shift(24).rolling(168, min_periods=120).mean().replace(0, np.nan)
    f["dist_high_7d"] = (c / h.rolling(168, min_periods=120).max() - 1) * 100
    f["liq_usdt"] = q.rolling(168, min_periods=120).sum() / 7
    f["listed_late"] = df.index[0] > win_start + pd.Timedelta(days=3)
    for H, X in cfg["events"]:
        fwd = (h.iloc[::-1].rolling(H).max().iloc[::-1].shift(-1) / c - 1) * 100
        raw = (fwd >= X) & fwd.notna()
        prev = raw.shift(1, fill_value=False).astype(float).rolling(H, min_periods=1).max() > 0
        f[f"fwd{H}"], f[f"raw{H}"], f[f"start{H}"] = fwd, raw, raw & ~prev
    return f


def pool_of(frames, cfg):
    start = min(df.index[0] for df in frames.values())
    parts = []
    for sym, df in frames.items():
        if len(df) < 24 * 14: continue
        f = build(df, cfg, start); f["sym"] = sym; f["ts"] = ((f.index - pd.Timestamp("1970-01-01")) // pd.Timedelta(seconds=1)).to_numpy()
        parts.append(f)
    P = pd.concat(parts, ignore_index=True)
    P["elig"] = P[FEATS].notna().all(axis=1) & (P.liq_usdt >= cfg["min_vol"]) & (P.ret_24h.abs() <= cfg["pre"])
    return P


def lift_row(ev, n, base):
    return (ev / n) / base if n and base else float("nan")


def analyze(P, H, X, cfg):
    m = P.elig & P[f"fwd{H}"].notna() & (~P[f"raw{H}"] | P[f"start{H}"])
    D = P[m].reset_index(drop=True)
    y = D[f"start{H}"].to_numpy(bool)
    res = {"H": H, "X": X, "hours": len(D), "events": int(y.sum()), "base": y.mean() if len(D) else 0}
    if res["events"] < 10:
        res["note"] = "prea puține evenimente pentru concluzii"; return res
    base = res["base"]
    # 1) pe fiecare indicator separat, pe 5 grupe egale
    rows = []
    for f in FEATS:
        v = D[f].to_numpy(float)
        edges = np.unique(np.quantile(v, [0.2, 0.4, 0.6, 0.8]))
        b = np.digitize(v, edges)
        for k in range(len(edges) + 1):
            sel = b == k; n = int(sel.sum()); ev = int(y[sel].sum())
            if n and ev >= 8:
                z = (ev - n * base) / np.sqrt(n * base * (1 - base))
                lo = edges[k - 1] if k > 0 else -np.inf; hi = edges[k] if k < len(edges) else np.inf
                rows.append((f, lo, hi, n, ev, lift_row(ev, n, base), z))
    res["buckets"] = sorted(rows, key=lambda r: -r[5])
    # 2) reguli (1-2 condiții), alese pe 70% din timp, verificate pe ultimele 30%
    ts = D.ts.to_numpy(); cut = np.quantile(ts, 0.7)
    tr = ts <= cut - H * 3600; te = ts > cut
    ytr, yte = y[tr], y[te]; res["tr_ev"], res["te_ev"] = int(ytr.sum()), int(yte.sum())
    conds = []
    for f in FEATS:
        v = D[f].to_numpy(float)
        for op, qq in ((">=", 0.8), (">=", 0.95), ("<=", 0.2), ("<=", 0.05)):
            cutoff = np.quantile(v[tr], qq)
            a = (v >= cutoff) if op == ">=" else (v <= cutoff)
            conds.append((f, op, cutoff, a[tr], a[te]))
    b_tr = ytr.mean() if len(ytr) else 0; b_te = yte.mean() if len(yte) else 0
    cand = []
    def consider(label, atr, ate):
        sig = int(atr.sum()); ev = int((atr & ytr).sum())
        if sig >= 50 and ev >= 8 and b_tr:
            cand.append((lift_row(ev, sig, b_tr), label, atr, ate))
    for c1 in conds: consider([c1[:3]], c1[3], c1[4])
    for c1, c2 in itertools.combinations(conds, 2):
        if c1[0] != c2[0]: consider([c1[:3], c2[:3]], c1[3] & c2[3], c1[4] & c2[4])
    out = []
    for ltr, label, atr, ate in sorted(cand, key=lambda t: -t[0])[:5]:
        sig, ev = int(ate.sum()), int((ate & yte).sum())
        out.append(dict(rule=label, train_lift=ltr, test_sig=sig, test_ev=ev, test_lift=lift_row(ev, sig, b_te), test_prec=ev / sig if sig else 0))
    res["rules"] = out; res["tested_rules"] = len(cand)
    # 3) radarul actual, exact cum e setat
    r = (D.roll24_growth_2h >= cfg["rvol"]) & (D.ret_2h.abs() <= cfg["rprice"]) & (D.ret_24h.between(-5, 15))
    r = r.to_numpy(bool)
    res["radar"] = dict(sig=int(r.sum()), ev=int((r & y).sum()), lift=lift_row(int((r & y).sum()), int(r.sum()), base),
                        lift_te=lift_row(int((r & y & te).sum()), int((r & te).sum()), b_te), sig_te=int((r & te).sum()), ev_te=int((r & y & te).sum()))
    return res


def fmt_rule(label):
    sym = {">=": "peste", "<=": "sub"}
    return " ȘI ".join(f"{NAMES[f]} {sym[op]} {cut:.3g}" for f, op, cut in label)


def report(results, n_coins, days):
    md = [f"# Studiu istoric ({n_coins} monede, ultimele {days} zile, lumânări de 1 oră)\n",
          "Cum se citește: *lift* = de câte ori mai des apare o creștere mare după acel semn, față de o oră obișnuită. "
          "Lift 1 = nimic special. Lift peste 2 și cel puțin 15 evenimente în perioada de verificare = merită urmărit.\n",
          "Limite: sunt incluse doar monedele care există azi pe Binance (cele retrase lipsesc, deci rezultatele pot fi mai optimiste), "
          "iar evenimentele sunt rare.\n"]
    short = [f"📚 Studiu istoric: {n_coins} monede, {days} zile."]
    for r in results:
        H, X = r["H"], r["X"]
        md.append(f"\n## Creștere de cel puțin {X:g}% în următoarele {H} ore (moneta nu urcase deja mult)\n")
        md.append(f"Ore analizate: {r['hours']:,} | evenimente distincte: {r['events']} | șansa de bază: {100*r['base']:.3f}% pe oră\n")
        short.append(f"\n• +{X:g}% în {H}h: {r['events']} evenimente")
        if "note" in r:
            md.append(f"{r['note']}\n"); short.append("  prea puține evenimente pentru concluzii"); continue
        md.append("\n### Indicatori separați (grupa cu cel mai mare lift)\n\n| Indicator | Interval | Ore | Evenimente | Lift |\n|---|---|---|---|---|")
        seen = set(); top = []
        for f, lo, hi, n, ev, lf, z in r["buckets"]:
            if f in seen: continue
            seen.add(f); top.append((f, lo, hi, n, ev, lf))
            md.append(f"| {NAMES[f]} | {lo:.3g} → {hi:.3g} | {n:,} | {ev} | {lf:.2f} |")
        short.append("  cele mai puternice semne luate separat: " + "; ".join(f"{NAMES[f].split(' (')[0]} (×{lf:.1f})" for f, lo, hi, n, ev, lf in top[:3]))
        md.append(f"\n### Reguli căutate pe primele 70% din timp, verificate pe ultimele 30% ({r['tested_rules']} reguli încercate)\n")
        good = 0
        for x in r["rules"]:
            ok = x["test_ev"] >= 15 and x["test_lift"] >= 2
            good += ok
            md.append(f"- {fmt_rule(x['rule'])}\n  - alegere: lift {x['train_lift']:.1f} | verificare: {x['test_sig']} semnale, {x['test_ev']} reușite, lift **{x['test_lift']:.1f}**, precizie {100*x['test_prec']:.1f}% {'✔' if ok else '✘'}")
        rd = r["radar"]
        md.append(f"\n### Radarul actual (volum +15% în 2h, preț sub ±3%)\n\nSemnale: {rd['sig']} | reușite: {rd['ev']} | lift **{rd['lift']:.2f}**; în perioada de verificare: {rd['sig_te']} semnale, lift {rd['lift_te']:.2f}\n")
        best = max(r["rules"], key=lambda x: x["test_lift"]) if r["rules"] else None
        if good:
            short.append(f"  ✔ {good} reguli s-au menținut și pe datele nevăzute (lift ≥2, ≥15 reușite)")
        else:
            short.append("  ✘ nicio regulă nu s-a menținut pe datele nevăzute" + (f" (cel mai bun lift la verificare: {best['test_lift']:.1f})" if best else ""))
        short.append(f"  radar actual: lift {rd['lift']:.2f} ({rd['sig']} semnale)")
    short.append("\nRaportul complet este atașat. Un semn util trebuie să aibă lift mare și pe datele de verificare.")
    return "\n".join(md), "\n".join(short)


def notify(text, path=None):
    t, c = os.environ.get("TELEGRAM_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    print(text)
    if not (t and c): return
    requests.post(f"https://api.telegram.org/bot{t}/sendMessage", data={"chat_id": c, "text": text[:4000]}, timeout=30)
    if path:
        with open(path, "rb") as fh:
            requests.post(f"https://api.telegram.org/bot{t}/sendDocument", data={"chat_id": c}, files={"document": fh}, timeout=60)


def main():
    syms = list_symbols(); hours = CFG["days"] * 24 + 24 * 8
    print(f"{len(syms)} monede, {hours} ore fiecare", flush=True)
    frames = {}
    for i, s in enumerate(syms):
        try:
            df = fetch_klines(s, hours)
            if df is not None and len(df) >= 24 * 14: frames[s] = df
        except Exception as e:
            print("sar peste", s, e)
        if i % 50 == 0: print(f"  {i}/{len(syms)}", flush=True)
    P = pool_of(frames, CFG)
    results = [analyze(P, H, X, CFG) for H, X in CFG["events"]]
    md, short = report(results, len(frames), CFG["days"])
    open("studiu_raport.md", "w").write(md)
    ev = P[[f"start{H}" for H, _ in CFG["events"]] + ["sym", "ts"] + [f"fwd{H}" for H, _ in CFG["events"]]]
    ev[ev[[f"start{H}" for H, _ in CFG["events"]]].any(axis=1)].to_csv("evenimente.csv", index=False)
    notify(short, "studiu_raport.md")


if __name__ == "__main__":
    main()

