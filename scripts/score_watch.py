"""Score resolved watch items in data/events.json and write data/watch_scores.json.

An item is resolved when it carries `outcome` (true or false) and `resolved_on`.
Scores: Brier = (prob - outcome)^2; a coin flip scores 0.25 (lower is better).
Items whose `by` date passed with no outcome are listed as overdue, so nothing
silently drops out of the scorecard. Standard library only.
"""
from datetime import date

from common import load, save


def brier(prob, outcome):
    return (prob - (1.0 if outcome else 0.0)) ** 2


def run(events, today=None):
    today = today or date.today().isoformat()
    watch = [e for e in events if e.get("type") == "watch"]
    rows, open_, overdue = [], [], []
    for e in watch:
        if isinstance(e.get("outcome"), bool):
            row = {"title": e["title"], "by": e["by"], "resolved_on": e.get("resolved_on"),
                   "prob": e["prob"], "outcome": e["outcome"], "brier": round(brier(e["prob"], e["outcome"]), 4)}
            mp = e.get("market_prob")
            if isinstance(mp, (int, float)) and e.get("market_prob_bound") is None:
                row["market_prob"] = mp
                row["market_brier"] = round(brier(mp, e["outcome"]), 4)
            rows.append(row)
        elif e["by"] < today:
            overdue.append({"title": e["title"], "by": e["by"], "prob": e["prob"]})
        else:
            open_.append({"title": e["title"], "by": e["by"], "prob": e["prob"]})
    n = len(rows)
    mean = round(sum(r["brier"] for r in rows) / n, 4) if n else None
    with_mkt = [r for r in rows if "market_brier" in r]
    return {
        "generated_at": today,
        "n_watch": len(watch), "n_resolved": n, "n_open": len(open_), "n_overdue": len(overdue),
        "mean_brier": mean,
        "coin_flip_brier": 0.25,
        "beats_coin_flip": (mean < 0.25) if n else None,
        "n_with_market_price": len(with_mkt),
        "mean_brier_model_on_those": round(sum(r["brier"] for r in with_mkt) / len(with_mkt), 4) if with_mkt else None,
        "mean_brier_market_on_those": round(sum(r["market_brier"] for r in with_mkt) / len(with_mkt), 4) if with_mkt else None,
        "note": "Too few items to say anything about calibration." if n < 10 else "Enough items to bin by probability.",
        "resolved": rows, "overdue": overdue, "open": open_,
    }


def main():
    out = run(load("events.json", {"events": []}).get("events", []))
    save("watch_scores.json", out)
    print(f"{out['n_resolved']} watch items resolved, {out['n_open']} open, {out['n_overdue']} overdue")


if __name__ == "__main__":
    main()
