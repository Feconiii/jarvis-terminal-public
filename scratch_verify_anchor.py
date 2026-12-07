"""scratch_verify_anchor.py — the price-at-call anchor rule, proved both ways.

WHY THIS EXISTS (2026-09-08). Five EXIT calls were read off the dashboard as "5 of 5 working,
25% of decline avoided". They were not. Each EXIT had inherited the June anchor of the HOLD it
replaced, so the scorecard was crediting the exits with the eleven-week fall that CAUSED them.
Two of the five were two days old. One had risen since the exit was called.

The rule now: an anchor survives while the view is CONTINUOUS (BUY -> HOLD), and resets the
moment the view REVERSES (HOLD -> EXIT, EXIT -> HOLD, WATCH -> BUY). Both halves matter --
without the first, any losing call could be re-priced at today's close to hide the loss.

Runs against a THROWAWAY store (JARVIS_VERDICTS_STORE), never the real one.
    python scratch_verify_anchor.py      ->  "ALL OK" or the first failure
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FAILS: list[str] = []


def check(name: str, got, want):
    ok = got == want
    print(("  ok   " if ok else "  FAIL ") + f"{name}: got {got!r}" + ("" if ok else f", want {want!r}"))
    if not ok:
        FAILS.append(name)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="jarvis-anchor-"))
    store = tmp / "verdicts.json"
    os.environ["JARVIS_VERDICTS_STORE"] = str(store)
    os.environ["JARVIS_FORCE_ROLE"] = "HOST"          # a mirror refuses to write
    sys.path.insert(0, str(ROOT))
    import verdicts as V

    if not hasattr(V, "SIDE"):
        print("FAIL: verdicts.SIDE missing — the re-anchor rule is not installed")
        return 1

    # The store is real code, so prices come from the real database; drive it with explicit
    # price_at_call/as_of instead (the same replay path the phone uses).
    def setv(call, price, day, **kw):
        return V.set_verdict("TEST", call, price_at_call=price, as_of=day, thesis="t", **kw)

    print("1. a CONTINUING view keeps its first anchor (this is the anti-reset rule)")
    setv("BUY", 100.0, "2026-01-05")
    v = setv("HOLD", 80.0, "2026-03-05")
    check("BUY->HOLD keeps price_at_call", v["price_at_call"], 100.0)
    check("BUY->HOLD keeps first_seen", v["first_seen"], "2026-01-05")
    v = setv("HOLD", 70.0, "2026-04-05")
    check("HOLD->HOLD keeps price_at_call", v["price_at_call"], 100.0)

    print("2. a REVERSAL starts a fresh clock at the price it was called at")
    v = setv("EXIT", 60.0, "2026-05-05")
    check("HOLD->EXIT re-anchors price", v["price_at_call"], 60.0)
    check("HOLD->EXIT re-anchors first_seen", v["first_seen"], "2026-05-05")

    print("3. and back again — the EXIT's own record is archived, the new HOLD starts today")
    v = setv("HOLD", 50.0, "2026-06-05")
    check("EXIT->HOLD re-anchors price", v["price_at_call"], 50.0)
    check("EXIT->HOLD re-anchors first_seen", v["first_seen"], "2026-06-05")
    hist = json.loads(Path(V.HISTORY_STORE).read_text(encoding="utf-8"))
    hist = hist if isinstance(hist, list) else hist.get("history", [])
    check("every reversal archived the old call", len(hist), 3)
    check("the archived EXIT kept ITS anchor", [h["price_at_call"] for h in hist if h["call"] == "EXIT"], [60.0])

    print("4. WATCH is direction-less: a watched name bought later is priced at the BUY")
    V.set_verdict("W", "WATCH", price_at_call=100.0, as_of="2026-01-05", buy_below=70.0)
    v = V.set_verdict("W", "BUY", price_at_call=65.0, as_of="2026-02-05")
    check("WATCH->BUY re-anchors", v["price_at_call"], 65.0)

    print("5. levels still persist across an update (unchanged behaviour)")
    V.set_verdict("L", "BUY", price_at_call=100.0, as_of="2026-01-05", stop=80.0, target=150.0)
    v = V.set_verdict("L", "HOLD", price_at_call=110.0, as_of="2026-02-05")
    check("stop persists", v["stop"], 80.0)
    check("target persists", v["target"], 150.0)

    print("6. the real store was never touched")
    check("real cache/verdicts.json untouched", (ROOT / "cache" / "verdicts.json").exists()
          and json.loads((ROOT / "cache" / "verdicts.json").read_text(encoding="utf-8")).get("verdicts", {}).get("TEST") is None, True)

    print("\n" + ("ALL OK" if not FAILS else f"{len(FAILS)} FAILURE(S): " + ", ".join(FAILS)))
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
