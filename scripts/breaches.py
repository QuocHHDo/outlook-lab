"""Breach log: when did a close fall below the AI's low, and what happened next?

A breach is the first daily close, after a forecast was made and on or before its
resolves_on date, that lands below the AI range's low. For each breach we record the
return over the next 5, 10 and 20 trading days (where those days exist yet), and SPY's
return over the same days. A summary compares breaches with every other symbol-day, so
a reader can see whether breaches differ from an ordinary day at all.

The file is rebuilt from data/predictions.json and data/prices.json on every run, so it
holds no state of its own. It is display and research context only, not a trading signal:
the AI ranges are not yet shown to have skill (see the Scorecard).

Usage: python scripts/breaches.py
"""
from statistics import mean, median

from common import load, save

WINDOWS = (5, 10, 20)
MIN_N = 30  # fewer breaches than this with a forward return: the site shows the numbers but says it is too early
BENCH = "SPY"


def forward_return(dates, closes, i, n):
    """Return over the n trading days after index i, or None if those days are not in the data yet."""
    if i + n >= len(dates):
        return None
    return closes[i + n] / closes[i] - 1


def find_breaches(predictions, prices):
    events = []
    for p in predictions:
        sym = p.get("symbol")
        series = prices.get(sym)
        low = (p.get("ai") or {}).get("low")
        if not series or low is None:
            continue
        dates = sorted(series)
        closes = [series[d] for d in dates]
        for i, d in enumerate(dates):
            if d <= p["made_at"]:
                continue
            if d > p["resolves_on"]:
                break
            if closes[i] < low:
                spy = prices.get(BENCH) or {}
                spy_dates = sorted(spy)
                spy_closes = [spy[x] for x in spy_dates]
                j = spy_dates.index(d) if d in spy else None
                ev = {
                    "id": p["id"], "symbol": sym, "horizon": p["horizon"], "made_at": p["made_at"],
                    "resolves_on": p["resolves_on"], "date": d, "close": round(closes[i], 2),
                    "low": low, "pct_below_low": round((closes[i] / low - 1) * 100, 2),
                    "pct_vs_start": round((closes[i] / p["price_at_prediction"] - 1) * 100, 2),
                    "forward": {}, "forward_spy": {},
                }
                for n in WINDOWS:
                    r = forward_return(dates, closes, i, n)
                    s = forward_return(spy_dates, spy_closes, j, n) if j is not None else None
                    ev["forward"][str(n)] = None if r is None else round(r * 100, 2)
                    ev["forward_spy"][str(n)] = None if s is None else round(s * 100, 2)
                events.append(ev)
                break  # first breach per forecast only
    events.sort(key=lambda e: (e["date"], e["symbol"], e["horizon"]), reverse=True)
    return events


def _stats(vals, spy_vals=None):
    vals = [v for v in vals if v is not None]
    if not vals:
        return {"n": 0}
    out = {"n": len(vals), "mean": round(mean(vals), 2), "median": round(median(vals), 2),
           "share_up": round(sum(1 for v in vals if v > 0) / len(vals), 3)}
    if spy_vals is not None:
        ex = [a - b for a, b in spy_vals if a is not None and b is not None]
        if ex:
            out["mean_excess_spy"] = round(mean(ex), 2)
            out["n_excess"] = len(ex)
    return out


def unconditional(prices, symbols):
    """Forward returns for every symbol-day, the yardstick for 'is a breach any different from an ordinary day'."""
    res = {}
    for n in WINDOWS:
        vals = []
        for sym in symbols:
            series = prices.get(sym) or {}
            dates = sorted(series)
            closes = [series[d] for d in dates]
            for i in range(len(dates) - n):
                vals.append((closes[i + n] / closes[i] - 1) * 100)
        res[str(n)] = _stats(vals)
    return res


def summarize(events, prices):
    summary = {"all": {}, "by_horizon": {}}
    for n in WINDOWS:
        k = str(n)
        summary["all"][k] = _stats([e["forward"][k] for e in events],
                                   [(e["forward"][k], e["forward_spy"][k]) for e in events])
    for h in sorted({e["horizon"] for e in events}):
        sub = [e for e in events if e["horizon"] == h]
        summary["by_horizon"][h] = {str(n): _stats([e["forward"][str(n)] for e in sub]) for n in WINDOWS}
    summary["ordinary_days"] = unconditional(prices, sorted(prices))
    return summary


def run(predictions, prices):
    events = find_breaches(predictions, prices)
    last = max((max(s) for s in prices.values() if s), default=None)
    return {
        "as_of": last,
        "definition": "First close after a forecast was made, and on or before its resolve date, below the AI range low. One breach per forecast.",
        "windows": list(WINDOWS),
        "min_n": MIN_N,
        "n_breaches": len(events),
        "summary": summarize(events, prices),
        "events": events,
    }


def main():
    out = run(load("predictions.json", []), load("prices.json", {}))
    save("breach_log.json", out)
    print(f"{out['n_breaches']} breaches logged (as of {out['as_of']})")


if __name__ == "__main__":
    main()
