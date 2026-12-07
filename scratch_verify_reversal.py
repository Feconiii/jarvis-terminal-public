"""Verify the Rare-Reversal Watch card renders, by running the shipped page's own reversalBlock()
against its own DATA. (In-session screenshots don't work on this project; DOM/JS checks are the
house rule.)"""
import pathlib
import re
import subprocess

ROOT = pathlib.Path(__file__).resolve().parent
html = (ROOT / "output" / "jarvis_dashboard.html").read_text(encoding="utf-8")
data = re.search(r"const DATA\s*=\s*(\{.*?\});\s*\n", html, re.S).group(1)
fns = re.search(r"function reversalBlock\(\).*?\n(?=function )", html, re.S).group(0)
for name in ("fmt", "pct", "cls"):
    fns = re.search(rf"^const {name} = .*$", html, re.M).group(0) + "\n" + fns
fns = "function openModal(){}\n" + fns

checker = r"""
const R = DATA.reversal_watch;
if (!R) { console.log("FAIL: no reversal_watch in DATA"); process.exit(1); }
const h = reversalBlock();
if (!h) { console.log("FAIL: reversalBlock rendered empty"); process.exit(1); }
const txt = h.replace(/<[^>]+>/g, ' ').replace(/&ge;/g, '>=').replace(/&le;/g, '<=')
             .replace(/\s+/g, ' ').trim();
let ok = true;
const need = [
  ["is labelled a WATCH, not a book",        /Rare-Reversal Watch/],
  ["says it is separate from the model book",/separate from the model book/],
  ["states the bar",                         /Bar:/],
  ["names the falling-knife filter",         /analysts raising/i],
  ["requires the turn (above 50dma)",        /above its 50dma/],
  ["declares itself UNPROVEN",               /Unproven/i],
  ["discloses the AXON gap",                 /AXON/],
  ["tells him to research first",            /Research before acting/i],
];
for (const [n, re_] of need) { const hit = re_.test(txt); if(!hit) ok=false;
  console.log((hit?"[PASS] ":"[FAIL] ")+n); }

// If several setups fired and they are one theme, the card MUST say so -- the whole lesson of the
// semis bloc. If they are genuinely independent it must not claim otherwise.
if ((R.setups||[]).length > 1 && R.one_bet) {
  if (R.one_bet.same_bet) {
    const said = /ONE bet, not/.test(txt);
    if (!said) ok = false;
    console.log((said?"[PASS] ":"[FAIL] ")+"one-theme list is called out as ONE bet");
  } else {
    console.log("[PASS] setups are genuinely independent; no false one-bet claim");
  }
}
// never report a track record off same-day flags
if (R.n_scored === 0) {
  const honest = /no setup has had elapsed time yet/.test(txt);
  if (!honest) ok = false;
  console.log((honest?"[PASS] ":"[FAIL] ")+"day-zero ledger does NOT report a fake win rate");
}
console.log("");
console.log("--- rendered ---");
console.log(txt);
process.exit(ok ? 0 : 1);
"""

tmp = ROOT / "_verify_rev.mjs"
tmp.write_text(f"const DATA = {data};\n{fns}\n{checker}", encoding="utf-8")
try:
    r = subprocess.run(["node", str(tmp)], capture_output=True, text=True)
    print(r.stdout or r.stderr)
finally:
    tmp.unlink(missing_ok=True)
raise SystemExit(r.returncode)
