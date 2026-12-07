"""Verify the Build tab's new bloc block renders — the shipped page's own blocBlock() against its
own DATA.model_track. Same function and input the browser gets (in-session screenshots don't work
on this project, so DOM/JS checks are the house rule)."""
import pathlib
import re
import subprocess

ROOT = pathlib.Path(__file__).resolve().parent
html = (ROOT / "output" / "jarvis_dashboard.html").read_text(encoding="utf-8")
data = re.search(r"const DATA\s*=\s*(\{.*?\});\s*\n", html, re.S).group(1)
# blocBlock plus the small helpers it calls (cls/pct/fmt are arrow consts, not functions)
fns = re.search(r"function blocBlock\(.*?\n(?=function )", html, re.S).group(0)
for name in ("fmt", "pct", "cls"):
    m = re.search(rf"^const {name} = .*$", html, re.M)
    fns = m.group(0) + "\n" + fns
fns = "function openModal(){}\n" + fns          # onclick handler referenced in the markup only

checker = r"""
const mt = DATA.model_track;
if (!mt) { console.log("FAIL: no model_track in DATA"); process.exit(1); }
console.log("[INFO] concentration present: " + !!mt.concentration);
const h = blocBlock(mt);
if (!h) { console.log("FAIL: blocBlock rendered empty"); process.exit(1); }
const txt = h.replace(/<[^>]+>/g, ' ').replace(/&larr;/g, '<-').replace(/\s+/g, ' ').trim();
const c = mt.concentration;
let ok = true;
// Book-agnostic: assert against whatever is CURRENTLY frozen, never against one historical
// snapshot's tickers (an earlier version hardcoded SITM/Semiconductors and started failing the
// moment the book was rebuilt -- a stale test that looks like a real regression).
const top = (c && c.blocs && c.blocs[0]) || {};
const need = [
  ["states the bet count",            /independent bet\(s\)/],
  ["shows effective bets",            /effective bets/],
  ["explains what a bloc IS",         /move together are one bet/],
  ["labels the top bloc",             new RegExp(top.label ? top.label.slice(0, 18).replace(/[.*+?^${}()|[\]\\]/g, '\\$&') : 'nope')],
  ["lists its member tickers",        new RegExp((top.tickers || ['nope']).join('|'))],
  ["has a Contrib column",            /Contrib/],
  ["gives a verdict",                 /OVER CAP|PASS/],
  ["grouping method disclosed",       /grouped by/],
];
for (const [name, re_] of need) {
  const hit = re_.test(txt);
  if (!hit) ok = false;
  console.log((hit ? "[PASS] " : "[FAIL] ") + name);
}
// the over-cap case must be called out as ONE BET, not left for the reader to infer
if (c && !c.ok) {
  const called = /ONE BET/.test(txt) && /one bet, not/.test(txt);
  if (!called) ok = false;
  console.log((called ? "[PASS] " : "[FAIL] ") + "over-cap bloc is named as ONE BET");
}
// Contribution must be a real number or an honest dash. A book frozen TODAY legitimately shows
// +0.00% everywhere (entry == last close), so only flag exact zeros once it has actually aged.
const zeros = (c ? c.blocs : []).filter(b => b.contrib === 0).length;
const aged = (mt.hist || []).length > 1;
if (zeros && aged) { ok = false; console.log("[FAIL] " + zeros + " bloc(s) report exactly 0 contribution on an aged book"); }
else { console.log("[PASS] contributions consistent with book age (" + (mt.hist || []).length + " NAV point(s), " + zeros + " zeros)"); }
console.log("");
console.log("--- rendered ---");
console.log(txt);
process.exit(ok ? 0 : 1);
"""

tmp = ROOT / "_verify_bloc.mjs"
tmp.write_text(f"const DATA = {data};\n{fns}\n{checker}", encoding="utf-8")
try:
    r = subprocess.run(["node", str(tmp)], capture_output=True, text=True)
    print(r.stdout or r.stderr)
finally:
    tmp.unlink(missing_ok=True)
raise SystemExit(r.returncode)
