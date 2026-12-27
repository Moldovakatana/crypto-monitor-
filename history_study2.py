#!/usr/bin/env python3
"""Studiul 2 (necesită history_study.py în același folder).
B) STRATEGIA TA: ce se întâmplă cu monedele după un pump mare? Plan A (sell + adăugări la +95%) și Plan B (sell după confirmare, cu stop).
A) SEMNALUL CU RICOȘEU din primul studiu (monedă căzută mult care începe să se miște), testat ca tranzacție reală, cu taxe,
   țintă, stop, comparat cu intrări la întâmplare, pe o perioadă veche (nevăzută la alegerea regulilor) și pe una recentă.
Ordinea în interiorul unei lumânări de 1h nu se știe: presupunem mereu cazul mai rău pentru tine (stopul se atinge primul).
"""
import os, itertools
import numpy as np, pandas as pd
from history_study import list_symbols, fetch_klines, build, FEATS, notify

DAYS = int(os.environ.get("STUDY_DAYS") or 365)
COST = float(os.environ.get("TRADE_COST") or 0.005)     # 0,5% dus-întors: taxe + alunecare de preț
ACCT, SIZE, STEP, TP_A = 100.0, 5.0, 0.95, 0.25
RECENT_DAYS = 120


# ---------- simulări pentru strategia ta (short după pump) ----------
def sim_A(h, l, c, i0, horizon=168, acct=ACCT, size=SIZE, step=STEP, tp=TP_A, cost=COST):
    e, last, mx = [c[i0]], min(len(c) - 1, i0 + horizon), 0.0
    for j in range(i0 + 1, last + 1):
        added = False
        while h[j] >= e[-1] * (1 + step):
            e.append(e[-1] * (1 + step)); added = True
        mx = max(mx, h[j] / e[0] - 1)
        if acct + sum(size * (1 - h[j] / x) for x in e) <= 0:
            return "liq", -acct, mx
        tot = size * len(e); avg = tot / sum(size / x for x in e)
        if not added and l[j] <= avg * (1 - tp):
            return "tp", tot * tp - tot * cost, mx
    tot = size * len(e)
    return "timeout", sum(size * (1 - c[last] / x) for x in e) - tot * cost, mx


def sim_B(o, h, l, c, i0, conf=0.10, sl=0.30, tp=0.25, risk=0.02, wait=48, horizon=168, acct=ACCT, cost=COST):
    last, peak, entry = min(len(c) - 1, i0 + horizon), c[i0], None
    for j in range(i0 + 1, min(last, i0 + wait) + 1):
        lvl = peak * (1 - conf)
        if l[j] <= lvl:
            entry, k0 = min(lvl, o[j]), j; break
        peak = max(peak, h[j])
    if entry is None: return "none", 0.0
    n = min(acct, risk * acct / sl)
    if h[k0] >= entry * (1 + sl): return "sl", -n * sl - n * cost
    for k in range(k0 + 1, last + 1):
        if h[k] >= entry * (1 + sl): return "sl", -n * sl - n * cost
        if l[k] <= entry * (1 - tp): return "tp", n * tp - n * cost
    return "timeout", n * (1 - c[last] / entry) - n * cost


def correction_first(h, l, c, i0, horizon=168, down=0.25, up=0.30):
    for j in range(i0 + 1, min(len(c) - 1, i0 + horizon) + 1):
        if h[j] >= c[i0] * (1 + up): return "sus"
        if l[j] <= c[i0] * (1 - down): return "jos"
    return "nimic"


def find_events(df, thr, min_q24=300_000, cool=72):
    c = df.c; r24 = (c / c.shift(24) - 1) * 100
    q24 = df.q.rolling(24).sum()
    cross = ((r24 >= thr) & (r24.shift(1) < thr) & (q24 >= min_q24)).to_numpy()
    out, last = [], -10**9
    for i in np.flatnonzero(cross):
        if i - last >= cool: out.append(int(i)); last = i
    return out


def study_B(frames, thresholds=(50, 80, 100)):
    res = {}
    for thr in thresholds:
        ev = []
        for sym, df in frames.items():
            df = df.reindex(pd.date_range(df.index[0], df.index[-1], freq="h"))
            for col in ("o", "h", "l", "c"): df[col] = df[col].ffill()
            df["q"] = df["q"].fillna(0)
            o, h, l, c = (df[x].to_numpy(float) for x in ("o", "h", "l", "c"))
            for i in find_events(df, thr):
                if i + 168 >= len(c): continue            # fără viitor complet
                a = sim_A(h, l, c, i); b = sim_B(o, h, l, c, i)
                ev.append(dict(sym=sym, ts=df.index[i], A=a[0], A_pnl=a[1], mx=a[2], B=b[0], B_pnl=b[1],
                               cf=correction_first(h, l, c, i),
                               grid={(cf, sl, tp): sim_B(o, h, l, c, i, cf, sl, tp)[1] for cf in (0.05, 0.10, 0.15, 0.20)
                                     for sl in (0.20, 0.30, 0.50) for tp in (0.15, 0.25, 0.40)}))
        ev.sort(key=lambda x: x["ts"]); res[thr] = ev
    return res


# ---------- test realist al semnalului cu ricoșeu (long) ----------
RULES = {"R1: preț 6h sub -3,96% și sub maximul de 7 zile cu -32,2%": lambda f: (f.ret_6h < -3.96) & (f.dist_high_7d < -32.2),
         "R2: preț 24h peste +6,34% și sub maximul de 7 zile cu -32,2%": lambda f: (f.ret_24h > 6.34) & (f.dist_high_7d < -32.2),
         "R3: preț 2h sub -2,3% și sub maximul de 7 zile cu -32,2%": lambda f: (f.ret_2h < -2.3) & (f.dist_high_7d < -32.2)}
GRID = [(tp, sl, H) for tp in (0.05, 0.10, 0.15, 0.25) for sl in (0.05, 0.08, 0.12, 0.20) for H in (6, 12, 24)]


def collect_signals(frames, seed=1):
    rng = np.random.default_rng(seed); start = min(df.index[0] for df in frames.values())
    S = {k: [] for k in list(RULES) + ["control"]}
    for sym, df in frames.items():
        if len(df) < 24 * 14: continue
        df = df.reindex(pd.date_range(df.index[0], df.index[-1], freq="h"))
        for col in ("o", "h", "l", "c"): df[col] = df[col].ffill()
        df["q"], df["n"] = df["q"].fillna(0), df["n"].fillna(0)
        f = build(df, {"events": []}, start)
        elig = (f[FEATS].notna().all(axis=1) & (f.liq_usdt >= 500_000) & (f.ret_24h.abs() <= 10)).to_numpy()
        h, l, c = (df[x].to_numpy(float) for x in ("h", "l", "c")); N = len(c)
        ts = df.index.to_numpy()
        ok = elig & (np.arange(N) + 24 < N)
        def pack(idx):
            if len(idx) == 0: return None
            w = idx[:, None] + np.arange(1, 25)[None, :]
            return dict(entry=c[idx], H=h[w], L=l[w], C=c[w], ts=ts[idx])
        for name, rule in RULES.items():
            idx, lastk = [], -10**9
            for i in np.flatnonzero(rule(f).to_numpy(bool) & ok):
                if i - lastk >= 24: idx.append(i); lastk = i
            p = pack(np.array(idx, int))
            if p: S[name].append(p)
        cand = np.flatnonzero(ok)
        if len(cand):
            p = pack(np.sort(rng.choice(cand, size=min(60, len(cand)), replace=False)))
            if p: S["control"].append(p)
    return {k: {x: np.concatenate([p[x] for p in v]) for x in v[0]} for k, v in S.items() if v}


def eval_long(P, mask, tp, sl, H, cost=COST):
    E = P["entry"][mask][:, None]
    if len(E) == 0: return np.array([])
    Hm, Lm, Cm = P["H"][mask][:, :H], P["L"][mask][:, :H], P["C"][mask][:, :H]
    big = 10**6
    hs, ht = Lm <= E * (1 - sl), Hm >= E * (1 + tp)
    iS = np.where(hs.any(1), hs.argmax(1), big); iT = np.where(ht.any(1), ht.argmax(1), big)
    ret = np.where((iS <= iT) & (iS < big), -sl, np.where(iT < big, tp, Cm[:, -1] / E[:, 0] - 1))
    return ret - cost


def study_A(S, recent_cut):
    out = {}
    ctrl = S.get("control")
    for name in RULES:
        P = S.get(name)
        if P is None: continue
        new, old = P["ts"] >= recent_cut, P["ts"] < recent_cut
        rows = []
        for tp, sl, H in GRID:
            rn = eval_long(P, new, tp, sl, H)
            if len(rn) >= 50: rows.append((rn.mean(), tp, sl, H, len(rn)))
        rows.sort(reverse=True); picks = []
        for mean_new, tp, sl, H, n_new in rows[:3]:
            ro = eval_long(P, old, tp, sl, H)
            cn = eval_long(ctrl, ctrl["ts"] >= recent_cut, tp, sl, H); co = eval_long(ctrl, ctrl["ts"] < recent_cut, tp, sl, H)
            picks.append(dict(tp=tp, sl=sl, H=H, n_new=n_new, mean_new=mean_new, win_new=(eval_long(P, new, tp, sl, H) > 0).mean(),
                              n_old=len(ro), mean_old=ro.mean() if len(ro) else float("nan"), win_old=(ro > 0).mean() if len(ro) else float("nan"),
                              ctrl_new=cn.mean() if len(cn) else float("nan"), ctrl_old=co.mean() if len(co) else float("nan")))
        out[name] = dict(n_new=int(new.sum()), n_old=int(old.sum()), picks=picks)
    return out


# ---------- raport ----------
def pct(x): return f"{100*x:+.2f}%"


def report(B, A, n_coins, days):
    md = [f"# Studiul 2 ({n_coins} monede, {days} zile, lumânări de 1 oră, cost {100*COST:.1f}% dus-întors)\n",
          "Presupunere prudentă: când într-o oră se pot atinge și țelul, și stopul, se consideră că stopul a venit primul.\n"
          "Nu e verificat dacă fiecare monedă poate fi vândută „în gol” (short) pe Binance Futures și nu includ costul de finanțare (funding).\n"]
    short = [f"📚 Studiul 2: {n_coins} monede, {days} zile."]
    md.append("\n## Partea 1: strategia ta, după pump (short)\n")
    short.append("\n▶ După pump (strategia ta, cont 100$):")
    for thr, ev in B.items():
        n = len(ev)
        md.append(f"\n### Pump de cel puțin +{thr}% în 24h: {n} cazuri\n")
        if n < 8:
            md.append("prea puține cazuri\n"); short.append(f"  +{thr}%: doar {n} cazuri"); continue
        mx = np.array([e["mx"] for e in ev]) * 100
        up95 = np.mean(mx >= 95) * 100; up200 = np.mean(mx >= 200) * 100
        cfc = {k: np.mean([e["cf"] == k for e in ev]) * 100 for k in ("jos", "sus", "nimic")}
        A_p = np.array([e["A_pnl"] for e in ev]); liq = sum(e["A"] == "liq" for e in ev); tpA = sum(e["A"] == "tp" for e in ev)
        Bn = [e for e in ev if e["B"] != "none"]; B_p = np.array([e["B_pnl"] for e in Bn]) if Bn else np.array([0.0])
        md.append(f"- După alertă, prețul a mai urcat în 7 zile cu cel puțin +95%: **{up95:.0f}%** din cazuri, cu cel puțin +200%: **{up200:.0f}%**\n"
                  f"- Mai întâi a scăzut 25% (fără să urce întâi +30%): **{cfc['jos']:.0f}%**, mai întâi a urcat +30%: {cfc['sus']:.0f}%, niciuna: {cfc['nimic']:.0f}%\n"
                  f"- **Plan A** (sell 5$, adăugări la +95%, țintă 25%): câștig {tpA}, lichidat **{liq}**, restul închis la 7 zile; total **{A_p.sum():+.1f}$**, "
                  f"mediu {A_p.mean():+.2f}$/caz, cel mai rău {A_p.min():+.1f}$\n"
                  f"- **Plan B** (intrare după -10% de la vârf, stop +30%, țintă 25%, risc 2%): {len(Bn)} intrări din {n}, "
                  f"stopuri {sum(e['B']=='sl' for e in Bn)}, ținte {sum(e['B']=='tp' for e in Bn)}; total **{B_p.sum():+.1f}$**, cel mai rău {B_p.min():+.1f}$\n")
        # alegere parametri B pe primele 60%, verificare pe ultimele 40%
        cut = int(n * 0.6); tr, te = ev[:cut], ev[cut:]
        best = None
        for k in ev[0]["grid"]:
            vals = [e["grid"][k] for e in tr]; ent = sum(1 for e in tr if e["B"] != "none")
            if len(tr) >= 10 and ent >= 8 and (best is None or sum(vals) > best[0]): best = (sum(vals), k)
        if best:
            k = best[1]; tv = sum(e["grid"][k] for e in te)
            md.append(f"- Parametri B aleși pe primele 60% din timp (confirmare -{100*k[0]:.0f}%, stop +{100*k[1]:.0f}%, țintă {100*k[2]:.0f}%): "
                      f"{best[0]:+.1f}$ pe alegere → **{tv:+.1f}$ pe ultimele 40%** ({len(te)} cazuri)\n")
        short.append(f"  +{thr}% ({n} cazuri): a mai urcat ≥+95% în {up95:.0f}% din ele, ≥+200% în {up200:.0f}%. "
                     f"Plan A: {A_p.sum():+.0f}$ ({liq} lichidări). Plan B: {B_p.sum():+.0f}$ ({len(Bn)} intrări)")
    md.append("\n## Partea 2: semnalul cu ricoșeu, ca tranzacție long\n")
    short.append("\n▶ Semnalul cu ricoșeu (long, taxe incluse):")
    if not A: short.append("  prea puține semnale pentru concluzii")
    for name, r in A.items():
        md.append(f"\n### {name}\nSemnale: {r['n_new']} în ultimele {RECENT_DAYS} zile (de unde a fost aleasă regula), {r['n_old']} mai vechi (nevăzute la alegere)\n")
        if not r["picks"]:
            md.append("prea puține semnale\n"); short.append(f"  {name.split(':')[0]}: prea puține semnale pentru concluzii"); continue
        md.append("| țintă | stop | ore | recent: n / câștig / medie | vechi: n / câștig / medie | întâmplător recent / vechi |\n|---|---|---|---|---|---|")
        for p in r["picks"]:
            md.append(f"| +{100*p['tp']:.0f}% | -{100*p['sl']:.0f}% | {p['H']} | {p['n_new']} / {100*p['win_new']:.0f}% / {pct(p['mean_new'])} | "
                      f"{p['n_old']} / {100*p['win_old']:.0f}% / **{pct(p['mean_old'])}** | {pct(p['ctrl_new'])} / {pct(p['ctrl_old'])} |")
        b = r["picks"][0]
        good = b["n_old"] >= 100 and b["mean_old"] > 0 and b["mean_old"] > b["ctrl_old"] + 0.005
        short.append(f"  {name.split(':')[0]}: cea mai bună variantă (+{100*b['tp']:.0f}%/-{100*b['sl']:.0f}%, {b['H']}h): recent {pct(b['mean_new'])}/tranzacție, "
                     f"pe perioada veche {pct(b['mean_old'])} ({b['n_old']} tranzacții) vs întâmplător {pct(b['ctrl_old'])} {'✔' if good else '✘'}")
    short.append("\n✔ = a rămas pozitivă și mai bună decât intrările la întâmplare pe perioada veche. Raportul complet este atașat.")
    return "\n".join(md), "\n".join(short)


def main():
    syms = list_symbols(); hours = DAYS * 24 + 24 * 8
    print(f"{len(syms)} monede, {hours} ore fiecare", flush=True)
    frames = {}
    for i, s in enumerate(syms):
        try:
            df = fetch_klines(s, hours)
            if df is not None and len(df) >= 24 * 14: frames[s] = df
        except Exception as e:
            print("sar peste", s, e)
        if i % 50 == 0: print(f"  {i}/{len(syms)}", flush=True)
    end = max(df.index[-1] for df in frames.values())
    B = study_B(frames)
    S = collect_signals(frames)
    A = study_A(S, np.datetime64(end - pd.Timedelta(days=RECENT_DAYS)))
    md, short = report(B, A, len(frames), DAYS)
    open("studiu2_raport.md", "w").write(md)
    notify(short, "studiu2_raport.md")


if __name__ == "__main__":
    main()
