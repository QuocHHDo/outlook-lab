import io
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import repeatability  # noqa: E402
import validate  # noqa: E402


def _pred(low, high, up, start=100.0, sym="SPY", h="1w", base=None):
    p = {"symbol": sym, "horizon": h, "price_at_prediction": start, "ai": {"low": low, "high": high, "level": 0.8, "prob_up": up}}
    if base:
        p["baseline"] = {"low": base[0], "high": base[1], "level": 0.8}
    return p


def _run(name, preds, prompt="sha256:" + "a" * 64):
    return {"run": name, "provenance": {"prompt_hash": prompt}, "predictions": preds}


def test_spread_of_low_high_and_chance_up_across_reruns():
    runs = [_run("r1", [_pred(95, 105, 0.50, base=(94, 106))]),
            _run("r2", [_pred(96, 106, 0.54, base=(94, 106))]),
            _run("r3", [_pred(97, 104, 0.52, base=(94, 106))])]
    rep = repeatability.analyze(runs)
    assert rep["warnings"] == []
    (row,) = rep["pairs"]
    assert row["runs"] == 3
    assert row["low_sd_pct"] == 1.0 and row["low_range_pct"] == 2.0
    assert row["high_range_pct"] == 2.0
    assert row["width_mean_pct"] == 9.0
    assert row["up_mean_pp"] == 52.0 and row["up_sd_pp"] == 2.0 and row["up_range_pp"] == 4.0
    assert row["baseline_gap_pct"] == round(((1 + 1) / 2 + (2 + 0) / 2 + (3 + 2) / 2) / 3, 3)
    assert rep["summary"]["n_pairs"] == 1 and rep["summary"]["median_up_sd_pp"] == 2.0


def test_pairs_need_two_runs_and_mismatches_are_warned():
    runs = [_run("r1", [_pred(95, 105, 0.5), _pred(10, 12, 0.5, sym="QQQ")]),
            _run("r2", [_pred(95, 105, 0.5, start=101)], prompt="sha256:" + "b" * 64)]
    rep = repeatability.analyze(runs)
    assert [r["symbol"] for r in rep["pairs"]] == ["SPY"]  # QQQ is in one run only
    assert any("different prompts" in w for w in rep["warnings"])
    assert any("different start prices" in w for w in rep["warnings"])
    rep2 = repeatability.analyze([{"run": "a", "predictions": [_pred(95, 105, 0.5)]}, {"run": "b", "predictions": [_pred(95, 105, 0.5)]}])
    assert any("no prompt_hash" in w for w in rep2["warnings"])


def test_cli_reads_run_files_and_folders(tmp_path, capsys):
    for i, low in enumerate((95, 96)):
        (tmp_path / f"run{i}.json").write_text(json.dumps([_pred(low, 105, 0.5)]))
    out = tmp_path / "rep.json"
    assert repeatability.main([str(tmp_path), "--json", str(out)]) == 0
    assert "Repeatability: 2 runs, 1 symbol-horizon pairs" in capsys.readouterr().out
    assert json.loads(out.read_text())["pairs"][0]["low_range_pct"] == 1.0


def test_prompt_hash_ignores_line_endings(tmp_path):
    a, b = tmp_path / "a.txt", tmp_path / "b.txt"
    a.write_bytes(b"line one\nline two\n")
    b.write_bytes(b"line one\r\nline two\r\n")
    h = repeatability.prompt_hash(a)
    assert h == repeatability.prompt_hash(b) and validate.PROMPT_HASH.match(h)


def test_provenance_is_optional_and_checked_when_present():
    base = {"id": "p", "symbol": "SPY", "made_at": "2026-12-07", "horizon": "1w", "resolves_on": "2026-12-11",
            "price_at_prediction": 100, "ai": {"low": 95, "high": 105, "level": 0.8, "prob_up": 0.5},
            "baseline": {"low": 94, "high": 106, "level": 0.8, "method": "implied_vol"}}
    assert validate.validate([base]) == []
    good = dict(base, provenance={"model_name": "Claude Opus 5.5", "model_version": "claude-opus-5-5",
                                  "prompt_version": "weekly-v1", "generated_at": "2026-12-07T15:02:11Z"})
    assert validate.validate([good]) == []
    bad = dict(base, provenance={"model_name": "", "prompt_hash": "abc", "generated_at": "Dec 7"})
    errs = validate.validate([bad])
    assert any("model_name" in e for e in errs) and any("model_version" in e for e in errs)
    assert any("prompt_hash" in e for e in errs) and any("generated_at" in e for e in errs)
    assert any("prompt_version or prompt_hash" in e for e in validate.validate([dict(base, provenance={
        "model_name": "m", "model_version": "v", "generated_at": "2026-12-07T15:02:11Z"})]))
