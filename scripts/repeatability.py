"""Repeatability: how much do the AI's numbers move when the same prompt is run again?

A single forecast is one draw from the model. If re-asking the same question on the same
inputs moves the range by as much as the AI differs from a baseline, a "win" or "loss"
against that baseline can be noise. This harness measures that spread. It never calls a
model or an API: you run the prompt by hand N times (same prompt, same inputs, same start
prices, fresh chat each time), save each run's output, and point this script at the files.

Usage:
  python scripts/repeatability.py runs/run1.json runs/run2.json runs/run3.json
  python scripts/repeatability.py runs/                     # every *.json in the folder
  python scripts/repeatability.py runs/ --json report.json  # also write the numbers as JSON
  python scripts/repeatability.py --hash prompt.txt         # sha256 for provenance.prompt_hash

Each run file is either a list of predictions (the predictions.json shape) or
  {"run": "label", "provenance": {...}, "predictions": [...]}
Only symbol, horizon, price_at_prediction, ai.low, ai.high and ai.prob_up are needed;
baseline.low/high is used when present.

For every (symbol, horizon) found in at least two runs it reports, across runs:
  low, high    standard deviation and full range (max - min), as % of the start price
  width        mean and standard deviation of (high - low), as % of the start price
  chance up    mean, standard deviation and range, in percentage points
  vs baseline  when runs carry a baseline: the mean gap between the AI and the baseline
               (|AI low - base low| and |AI high - base high|, % of price) next to the
               rerun spread, so you can see whether the AI's departures from the baseline
               are bigger than its own noise
It warns when runs disagree on the start price or the prompt (provenance.prompt_hash or
prompt_version), because then the spread is not just model noise.
"""
import argparse
import hashlib
import json
import pathlib
import sys
from statistics import mean, median, stdev


def prompt_hash(path):
    """sha256 of a prompt file, line endings normalized so Windows and Unix copies match."""
    data = pathlib.Path(path).read_bytes().replace(b"\r\n", b"\n")
    return "sha256:" + hashlib.sha256(data).hexdigest()


def load_run(path):
    doc = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    if isinstance(doc, list):
        return {"run": pathlib.Path(path).stem, "provenance": {}, "predictions": doc}
    if isinstance(doc, dict) and isinstance(doc.get("predictions"), list):
        return {"run": doc.get("run") or pathlib.Path(path).stem, "provenance": doc.get("provenance") or {},
                "predictions": doc["predictions"]}
    raise ValueError(f"{path}: expected a list of predictions or an object with a predictions list")


def run_files(args):
    files = []
    for a in args:
        p = pathlib.Path(a)
        files += sorted(p.glob("*.json")) if p.is_dir() else [p]
    return files


def _sd(values):
    return stdev(values) if len(values) > 1 else 0.0


def _prompt_ids(run):
    """Prompt identity of a run: its own provenance, else the first prediction's."""
    prov = run.get("provenance") or {}
    if not (prov.get("prompt_hash") or prov.get("prompt_version")):
        firsts = [p.get("provenance") for p in run["predictions"] if isinstance(p.get("provenance"), dict)]
        prov = firsts[0] if firsts else {}
    return prov.get("prompt_hash") or prov.get("prompt_version")


def analyze(runs):
    """runs: list of {"run", "provenance", "predictions"}. Returns {"pairs": [...], "summary": {...}, "warnings": [...]}."""
    warnings = []
    prompts = {_prompt_ids(r) for r in runs}
    if len(prompts) > 1:
        warnings.append("runs used different prompts (" + ", ".join(sorted(str(p) for p in prompts)) + "): the spread mixes prompt changes with model noise")
    elif prompts == {None}:
        warnings.append("no prompt_hash or prompt_version recorded: cannot confirm every run used the same prompt")

    by_key = {}
    for r in runs:
        for p in r["predictions"]:
            ai = p.get("ai") or {}
            if not all(isinstance(ai.get(k), (int, float)) for k in ("low", "high")) or not p.get("price_at_prediction"):
                continue
            by_key.setdefault((p["symbol"], p["horizon"]), []).append((r["run"], p))

    pairs = []
    for (sym, h), items in sorted(by_key.items()):
        if len(items) < 2:
            continue
        starts = {p["price_at_prediction"] for _, p in items}
        if len(starts) > 1:
            warnings.append(f"{sym} {h}: runs used different start prices {sorted(starts)}; spread is measured against their mean")
        start = mean(p["price_at_prediction"] for _, p in items)
        lows = [p["ai"]["low"] / start * 100 for _, p in items]
        highs = [p["ai"]["high"] / start * 100 for _, p in items]
        widths = [hi - lo for lo, hi in zip(lows, highs)]
        ups = [p["ai"]["prob_up"] * 100 for _, p in items if isinstance(p["ai"].get("prob_up"), (int, float))]
        row = {
            "symbol": sym, "horizon": h, "runs": len(items),
            "low_sd_pct": round(_sd(lows), 3), "low_range_pct": round(max(lows) - min(lows), 3),
            "high_sd_pct": round(_sd(highs), 3), "high_range_pct": round(max(highs) - min(highs), 3),
            "width_mean_pct": round(mean(widths), 3), "width_sd_pct": round(_sd(widths), 3),
        }
        if len(ups) > 1:
            row.update({"up_mean_pp": round(mean(ups), 2), "up_sd_pp": round(_sd(ups), 2), "up_range_pp": round(max(ups) - min(ups), 2)})
        gaps = [(abs(p["ai"]["low"] - p["baseline"]["low"]) + abs(p["ai"]["high"] - p["baseline"]["high"])) / 2 / start * 100
                for _, p in items if isinstance((p.get("baseline") or {}).get("low"), (int, float))]
        if gaps:
            row["baseline_gap_pct"] = round(mean(gaps), 3)
        pairs.append(row)

    def med(key):
        vals = [r[key] for r in pairs if key in r]
        return round(median(vals), 3) if vals else None

    summary = {"n_runs": len(runs), "n_pairs": len(pairs),
               "median_low_sd_pct": med("low_sd_pct"), "median_high_sd_pct": med("high_sd_pct"),
               "median_width_sd_pct": med("width_sd_pct"), "median_up_sd_pp": med("up_sd_pp"),
               "median_baseline_gap_pct": med("baseline_gap_pct")}
    return {"pairs": pairs, "summary": summary, "warnings": warnings}


def _fmt(v, d=2):
    return "-" if v is None else f"{v:.{d}f}"


def print_report(rep, out=None):
    out = out or sys.stdout  # resolved at call time so redirected stdout is honored
    s = rep["summary"]
    print(f"Repeatability: {s['n_runs']} runs, {s['n_pairs']} symbol-horizon pairs found in 2+ runs", file=out)
    for w in rep["warnings"]:
        print("WARNING:", w, file=out)
    if not rep["pairs"]:
        print("Nothing to compare: each symbol-horizon needs at least two runs.", file=out)
        return
    head = ["symbol", "hz", "runs", "low sd%", "low rng%", "high sd%", "high rng%", "width%", "width sd%", "up mean", "up sd pp", "up rng pp", "vs base%"]
    print("  ".join(f"{h:>9}" for h in head), file=out)
    for r in rep["pairs"]:
        cells = [r["symbol"], r["horizon"], str(r["runs"]), _fmt(r["low_sd_pct"]), _fmt(r["low_range_pct"]),
                 _fmt(r["high_sd_pct"]), _fmt(r["high_range_pct"]), _fmt(r["width_mean_pct"]), _fmt(r["width_sd_pct"]),
                 _fmt(r.get("up_mean_pp"), 1), _fmt(r.get("up_sd_pp"), 1), _fmt(r.get("up_range_pp"), 1), _fmt(r.get("baseline_gap_pct"))]
        print("  ".join(f"{c:>9}" for c in cells), file=out)
    print(f"Median across pairs: low sd {_fmt(s['median_low_sd_pct'])}% of price, high sd {_fmt(s['median_high_sd_pct'])}%, "
          f"width sd {_fmt(s['median_width_sd_pct'])} pts, chance-up sd {_fmt(s['median_up_sd_pp'], 1)} pts", file=out)
    if s["median_baseline_gap_pct"] is not None:
        print(f"Median AI-vs-baseline gap: {_fmt(s['median_baseline_gap_pct'])}% of price. If that is not clearly larger than the "
              f"rerun spread above, the AI's departures from the baseline are within its own noise.", file=out)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("runs", nargs="*", help="run files or folders of *.json run files")
    ap.add_argument("--json", metavar="OUT", help="also write the report as JSON")
    ap.add_argument("--hash", metavar="PROMPT_FILE", help="print the sha256 to record as provenance.prompt_hash, then exit")
    args = ap.parse_args(argv)
    if args.hash:
        print(prompt_hash(args.hash))
        return 0
    files = run_files(args.runs)
    if len(files) < 2:
        ap.error("need at least two run files")
    rep = analyze([load_run(f) for f in files])
    print_report(rep)
    if args.json:
        pathlib.Path(args.json).write_text(json.dumps(rep, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
