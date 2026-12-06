"""Score predictions that have come due and write data/summary.json.

For each open prediction whose resolves_on date has passed and whose close is
available, record whether the AI range and the baseline range held, plus:

  interval score  Winkler score for a central interval (lower is better): the
                  range width plus a penalty, scaled by 2/alpha, for every dollar
                  the outcome landed outside it. Divided by the starting price so
                  different symbols are comparable.
  brier (up)      squared error of ai.prob_up vs whether the close beat the
                  starting price. The zero-drift and realized-vol baselines have
                  no view, so they use 0.5. The drift baseline uses the chance of
                  finishing up implied by its own range (above 0.5), so it is a
                  directional yardstick for the AI's chance-up number. So does the
                  analyst baseline (Street mean target; see add_analyst_baseline).

Coverage of an 80% range should be near 80% over many predictions. Far above means
the ranges are too wide to be useful; far below means overconfident.

Headline numbers (overall, verdict, calibration, by_blind) cover the short horizons only.
1-year and 5-year predictions are reported separately under long_horizon, and the 5-year
baseline comparison is flagged as not meaningful. Sample size is reported as independent
weeks (distinct ISO weeks of made_at among resolved rows), because forecasts made in the
same week for different symbols move together and are not independent tests.
"""
import math
from datetime import datetime, timezone
from statistics import NormalDist

from baseline import baseline_range, drift_range, hist_vol
from collections import Counter

from common import HORIZONS, RETIRED, load, parse_date, save

MIN_RESOLVED_FOR_COMPARISON = 10
MIN_WEEKS_FOR_FIRST_COMPARISON = 8
MAX_GAP_DAYS = 4  # allow weekends/holidays between resolves_on and the last close
LONG_HORIZONS = ("1y", "5y")          # reported apart from the headline numbers
NOT_MEANINGFUL_HORIZONS = ("5y",)     # baseline comparison not meaningful (no options that far out)
BASELINES = ("baseline", "baseline_drift", "baseline_realized", "baseline_analyst")
VERDICT_METRICS = ("interval_score", "brier_up")


def resolve_close(symbol_prices, resolves_on):
    """Close on resolves_on, or the last trading day before it (weekend/holiday).

    Returns (date_str, close), or None if prices don't yet reach resolves_on or the
    nearest earlier close is more than MAX_GAP_DAYS away (treated as missing data).
    """
    symbol_prices = {d: v for d, v in (symbol_prices or {}).items()
                     if isinstance(v, (int, float)) and math.isfinite(v)}
    if not symbol_prices:
        return None
    dates = sorted(symbol_prices)
    if dates[-1] < resolves_on:
        return None  # the horizon date hasn't been reached in our data yet
    on_or_before = [d for d in dates if d <= resolves_on]
    if not on_or_before:
        return None
    chosen = on_or_before[-1]
    if (parse_date(resolves_on) - parse_date(chosen)).days > MAX_GAP_DAYS:
        return None
    return chosen, symbol_prices[chosen]


def classify(low, high, outcome):
    if outcome < low:
        return "missed_below"
    if outcome > high:
        return "missed_above"
    return "held"


def interval_score(low, high, outcome, level):
    alpha = 1.0 - level
    score = high - low
    if outcome < low:
        score += (2.0 / alpha) * (low - outcome)
    elif outcome > high:
        score += (2.0 / alpha) * (outcome - high)
    return score


def add_drift_baseline(pred):
    """Attach baseline_drift (zero view, assumed drift) to a prediction that has an IV."""
    base = pred.get("baseline") or {}
    iv = base.get("iv")
    if not iv or "baseline_drift" in pred:
        return
    try:
        days = (parse_date(pred["resolves_on"]) - parse_date(pred["made_at"])).days
        low, high = drift_range(pred["price_at_prediction"], iv, days, base.get("level", 0.8))
    except (KeyError, ValueError):
        return
    pred["baseline_drift"] = {"method": "implied_vol_drift", "iv": iv, "low": round(low, 2),
                              "high": round(high, 2), "level": base.get("level", 0.8)}


def add_realized_baseline(pred, symbol_prices):
    """Attach baseline_realized: zero drift, vol from the 60 closes up to made_at.

    A third yardstick that needs no options data. Skipped if history is too short
    or doesn't cover made_at. Uses only closes dated on or before made_at.
    """
    if "baseline_realized" in pred or not symbol_prices:
        return
    base = pred.get("baseline") or {}
    try:
        dates = [d for d in sorted(symbol_prices) if d <= pred["made_at"]]
        closes = [symbol_prices[d] for d in dates][-61:]
        if len(closes) < 21 or (parse_date(pred["made_at"]) - parse_date(dates[-1])).days > MAX_GAP_DAYS:
            return
        vol = hist_vol(closes)
        days = (parse_date(pred["resolves_on"]) - parse_date(pred["made_at"])).days
        low, high = baseline_range(pred["price_at_prediction"], vol, days, base.get("level", 0.8))
    except (KeyError, ValueError, IndexError):
        return
    pred["baseline_realized"] = {"method": "hist_vol_60d", "vol": round(vol, 4), "low": round(low, 2),
                                 "high": round(high, 2), "level": base.get("level", 0.8)}


ANALYST_MAX_STALE_DAYS = 7


def add_analyst_baseline(pred, history):
    """Attach baseline_analyst: the options-implied range re-centred on the Street's mean price target.

    The target is a 12-month view, so its implied log-return is scaled linearly to the
    prediction's horizon. Width is the implied-vol baseline's width. Only a target snapshot
    dated strictly before made_at (and at most ANALYST_MAX_STALE_DAYS older) is used, so
    nothing the prediction could not have known leaks in. Predictions with no such snapshot
    are skipped, not back-filled.
    """
    if "baseline_analyst" in pred or not history:
        return
    base = pred.get("baseline") or {}
    try:
        usable = [d for d in history if d < pred["made_at"]
                  and (parse_date(pred["made_at"]) - parse_date(d)).days <= ANALYST_MAX_STALE_DAYS]
        if not usable:
            return
        snap_date = max(usable)
        target = float(history[snap_date]["mean"])
        start = pred["price_at_prediction"]
        days = (parse_date(pred["resolves_on"]) - parse_date(pred["made_at"])).days
        if target <= 0 or start <= 0 or days <= 0:
            return
        shift = math.exp(math.log(target / start) * days / 365.0)
        low, high = base["low"] * shift, base["high"] * shift
    except (KeyError, ValueError, TypeError):
        return
    pred["baseline_analyst"] = {"method": "analyst_target", "target_mean": round(target, 2), "target_date": snap_date,
                                "low": round(low, 2), "high": round(high, 2), "level": base.get("level", 0.8)}


def implied_prob_up(rng, start):
    """Chance of closing above `start` implied by a log-normal range (median = sqrt(low*high))."""
    try:
        z = NormalDist().inv_cdf(0.5 + rng["level"] / 2)
        sigma = math.log(rng["high"] / rng["low"]) / (2 * z)
        if sigma <= 0:
            return None
        return NormalDist().cdf(math.log(math.sqrt(rng["low"] * rng["high"]) / start) / sigma)
    except (KeyError, ValueError, ZeroDivisionError):
        return None


def score_one(pred, close_date, close):
    start = pred["price_at_prediction"]
    out = {"close": close, "close_date": close_date}
    went_up = 1.0 if close > start else 0.0
    for name in ("ai", "baseline", "baseline_drift", "baseline_realized", "baseline_analyst"):
        rng = pred.get(name)
        if rng is None:
            continue
        entry = {
            "result": classify(rng["low"], rng["high"], close),
            "interval_score": round(interval_score(rng["low"], rng["high"], close, rng["level"]) / start, 6),
            "width_pct": round((rng["high"] - rng["low"]) / start * 100, 3),
        }
        if name == "ai":
            prob = rng.get("prob_up")
        elif name in ("baseline_drift", "baseline_analyst"):
            prob = implied_prob_up(rng, start)
            if prob is None:
                prob = 0.5
            entry["prob_up"] = round(prob, 4)
        else:
            prob = 0.5
        if prob is not None:
            entry["brier_up"] = round((prob - went_up) ** 2, 6)
        out[name] = entry
    return out


def _mean(values):
    return round(sum(values) / len(values), 6) if values else None


def summarize_group(resolved):
    summary = {"n": len(resolved)}
    if resolved:
        # the "baseline" slot is implied vol when options were pulled, else 60-day realized vol (hist_vol)
        summary["baseline_methods"] = dict(sorted(Counter((p.get("baseline") or {}).get("method") for p in resolved).items()))
    for name in ("ai", "baseline", "baseline_drift", "baseline_realized", "baseline_analyst"):
        rows = [p["result"][name] for p in resolved if name in p["result"]]
        if not rows:
            continue
        briers = [r["brier_up"] for r in rows if "brier_up" in r]
        summary[name] = {
            "coverage": _mean([1.0 if r["result"] == "held" else 0.0 for r in rows]),
            "mean_width_pct": _mean([r["width_pct"] for r in rows]),
            "mean_interval_score": _mean([r["interval_score"] for r in rows]),
            "mean_brier_up": _mean(briers),
            "n_brier": len(briers),
        }
    return summary


PROB_BINS = [(0.0, 0.4), (0.4, 0.5), (0.5, 0.6), (0.6, 0.7), (0.7, 1.0001)]


def calibration(resolved):
    """Reliability of ai.prob_up: in each probability bin, how often did the close beat the start?"""
    bins = []
    for lo, hi in PROB_BINS:
        rows = [p for p in resolved if p["ai"].get("prob_up") is not None and lo <= p["ai"]["prob_up"] < hi]
        ups = [1.0 if p["result"]["close"] > p["price_at_prediction"] else 0.0 for p in rows]
        bins.append({"lo": lo, "hi": min(hi, 1.0), "n": len(rows),
                     "mean_prob": _mean([p["ai"]["prob_up"] for p in rows]),
                     "freq_up": _mean(ups)})
    return bins


def batch_week(made_at):
    """ISO year-week of a batch date, e.g. '2026-W48'.

    Batches made in the same week share one market window (the Nov 25 and Nov 26, 2026
    batches both start from the Nov 25 close and end Dec 4), so they count once.
    """
    year, week, _ = parse_date(made_at).isocalendar()
    return f"{year}-W{week:02d}"


def independent_weeks(rows):
    return sorted({batch_week(p["made_at"]) for p in rows})


def compare_to_baselines(resolved):
    """AI vs each baseline per metric, paired on the rows where both have a score.

    The toughest baseline is the one the AI trails by most (or leads by least). A tie is
    not a win: ai_ahead is true only when the AI is strictly lower than every baseline.
    """
    out = {}
    for metric in VERDICT_METRICS:
        rows = {}
        for name in BASELINES:
            pairs = [(p["result"]["ai"][metric], p["result"][name][metric]) for p in resolved
                     if metric in p["result"].get("ai", {}) and metric in p["result"].get(name, {})]
            if pairs:
                rows[name] = {"n": len(pairs), "ai": _mean([a for a, _ in pairs]),
                              "baseline": _mean([b for _, b in pairs])}
        if not rows:
            continue
        gaps = {name: r["ai"] - r["baseline"] for name, r in rows.items()}
        worst = max(gaps.values())
        toughest = [name for name in BASELINES if name in gaps and abs(gaps[name] - worst) < 1e-9]
        out[metric] = {"toughest": toughest, "ai_ahead": worst < 0, "by_baseline": rows}
    return out


def long_horizon_summary(predictions):
    out = {}
    for horizon in LONG_HORIZONS:
        rows = [p for p in predictions if p["horizon"] == horizon]
        if not rows:
            continue
        pending = sorted(p["resolves_on"] for p in rows if p.get("status") != "resolved")
        # rows whose resolves_on falls well short of the nominal horizon (e.g. a "5y" set to the longest option expiry)
        short = [p for p in rows if (parse_date(p["resolves_on"]) - parse_date(p["made_at"])).days < 0.9 * HORIZONS[horizon]]
        out[horizon] = {
            "n_total": len(rows),
            "n_resolved": len(rows) - len(pending),
            "first_resolves_on": pending[0] if pending else None,
            "last_resolves_on": pending[-1] if pending else None,
            "n_short_of_horizon": len(short),
            "comparison_meaningful": horizon not in NOT_MEANINGFUL_HORIZONS,
        }
    return out


def symbol_counts(predictions):
    """How many symbols have forecasts, from the data rather than a hardcoded number."""
    syms = {p["symbol"] for p in predictions}
    retired = sorted(syms & RETIRED)
    return {"n": len(syms), "n_active": len(syms) - len(retired), "retired": retired}


def run(predictions, prices, now=None, ratings_history=None):
    needs_price = []
    for pred in predictions:
        add_drift_baseline(pred)
        add_analyst_baseline(pred, (ratings_history or {}).get(pred["symbol"]))
        add_realized_baseline(pred, prices.get(pred["symbol"]))
        if pred.get("status") == "resolved":
            continue
        found = resolve_close(prices.get(pred["symbol"]), pred["resolves_on"])
        if found is None:
            today = (now or datetime.now(timezone.utc)).date().isoformat()
            if pred["resolves_on"] < today:
                needs_price.append(pred["id"])
            continue
        pred["result"] = score_one(pred, *found)
        pred["status"] = "resolved"

    resolved = [p for p in predictions if p.get("status") == "resolved"]
    by_horizon = {}
    for horizon in sorted({p["horizon"] for p in resolved}):
        by_horizon[horizon] = summarize_group([p for p in resolved if p["horizon"] == horizon])

    # Headline numbers: short horizons only. Long horizons are counted apart (long_horizon).
    head = [p for p in predictions if p["horizon"] not in LONG_HORIZONS]
    head_resolved = [p for p in head if p.get("status") == "resolved"]
    weeks = independent_weeks(head_resolved)
    head_horizons = sorted({p["horizon"] for p in head}, key=lambda h: HORIZONS.get(h, 10 ** 6))

    latest = max((max(v) for v in prices.values() if v), default=None)
    summary = {
        "generated_at": (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "latest_price_date": latest,
        "n_total": len(predictions),
        "n_open": len(predictions) - len(resolved),
        "n_resolved": len(resolved),
        "headline": {
            "horizons": head_horizons,
            "n_total": len(head),
            "n_open": len(head) - len(head_resolved),
            "n_resolved": len(head_resolved),
            "n_weeks": len(weeks),
            "weeks": weeks,
        },
        "long_horizon": long_horizon_summary(predictions),
        "min_resolved_for_comparison": MIN_RESOLVED_FOR_COMPARISON,
        "comparison_ready": len(head_resolved) >= MIN_RESOLVED_FOR_COMPARISON,
        "min_weeks_for_first_comparison": MIN_WEEKS_FOR_FIRST_COMPARISON,
        "first_comparison_ready": len(weeks) >= MIN_WEEKS_FOR_FIRST_COMPARISON,
        "n_blind": sum(1 for p in predictions if p.get("blind")),
        "symbols": symbol_counts(predictions),
        "overall": summarize_group(head_resolved),
        "verdict": compare_to_baselines(head_resolved),
        "calibration": calibration(head_resolved),
        "by_horizon": by_horizon,
        "by_blind": {"blind": summarize_group([p for p in head_resolved if p.get("blind")]),
                     "not_blind": summarize_group([p for p in head_resolved if not p.get("blind")])},
        "needs_price": needs_price,
    }
    return predictions, summary


def main():
    predictions = load("predictions.json", [])
    prices = load("prices.json", {})
    predictions, summary = run(predictions, prices, ratings_history=load("ratings_history.json", {}))
    save("predictions.json", predictions)
    save("summary.json", summary)
    print(f"{summary['n_resolved']} resolved, {summary['n_open']} open, "
          f"{len(summary['needs_price'])} waiting on a price")


if __name__ == "__main__":
    main()
