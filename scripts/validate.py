"""Check data/predictions.json before it is committed. Exit 1 on any problem."""
import re
import sys

from common import HORIZONS, RETIRED, load, parse_date

BASELINE_METHODS = {"implied_vol", "hist_vol"}


def check_range(errors, pid, name, obj):
    if not isinstance(obj, dict):
        errors.append(f"{pid}: {name} missing")
        return
    for key in ("low", "high", "level"):
        if not isinstance(obj.get(key), (int, float)):
            errors.append(f"{pid}: {name}.{key} must be a number")
            return
    if not obj["low"] < obj["high"]:
        errors.append(f"{pid}: {name}.low must be below {name}.high")
    if not 0 < obj["level"] < 1:
        errors.append(f"{pid}: {name}.level must be between 0 and 1")


PROMPT_HASH = re.compile(r"^sha256:[0-9a-f]{64}$")
ISO_UTC = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?Z$")


def check_provenance(errors, pid, prov):
    """Optional on each prediction; older ones have none and show "model: not recorded"."""
    if not isinstance(prov, dict):
        errors.append(f"{pid}: provenance must be an object")
        return
    for key in ("model_name", "model_version"):
        if not (isinstance(prov.get(key), str) and prov[key].strip()):
            errors.append(f"{pid}: provenance.{key} must be a non-empty string")
    if not (prov.get("prompt_version") or prov.get("prompt_hash")):
        errors.append(f"{pid}: provenance needs prompt_version or prompt_hash (or both)")
    if "prompt_version" in prov and not (isinstance(prov["prompt_version"], str) and prov["prompt_version"].strip()):
        errors.append(f"{pid}: provenance.prompt_version must be a non-empty string")
    if "prompt_hash" in prov and not (isinstance(prov["prompt_hash"], str) and PROMPT_HASH.match(prov["prompt_hash"])):
        errors.append(f"{pid}: provenance.prompt_hash must look like sha256:<64 lowercase hex> (scripts/repeatability.py --hash FILE)")
    if not (isinstance(prov.get("generated_at"), str) and ISO_UTC.match(prov["generated_at"])):
        errors.append(f"{pid}: provenance.generated_at must be a UTC time like 2026-12-07T15:02:11Z")


def validate(predictions, locks=None):
    errors, seen = [], set()
    locks = locks or {}
    for i, p in enumerate(predictions):
        pid = p.get("id", f"#{i}")
        if pid in seen:
            errors.append(f"{pid}: duplicate id")
        seen.add(pid)
        for key in ("symbol", "made_at", "horizon", "resolves_on", "price_at_prediction"):
            if key not in p:
                errors.append(f"{pid}: missing {key}")
        if p.get("horizon") not in HORIZONS:
            errors.append(f"{pid}: horizon must be one of {sorted(HORIZONS)}")
        try:
            if parse_date(p["resolves_on"]) <= parse_date(p["made_at"]):
                errors.append(f"{pid}: resolves_on must be after made_at")
        except (KeyError, ValueError):
            errors.append(f"{pid}: made_at/resolves_on must be YYYY-MM-DD dates")
        if not isinstance(p.get("price_at_prediction"), (int, float)) or p.get("price_at_prediction", 0) <= 0:
            errors.append(f"{pid}: price_at_prediction must be a positive number")
        check_range(errors, pid, "ai", p.get("ai"))
        check_range(errors, pid, "baseline", p.get("baseline"))
        base = p.get("baseline") or {}
        if base.get("method") not in BASELINE_METHODS:
            errors.append(f"{pid}: baseline.method must be one of {sorted(BASELINE_METHODS)}")
        if p.get("blind"):
            lock = locks.get(pid)
            ai = p.get("ai") or {}
            if not lock:
                errors.append(f"{pid}: blind=true needs an entry in data/locks.json committed before the baseline")
            elif any(lock.get(k) != ai.get(k) for k in ("low", "high", "prob_up")):
                errors.append(f"{pid}: ai range differs from its lock in data/locks.json")
            else:
                locked_at = lock.get("locked_at")
                pulled = (p.get("baseline") or {}).get("iv_updated_at")
                if not locked_at:
                    errors.append(f"{pid}: lock has no locked_at timestamp")
                elif pulled and locked_at >= pulled:
                    errors.append(f"{pid}: lock ({locked_at}) must be earlier than the IV pull ({pulled})")
        prob = (p.get("ai") or {}).get("prob_up")
        if prob is not None and not (isinstance(prob, (int, float)) and 0 <= prob <= 1):
            errors.append(f"{pid}: ai.prob_up must be between 0 and 1")
        if "provenance" in p:
            check_provenance(errors, pid, p["provenance"])
    return errors


EVENT_TYPES = {"scheduled", "shock", "watch"}
EXPOSURE_SIDES = {"gain", "hurt", "unclear"}
EXPOSURE_SYMBOL = re.compile(r"^[A-Z]{1,5}(\.[A-Z])?$")
WATCH_STATUS = {"rumor", "reported", "disputed"}
WATCH_DIRECTION = {"bull", "bear", "mixed"}
EVENT_CAUSES = {"fed", "rates", "stocks", "company", "commodity", "policy"}
EVENT_KINDS = {"fed", "macro", "earnings", "market", "shock", "politics"}


IMPACT_CONFIDENCE = {"low", "medium"}


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def validate_watch_extras(eid, e):
    errors = []
    if "market_prob" in e:
        mp = e["market_prob"]
        if not (_num(mp) and 0 <= mp <= 1):
            errors.append(f"{eid}: market_prob must be a number between 0 and 1")
        if e.get("market_prob_bound", "max") not in ("max", "exact"):
            errors.append(f"{eid}: market_prob_bound must be max or exact")
    for key in ("resolves_if", "short"):
        if key in e and not (isinstance(e[key], str) and e[key].strip()):
            errors.append(f"{eid}: {key} must be a non-empty string")
    if "checked" in e:
        try:
            parse_date(e["checked"])
        except (TypeError, ValueError):
            errors.append(f"{eid}: checked must be a YYYY-MM-DD date")
    imp = e.get("impact")
    if imp is None:
        return errors
    if not isinstance(imp, dict):
        return errors + [f"{eid}: impact must be an object"]
    if imp.get("confidence") not in IMPACT_CONFIDENCE:
        errors.append(f"{eid}: impact.confidence must be one of {sorted(IMPACT_CONFIDENCE)}")
    if not (isinstance(imp.get("basis"), str) and imp["basis"].strip()):
        errors.append(f"{eid}: impact.basis must say where the range comes from")
    ranges = imp.get("ranges")
    if not isinstance(ranges, dict) or "SPY" not in ranges:
        errors.append(f"{eid}: impact.ranges must be an object that includes SPY")
    else:
        for sym, r in ranges.items():
            ok = isinstance(r, list) and len(r) == 2 and all(_num(x) for x in r) and r[0] <= r[1] and all(-50 <= x <= 50 for x in r)
            if not ok:
                errors.append(f"{eid}: impact.ranges.{sym} must be [low, high] in percent, low <= high")
    for s in imp.get("sources", []):
        if not str(s.get("url", "")).startswith("https://"):
            errors.append(f"{eid}: every impact source needs an https url")
    return errors


def validate_reaction(eid, e):
    """A scheduled event's call on SPY's close-to-close move in the session that reacts to it."""
    r = e["reaction"]
    if e.get("type") != "scheduled":
        return [f"{eid}: reaction is only for scheduled events"]
    if not isinstance(r, dict):
        return [f"{eid}: reaction must be an object"]
    errors = []
    try:
        session = parse_date(r.get("session"))
        if session < parse_date(e.get("date")):
            errors.append(f"{eid}: reaction.session cannot be before the event date")
    except (TypeError, ValueError):
        errors.append(f"{eid}: reaction.session must be the YYYY-MM-DD trading day whose close is judged")
    pu = r.get("p_up")
    if not (_num(pu) and 0 < pu < 1):
        errors.append(f"{eid}: reaction.p_up must be a number strictly between 0 and 1")
    for key, sign in (("up", 1), ("down", -1)):
        rg = r.get(key)
        ok = (isinstance(rg, list) and len(rg) == 2 and all(_num(x) for x in rg) and rg[0] <= rg[1]
              and all(x * sign >= 0 and abs(x) <= 20 for x in rg))
        if not ok:
            errors.append(f"{eid}: reaction.{key} must be [low, high] in percent, on the {'positive' if sign > 0 else 'negative'} side")
    for key in ("implied", "normal"):
        if key in r and not (_num(r[key]) and 0 < r[key] <= 20):
            errors.append(f"{eid}: reaction.{key} must be a positive percent")
    if "as_of" in r:
        try:
            parse_date(r["as_of"])
        except (TypeError, ValueError):
            errors.append(f"{eid}: reaction.as_of must be a YYYY-MM-DD date")
    if r.get("confidence") not in IMPACT_CONFIDENCE:
        errors.append(f"{eid}: reaction.confidence must be one of {sorted(IMPACT_CONFIDENCE)}")
    if not (isinstance(r.get("basis"), str) and r["basis"].strip()):
        errors.append(f"{eid}: reaction.basis must say where the numbers come from")
    for s in r.get("sources", []):
        if not str(s.get("url", "")).startswith("https://"):
            errors.append(f"{eid}: every reaction source needs an https url")
    return errors


def validate_themes(doc):
    errors, themes = [], (doc or {}).get("themes")
    if not isinstance(themes, dict) or "market" not in themes:
        return ["themes.json must have a themes object that includes market"]
    from common import DEFAULT_SYMBOLS
    for key, t in themes.items():
        if not (isinstance(t, dict) and isinstance(t.get("label"), str) and t["label"].strip()):
            errors.append(f"theme {key}: needs a label")
            continue
        if t.get("fund") not in DEFAULT_SYMBOLS:
            errors.append(f"theme {key}: fund must be a tracked symbol")
        syms = t.get("symbols")
        if syms is not None and not (isinstance(syms, list) and syms and all(s in DEFAULT_SYMBOLS or s in RETIRED for s in syms)):
            errors.append(f"theme {key}: symbols must be null or a non-empty list of tracked or retired symbols")
    return errors


def validate_events(doc, themes_doc=None):
    errors = []
    scopes = set(((themes_doc or {}).get("themes") or {"market": 0, "tech": 0, "chips": 0, "gold": 0, "crypto": 0}).keys())
    events = doc.get("events", []) if isinstance(doc, dict) else None
    if events is None:
        return ["events.json must be an object with an events list"]
    for i, e in enumerate(events):
        eid = f"event #{i} ({e.get('title', '?')})"
        if e.get("type") not in EVENT_TYPES:
            errors.append(f"{eid}: type must be one of {sorted(EVENT_TYPES)}")
        if e.get("kind") not in EVENT_KINDS:
            errors.append(f"{eid}: kind must be one of {sorted(EVENT_KINDS)}")
        if not e.get("title"):
            errors.append(f"{eid}: missing title")
        if "importance" in e and e["importance"] not in ("high", "low"):
            errors.append(f"{eid}: importance must be high or low")
        for key in ("date", "end_date"):
            if key in e:
                try:
                    parse_date(e[key])
                except (TypeError, ValueError):
                    errors.append(f"{eid}: {key} must be a YYYY-MM-DD date")
        for src in e.get("sources", []):
            if not str(src.get("url", "")).startswith("https://"):
                errors.append(f"{eid}: every source needs an https url")
        if e.get("type") == "watch":
            if e.get("status") not in WATCH_STATUS:
                errors.append(f"{eid}: status must be one of {sorted(WATCH_STATUS)}")
            if e.get("direction") not in WATCH_DIRECTION:
                errors.append(f"{eid}: direction must be one of {sorted(WATCH_DIRECTION)}")
            prob = e.get("prob")
            if not (isinstance(prob, (int, float)) and not isinstance(prob, bool) and 0 <= prob <= 1):
                errors.append(f"{eid}: prob must be a number between 0 and 1")
            try:
                parse_date(e.get("by"))
            except (TypeError, ValueError):
                errors.append(f"{eid}: by must be a YYYY-MM-DD date the item is judged on")
        if "exposure" in e:
            ex, seen_sym = e["exposure"], set()
            if e.get("type") not in ("shock", "watch"):
                errors.append(f"{eid}: only shocks and watch items take exposure")
            if not (isinstance(ex, list) and 0 < len(ex) <= 12):
                errors.append(f"{eid}: exposure must be a list of 1 to 12 items")
            else:
                for x in ex:
                    sym = x.get("symbol") if isinstance(x, dict) else None
                    if not (isinstance(sym, str) and EXPOSURE_SYMBOL.match(sym)) or x.get("side") not in EXPOSURE_SIDES:
                        errors.append(f"{eid}: each exposure needs an uppercase symbol and a side of {sorted(EXPOSURE_SIDES)}")
                    elif sym in seen_sym:
                        errors.append(f"{eid}: exposure lists {sym} twice")
                    else:
                        seen_sym.add(sym)
        if "outcome" in e or "resolved_on" in e:
            if e.get("type") != "watch":
                errors.append(f"{eid}: only watch items take outcome and resolved_on")
            elif not isinstance(e.get("outcome"), bool):
                errors.append(f"{eid}: outcome must be true or false")
            else:
                try:
                    parse_date(e.get("resolved_on"))
                except (TypeError, ValueError):
                    errors.append(f"{eid}: a resolved item needs resolved_on as a YYYY-MM-DD date")
        if e.get("type") == "shock" and e.get("scope") not in scopes:
            errors.append(f"{eid}: a shock needs a scope, one of {sorted(scopes)}")
        if "cause" in e and e["cause"] not in EVENT_CAUSES:
            errors.append(f"{eid}: cause must be one of {sorted(EVENT_CAUSES)}")
        if "move" in e:
            mv = e["move"]
            if not (isinstance(mv, dict) and isinstance(mv.get("label"), str) and mv["label"].strip()
                    and mv.get("tone") in ("good", "bad", "flat")):
                errors.append(f"{eid}: move must be {{label, tone}} with tone good, bad or flat")
        if e.get("type") == "watch":
            errors += validate_watch_extras(eid, e)
        if "reaction" in e:
            errors += validate_reaction(eid, e)
        if not e.get("sources") and not e.get("note"):
            errors.append(f"{eid}: needs a source link or a note saying where the date came from")
    return errors


ERRATA_MATCH_KEYS = {"made_at", "ids", "symbols", "horizons"}


def errata_matches(entry, pred):
    m = entry.get("match") or {}
    return ((m.get("made_at") is None or pred.get("made_at") == m["made_at"])
            and (m.get("ids") is None or pred.get("id") in m["ids"])
            and (m.get("symbols") is None or pred.get("symbol") in m["symbols"])
            and (m.get("horizons") is None or pred.get("horizon") in m["horizons"]))


def validate_errata(doc, predictions):
    """data/errata.json: notes on past predictions, kept apart so predictions are never edited."""
    errors, seen = [], set()
    entries = doc.get("errata") if isinstance(doc, dict) else None
    if not isinstance(entries, list):
        return ["errata.json must be an object with an errata list"]
    for i, e in enumerate(entries):
        eid = f"erratum #{i} ({e.get('id', '?') if isinstance(e, dict) else '?'})"
        if not isinstance(e, dict):
            errors.append(f"{eid}: must be an object")
            continue
        if not (isinstance(e.get("id"), str) and e["id"].strip()):
            errors.append(f"{eid}: needs an id")
        elif e["id"] in seen:
            errors.append(f"{eid}: duplicate id")
        seen.add(e.get("id"))
        for key in ("title", "text"):
            if not (isinstance(e.get(key), str) and e[key].strip()):
                errors.append(f"{eid}: needs a non-empty {key}")
        try:
            parse_date(e.get("added"))
        except (TypeError, ValueError):
            errors.append(f"{eid}: added must be a YYYY-MM-DD date")
        m = e.get("match")
        if not (isinstance(m, dict) and m and set(m) <= ERRATA_MATCH_KEYS):
            errors.append(f"{eid}: match must be a non-empty object using only {sorted(ERRATA_MATCH_KEYS)}")
        elif not any(errata_matches(e, p) for p in predictions):
            errors.append(f"{eid}: match selects no prediction")
    return errors


def main():
    predictions = load("predictions.json", [])
    errors = validate(predictions, load("locks.json", {}))
    errata_doc = load("errata.json", None)
    if errata_doc is not None:
        errors += validate_errata(errata_doc, predictions)
    themes_doc = load("themes.json", None)
    if themes_doc is not None:
        errors += validate_themes(themes_doc)
    errors += validate_events(load("events.json", {"events": []}), themes_doc)
    for e in errors:
        print("ERROR:", e)
    if errors:
        sys.exit(1)
    print("predictions.json, events.json and errata.json OK")


if __name__ == "__main__":
    main()
