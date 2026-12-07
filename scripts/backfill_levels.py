"""
scripts/backfill_levels.py — ONE-TIME backfill of stop/target levels onto existing calls
that were recorded before verdicts.py supported them.

Reuses the EXACT same technical read the action panel uses (build_dashboard._technical_levels)
for the stop, and the analyst-target price already baked into the drill-down for the target —
never invents a number. Only fills a level that is currently missing; never overwrites a level
you (or a skill) already set deliberately.

Run once:  PYTHONUTF8=1 python scripts/backfill_levels.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def main():
    import verdicts as V
    import build_dashboard as B

    vs = V.all_verdicts()
    directional = {tk: v for tk, v in vs.items() if v.get("call") in ("BUY", "HOLD", "SHORT")}
    if not directional:
        print("No BUY/HOLD/SHORT calls need backfilling.")
        return

    # Build once — same detail bundle the dashboard uses, so target/price are consistent.
    data = B.gather()
    details = data.get("details", {})

    filled, skipped = [], []
    for tk, v in directional.items():
        has_stop = v.get("stop") is not None
        has_target = v.get("target") is not None
        if has_stop and has_target:
            skipped.append(tk)
            continue
        d = details.get(tk, {}) or {}
        m = d.get("m", {}) or {}
        price = m.get("price")
        target = m.get("target")
        levels = B._technical_levels(tk, price) if price else {}
        stop = levels.get("invalid")

        new_stop = v.get("stop") if has_stop else (round(stop, 2) if stop is not None else None)
        # An analyst-mean "target" the price has already run past is not an upside target —
        # it fires a meaningless TARGET HIT the moment the monitor runs. Require real headroom.
        if target and price and target <= price * 1.02:
            target = None
        new_target = v.get("target") if has_target else (round(target, 2) if target else None)
        if new_stop is None and new_target is None:
            skipped.append(tk)
            continue

        V.set_verdict(tk, v["call"], v.get("conviction", ""), v.get("thesis", ""),
                      v.get("source", "jarvis"), stop=new_stop, target=new_target,
                      buy_below=v.get("buy_below"))
        filled.append((tk, new_stop, new_target))

    print(f"Backfilled {len(filled)} call(s):")
    for tk, stop, target in filled:
        print(f"  {tk:6}  stop={stop}  target={target}")
    if skipped:
        print(f"Skipped {len(skipped)} (already had levels, or no price data): {', '.join(skipped)}")


if __name__ == "__main__":
    main()
