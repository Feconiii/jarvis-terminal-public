"""
themes_lib.py — the persistent, ACCUMULATING Themes Library.

The point: discovered themes and names are NEVER replaced. Each /jarvis-themes run
MERGES new finds in and updates existing ones (phase, thesis, last_seen) — so the
library grows into an expansive research base that you build over time.

Tickers in the library are also fed into scoring (run_data / run_scoring), so every
discovered off-index small-cap gets graded and KEEPS getting graded across refreshes.

Data model (cache/themes_library.json):
{
  "updated_at": "YYYY-MM-DD",
  "themes": {
    "<theme name>": {
      "name", "phase", "thesis", "macro", "first_seen", "last_seen",
      "names": { "<TICKER>": {"ticker","reason","moat","first_seen","last_seen"} }
    }
  }
}
"""
import json
from datetime import datetime
import os
from pathlib import Path

ROOT = Path(__file__).parent
# JARVIS_THEMES_STORE: the verifier (scratch_verify_phone.py) points this at a temp copy so its
# write-back round trip cannot touch the real library (it did, once — "Phone Test Theme", 2026-09-04).
LIB = Path(os.environ["JARVIS_THEMES_STORE"]) if os.environ.get("JARVIS_THEMES_STORE") else ROOT / "cache" / "themes_library.json"
OLD = ROOT / "cache" / "themes.json"          # legacy single-shot themes — seeds the library once


def _today():
    return datetime.now().strftime("%Y-%m-%d")


def _seed_from_old():
    lib = {"updated_at": None, "themes": {}}
    try:
        if OLD.exists():
            old = json.loads(OLD.read_text(encoding="utf-8"))
            day = str(old.get("updated_at") or _today())[:10]
            for t in old.get("themes", []):
                nm = (t.get("name") or "Theme").strip()
                names = {}
                for x in t.get("tickers", []):
                    tk = str((x.get("ticker") if isinstance(x, dict) else x) or "").upper().strip()
                    if not tk:
                        continue
                    reason = (x.get("reason") or x.get("thematic_fit") or "") if isinstance(x, dict) else ""
                    moat = (x.get("fundamental_fit") or "") if isinstance(x, dict) else ""
                    names[tk] = {"ticker": tk, "reason": reason, "moat": moat,
                                 "first_seen": day, "last_seen": day}
                lib["themes"][nm] = {
                    "name": nm, "phase": t.get("phase") or "",
                    "thesis": t.get("rationale") or "", "macro": t.get("macro_thesis") or "",
                    "first_seen": day, "last_seen": day, "names": names,
                }
            lib["updated_at"] = day
    except Exception:
        pass
    return lib


def load():
    try:
        if LIB.exists():
            return json.loads(LIB.read_text(encoding="utf-8"))
    except Exception:
        pass
    return _seed_from_old()


def save(lib):
    LIB.parent.mkdir(parents=True, exist_ok=True)
    LIB.write_text(json.dumps(lib, indent=2), encoding="utf-8")


def _norm(name):
    """Match key for theme identity. The library keyed themes on the EXACT name string, so
    "Copper & Critical-Minerals Supercycle" and "Copper & Critical Minerals Supercycle" — one
    hyphen apart — lived side by side as two themes for two months. Identity ignores case,
    punctuation and spacing; the display name still keeps whatever it was written as."""
    return "".join(ch for ch in str(name or "").lower() if ch.isalnum())


def _find(lib, name):
    """Existing theme whose name normalizes the same, or None."""
    key = _norm(name)
    if not key:
        return None, None
    for k, th in lib.get("themes", {}).items():
        if _norm(th.get("name") or k) == key:
            return k, th
    return None, None


def consolidate(lib=None):
    """One-shot repair: fold themes that are the same theme under different spellings into one.
    Keeps the earliest first_seen, the latest last_seen, the longest thesis/macro, and the UNION
    of names (each name keeping its own earliest first_seen). Persists and returns the library."""
    lib = lib if lib is not None else load()
    merged, seen = {}, {}
    for k, th in (lib.get("themes") or {}).items():
        key = _norm(th.get("name") or k)
        if key not in seen:
            seen[key] = k
            merged[k] = th
            continue
        keep = merged[seen[key]]
        for f in ("thesis", "macro", "phase"):          # longest wins — the fuller write-up
            if len(str(th.get(f) or "")) > len(str(keep.get(f) or "")):
                keep[f] = th.get(f)
        for f, pick in (("first_seen", min), ("last_seen", max)):
            vals = [v for v in (keep.get(f), th.get(f)) if v]
            if vals:
                keep[f] = pick(vals)
        for tk, nm in (th.get("names") or {}).items():
            ex = keep.setdefault("names", {}).get(tk)
            if not ex:
                keep["names"][tk] = nm
            else:
                for f, pick in (("first_seen", min), ("last_seen", max)):
                    vals = [v for v in (ex.get(f), nm.get(f)) if v]
                    if vals:
                        ex[f] = pick(vals)
                for f in ("reason", "moat"):
                    if len(str(nm.get(f) or "")) > len(str(ex.get(f) or "")):
                        ex[f] = nm.get(f)
    lib["themes"] = merged
    save(lib)
    return lib


def merge(discoveries):
    """Merge discovered themes into the library — ACCUMULATE, never replace.
    discoveries: list of {name, phase, thesis, macro, names:[{ticker, reason, moat}]}.
    Returns the updated library (and persists it)."""
    today = _today()
    lib = load()
    lib["updated_at"] = today
    for d in (discoveries or []):
        name = str(d.get("name") or "").strip()
        if not name:
            continue
        _k, th = _find(lib, name)
        if not th:
            th = {"name": name, "phase": d.get("phase") or "", "thesis": d.get("thesis") or "",
                  "macro": d.get("macro") or "", "first_seen": today, "last_seen": today, "names": {}}
            lib["themes"][name] = th
        else:
            th["last_seen"] = today
            for f in ("phase", "thesis", "macro"):
                if d.get(f):
                    th[f] = d[f]
        for nm in d.get("names", []) or []:
            tk = str(nm.get("ticker") or "").upper().strip()
            if not tk:
                continue
            ex = th["names"].get(tk)
            if not ex:
                th["names"][tk] = {"ticker": tk, "reason": nm.get("reason") or "",
                                   "moat": nm.get("moat") or "", "first_seen": today, "last_seen": today}
            else:
                ex["last_seen"] = today
                if nm.get("reason"):
                    ex["reason"] = nm["reason"]
                if nm.get("moat"):
                    ex["moat"] = nm["moat"]
    save(lib)
    return lib


def add_theme(name, phase="", thesis="", macro="", names=None):
    """Merge ONE theme. names = [{ticker, reason, moat}]. Convenience for the skill."""
    return merge([{"name": name, "phase": phase, "thesis": thesis, "macro": macro, "names": names or []}])


def all_tickers():
    """Every ticker in the library — unioned into scoring so discovered names get graded
    and persist across refreshes."""
    out = set()
    for th in load().get("themes", {}).values():
        out.update(th.get("names", {}).keys())
    return sorted(out)


if __name__ == "__main__":
    lib = load()
    print(f"themes: {len(lib.get('themes', {}))}  ·  tickers: {len(all_tickers())}  ·  updated: {lib.get('updated_at')}")
    for nm, th in list(lib.get("themes", {}).items())[:6]:
        print(f"  - {nm} [{th.get('phase')}] · {len(th.get('names', {}))} names · seen {th.get('first_seen')}")
