"""scratch_verify_fund_ui.py — the Build tab's Flagship Fund card renders from a real fund summary.

Builds a fund on a throwaway COPY of the database (never the real cache), runs one synthetic review +
fill so the card has trades/pending/checks to show, then executes the shipped fundBlock() (from
build_dashboard.py) with the page's own helpers (from the built dashboard) in node against that
DATA.fund. In-session screenshots don't work on this project; DOM/JS checks are the house rule.

    python scratch_verify_fund_ui.py   ->  "ALL OK" or the failures
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main():
    tmp = Path(tempfile.mkdtemp(prefix="jarvis-fund-ui-"))
    shutil.copy(ROOT / "cache" / "jarvis.db", tmp / "jarvis.db")
    shutil.copy(ROOT / "cache" / "verdicts.json", tmp / "verdicts.json")
    shutil.copy(ROOT / "cache" / "model_portfolio.json", tmp / "model_portfolio.json")
    os.environ["JARVIS_VERDICTS_STORE"] = str(tmp / "verdicts.json")
    os.environ["JARVIS_FORCE_ROLE"] = "HOST"
    sys.path.insert(0, str(ROOT))
    import database, fund, model_track, alerts
    database.DB_PATH = tmp / "jarvis.db"
    fund.STATE, fund.RATE_CACHE = tmp / "fund.json", tmp / "rates.json"
    model_track.SNAP = tmp / "model_portfolio.json"
    alerts.notify = lambda *a, **k: True
    fund.init()
    fund.record_frozen()
    fund.update(push=False)
    # a thesis check due + a pending sell, so every branch of the card has content
    st = fund.load_state()
    st["positions"]["BTSG"]["breach"] = {"date": st["last_processed"], "close": 1.0, "line": 52.0, "session": 1}
    fund._save_state(st)
    fund.review({"note": "ui test", "ops": [{"action": "SELL", "ticker": "DINO", "reason": "thesis_broken",
                                              "note": "synthetic test sell for the card render only"}]},
                tactical_state="NORMAL")
    F = fund.summary()

    src = (ROOT / "build_dashboard.py").read_text(encoding="utf-8")
    fb = re.search(r"function fundBlock\(\).*?\n(?=function renderBuild)", src, re.S).group(0)
    html = (ROOT / "output" / "jarvis_dashboard.html").read_text(encoding="utf-8")
    helpers = []
    for name in ("fmt", "pct", "cls"):
        helpers.append(re.search(rf"^const {name} = .*$", html, re.M).group(0))
    helpers.append(re.search(r"^function spark\(.*?\n(?=function |const )", html, re.S | re.M).group(0))
    helpers.append(re.search(r"^function escH\(.*$", src, re.M).group(0))
    if F["positions"]:                      # free text must be escaped, not parsed as markup
        F["positions"][0]["thesis"] = "margin <15% & rising <b>bold</b>"
    js = ("function openModal(){}\n" + "\n".join(helpers) + "\n" + fb +
          f"\nconst DATA = {{fund: {json.dumps(F)}}};\n" + r"""
const h = fundBlock();
const txt = h.replace(/<[^>]+>/g,' ').replace(/\s+/g,' ');
const F = DATA.fund; let fails = [];
function want(name, cond){ console.log((cond?'  ok   ':'  FAIL ')+name); if(!cond) fails.push(name); }
want('card renders', h.length > 500);
want('title says managed', txt.includes('Jarvis Flagship Fund · managed'));
want('every holding has a row', F.positions.every(p => txt.includes(p.ticker)));
want('return vs SPY shown', txt.includes('vs SPY'));
want('thesis check flagged', txt.includes('Thesis check due') && txt.includes('BTSG'));
want('pending sell shown', txt.includes('SELL DINO'));
want('frozen books shown as unmanaged', txt.includes('unmanaged') && txt.includes('jarvis-hc-2026-07-29'));
want('says it is not his account', txt.includes('not your account'));
want('no undefined/NaN leaks', !/undefined|NaN/.test(txt));
want('thesis text is escaped, not parsed as markup', h.includes('margin &lt;15% &amp; rising &lt;b&gt;bold&lt;/b&gt;'));
console.log(fails.length ? fails.length + ' FAILED' : 'ALL OK');
process.exit(fails.length ? 1 : 0);
""")
    f = tmp / "check.js"
    f.write_text(js, encoding="utf-8")
    r = subprocess.run(["node", str(f)], capture_output=True, text=True, encoding="utf-8")
    print(r.stdout + r.stderr)
    return r.returncode


if __name__ == "__main__":
    sys.exit(main())
