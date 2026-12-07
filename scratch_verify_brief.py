"""Verify the SHIPPED Market Brief tab by executing the page's own renderBrief() against the
page's own DATA — in-session screenshots do not work on this project, so this is the check that
counts: it proves the real function, with the real payload, produces real HTML."""
import re
import pathlib
import subprocess
import json

HTML = pathlib.Path(__file__).parent / "output" / "jarvis_dashboard.html"
src = HTML.read_text(encoding="utf-8")

# Pull DATA and every helper renderBrief touches, straight out of the shipped page.
data = re.search(r"const DATA = (\{.*?\});\n", src, re.S).group(1)
funcs = []
for name in ("_bn", "_md", "renderBrief"):
    m = re.search(r"\nfunction %s\(.*?\n\}\n" % name, src, re.S)
    assert m, f"{name} missing from shipped page"
    funcs.append(m.group(0))
m = re.search(r"\nfunction escH\([^\n]*\n", src)      # one-line helper the brief's tested card uses
assert m, "escH missing from shipped page"
funcs.append(m.group(0))
for const in ("_QC",):
    m = re.search(r"\nconst %s=\{.*?\};" % const, src, re.S)
    assert m, f"{const} missing"
    funcs.append(m.group(0))

js = f"""
const DATA = {data};
const _EL = {{}};
function $(sel){{ const k=sel.replace('#',''); _EL[k]=_EL[k]||{{innerHTML:''}}; return _EL[k]; }}
{''.join(funcs)}
renderBrief();
const html = _EL['brief-wrap'].innerHTML;
console.log(JSON.stringify({{
  len: html.length,
  has_tape: html.includes('The Tape'),
  has_sectors: html.includes('Sector health'),
  has_bottom: html.includes('The bottom line'),
  // the tab stopped issuing its own "Your move today" on purpose (it disagreed with the Dashboard);
  // it now shows "What this points at" + a pointer to the Dashboard's ranked list
  has_move: html.includes('What this points at'),
  has_tested: html.includes('Tested outside signals'),
  tested_gate_lines: (html.match(/its 200-day line|n\\/a — /g)||[]).length,
  undefineds: (html.match(/undefined/g)||[]).length,
  nans: (html.match(/NaN/g)||[]).length,
  move: (html.match(/font-weight:700;color:var\\(--text\\);margin-bottom:7px">([^<]+)/)||[])[1],
  n_sector_rows: (html.match(/rotation:|LEADING|LAGGING|WEAKENING|IMPROVING/g)||[]).length,
}}));
"""
p = pathlib.Path(__file__).parent / "output" / "_verify_brief.js"
p.write_text(js, encoding="utf-8")
r = subprocess.run(["node", str(p)], capture_output=True, text=True)
if r.returncode:
    print("FAIL:", r.stderr[:2000])
    raise SystemExit(1)
out = json.loads(r.stdout)
print(json.dumps(out, indent=2))
bad = []
if out["undefineds"]:
    bad.append(f"{out['undefineds']} 'undefined' in output")
if out["nans"]:
    bad.append(f"{out['nans']} NaN in output")
for k in ("has_tape", "has_sectors", "has_bottom", "has_move", "has_tested"):
    if not out[k]:
        bad.append(f"missing {k}")
print("\n" + ("FAIL: " + "; ".join(bad) if bad else "PASS — shipped renderBrief produces a complete tab"))
p.unlink()
