import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))
import breaches


def pred(sym="AAA", made="2026-01-01", resolves="2026-01-20", low=90.0, pid="p1"):
    return {"id": pid, "symbol": sym, "made_at": made, "resolves_on": resolves, "horizon": "1m",
            "price_at_prediction": 100.0, "ai": {"low": low, "high": 110.0, "level": 0.8}}


def series(start_day, closes):
    return {f"2026-01-{start_day + i:02d}": c for i, c in enumerate(closes)}


def test_first_breach_only_and_forward_returns():
    prices = {"AAA": series(1, [100, 95, 89, 85, 88, 90, 92, 91, 93, 94, 95]),
              "SPY": series(1, [100] * 11)}
    ev = breaches.find_breaches([pred()], prices)
    assert len(ev) == 1
    e = ev[0]
    assert e["date"] == "2026-01-03" and e["close"] == 89
    assert e["pct_below_low"] == round((89 / 90 - 1) * 100, 2)
    assert e["forward"]["5"] == round((91 / 89 - 1) * 100, 2)  # 5 trading days later
    assert e["forward"]["10"] is None  # not enough data yet
    assert e["forward_spy"]["5"] == 0.0


def test_no_breach_when_close_stays_inside_or_breaches_after_resolve():
    prices = {"AAA": series(1, [100, 95, 92, 91, 95]) | {"2026-01-25": 50.0}, "SPY": series(1, [100] * 5)}
    assert breaches.find_breaches([pred()], prices) == []


def test_close_on_made_at_does_not_count():
    prices = {"AAA": {"2026-01-01": 80.0, "2026-01-02": 95.0}}
    assert breaches.find_breaches([pred()], prices) == []


def test_run_summary_shape_and_minimum():
    prices = {"AAA": series(1, [100, 95, 89, 85, 88, 90, 92, 91, 93, 94, 95]), "SPY": series(1, [100] * 11)}
    out = breaches.run([pred()], prices)
    assert out["n_breaches"] == 1 and out["min_n"] == breaches.MIN_N
    assert out["summary"]["all"]["5"]["n"] == 1
    assert out["summary"]["all"]["10"]["n"] == 0
