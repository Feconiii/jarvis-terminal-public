"""Verify the action-alert layer against his REAL book, without sending anything.

Three things must hold before this is allowed near his phone:
  1. It fires on the right names — his EXIT calls and his breached stops, nothing invented.
  2. It fires ONCE. The second identical cycle must be silent, or we have rebuilt FRAGILE.
  3. It suppresses honestly — no calls, or a stale book, means no alert (not a guess).
"""
import json
import pathlib
import sqlite3

from sentinel import whatnow as WN
from sentinel import alert as A

ROOT = pathlib.Path(__file__).parent
pf = json.loads((ROOT / "cache" / "portfolio.json").read_text(encoding="utf-8"))
calls = json.loads((ROOT / "cache" / "verdicts.json").read_text(encoding="utf-8")).get("verdicts", {})

c = sqlite3.connect(ROOT / "cache" / "jarvis.db")
fresh = {t: p for t, p in c.execute(
    "SELECT ticker, close FROM daily_prices WHERE date=(SELECT MAX(date) FROM daily_prices)")}
c.close()

plan = WN.build("RECOVERY_WATCH", pf["stocks"], calls, tactical=29, fragility=61, prices=fresh)
ranked = [r for r in plan["ranked"] if r["tier"] in A.ACTION_TIERS]
print(f"tier 1-2 positions in the live book: {len(ranked)}")
for r in ranked:
    print(f"  tier {r['tier']}  {r['ticker']:6s} ${r['value']:>9,.0f}  {r['why']}")

# --- capture what would be pushed, without pushing it
sent = []
A.send_system = lambda conn, cfg, title, body, prio, tag: (sent.append((title, body, prio)), True)[1]   # "delivered"
cfg = {"runtime_dir": str(ROOT / "output"), "alerts": {"enabled": False}}
state_file = pathlib.Path(cfg["runtime_dir"]) / "action_flagged.json"
state_file.unlink(missing_ok=True)

r1 = A.check_actions(None, cfg, plan, book_fresh=True)
r2 = A.check_actions(None, cfg, plan, book_fresh=True)          # identical cycle
r3 = A.check_actions(None, cfg, plan, book_fresh=False)         # stale book
empty = dict(plan, ranked=[])
r4 = A.check_actions(None, cfg, empty, book_fresh=True)         # nothing flagged

print(f"\ncycle 1 (first sight):   {r1}")
print(f"cycle 2 (same state):    {r2}")
print(f"cycle 3 (stale book):    {r3}")
print(f"cycle 4 (all clear):     {r4}")

if sent:
    print("\n--- THE ALERT HE WOULD ACTUALLY RECEIVE " + "-" * 36)
    print(f"[{sent[0][2]}] {sent[0][0]}\n")
    print(sent[0][1])
    print("-" * 76)

fails = []
if not r1:
    fails.append("cycle 1 sent nothing despite tier 1-2 names present")
if r2 is not None:
    fails.append("cycle 2 RE-ALERTED — this is the FRAGILE disease")
if r3 is not None:
    fails.append("stale book still alerted")
if r4 is not None:
    fails.append("alerted with nothing flagged")
if len(sent) != 1:
    fails.append(f"expected exactly 1 push, got {len(sent)}")

# re-arm: a name must be SEEN clear for REARM_MINUTES of wall-clock time before it may speak again
import datetime as _dt
t0 = _dt.datetime.now(_dt.timezone.utc)
for m in range(0, A.REARM_MINUTES + 1, 10):
    A.check_actions(None, cfg, empty, book_fresh=True, now=t0 + _dt.timedelta(minutes=m))
r5 = A.check_actions(None, cfg, plan, book_fresh=True,
                     now=t0 + _dt.timedelta(minutes=A.REARM_MINUTES + 1))
print(f"\ncycle 5 (re-armed after {A.REARM_MINUTES} min seen clear): {r5}")
if not r5:
    fails.append("never re-armed — a real second breach would be missed")

state_file.unlink(missing_ok=True)
print("\n" + ("FAIL: " + "; ".join(fails) if fails else
              "PASS — fires once on his real lines, silent when repeated, suppresses honestly"))
