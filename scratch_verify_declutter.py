"""Verify the 2026-08-15 declutter pass against the SHIPPED page, not against intent.

Runs the page's OWN javascript (extracted from output/jarvis_dashboard.html) in node against
its OWN embedded DATA, with a DOM stub, then asserts on the HTML each renderer actually
produces. In-session screenshots don't work on this project, so this is the honest check:
if moveToday() throws or silently returns nothing, this fails instead of looking fine.

Checks, in the order the user asked for them:
  1. The SCORE IN USE / "Tested & REJECTED" wall is gone from the page entirely.
  2. There is exactly ONE "what do I do" list, and it is ranked and ordered by consequence.
  3. Idea-list prices equal the latest daily close, not the weekly fundamentals snapshot.
  4. Watchlist tab and the cross-asset block are gone; ^VIX3M staleness survives.
  5. Themes are deduped, age-stamped and collapsed.
  6. Events EPS columns and the null options row are gone.
  7. EXTR reads as a stale setup, not a buy zone.
"""
import json
import pathlib
import re
import subprocess
import sqlite3
import sys

ROOT = pathlib.Path(__file__).parent
HTML = (ROOT / "output" / "jarvis_dashboard.html").read_text(encoding="utf-8")


def _strip_live(html):
    """The page minus comments and minus the DATA payload — i.e. code that actually runs.

    Needed because an explanatory comment saying WHY something was removed contains the very
    token being asserted absent, and a verdict thesis in DATA mentions tickers and headings.
    The DATA blob is cut by LINE, not by a lazy `.*?</script>` regex: DATA is declared near the
    top of the script, so that regex swallowed every function after it and made half these
    'absent from the page' checks pass against an empty string.
    """
    lines = html.splitlines()
    out, in_data = [], False
    for ln in lines:
        if not in_data and re.match(r"\s*const DATA\s*=", ln):
            in_data = True
        if in_data:
            # DATA is emitted as one long line; end when the statement closes.
            if ln.rstrip().endswith(("};", "}")):
                in_data = False
            continue
        out.append(re.sub(r"^\s*//.*$", "", ln))
    live = "\n".join(out)
    return re.sub(r"<!--.*?-->", "", live, flags=re.S)


LIVE = _strip_live(HTML)
assert "function moveToday" in LIVE, "LIVE stripper ate the page code — checks would be vacuous"
# JSON form ("key":) marks the payload; bare DATA.generated_at is legitimate code.
assert '"generated_at":' not in LIVE, "LIVE stripper left the DATA payload in"

fails, checks = [], 0


def ok(cond, label, detail=""):
    global checks
    checks += 1
    print(f"  {'PASS' if cond else 'FAIL'}  {label}")
    if not cond:
        fails.append(f"{label}{(' — ' + detail) if detail else ''}")
        if detail:
            print(f"        {detail}")


# ── 1. the page as shipped ───────────────────────────────────────────────────
print("\n[1] rejected-scoring wall removed")
for token in ("SCORE IN USE", "Tested &amp; REJECTED", "LOW-VOLATILITY", "TREND-CHASING",
              "measured BACKWARDS", "Never validated", "scoreBanner"):
    ok(token not in LIVE, f"{token!r} absent from live page code")

print("\n[4] dead surfaces removed")
for token in ("watch-wrap", "wl-count", "sec-watch", "crossAssetBlock", "CROSS-ASSET",
              "renderWatch", "toggleWatch"):
    ok(token not in LIVE, f"{token!r} absent from live page code")
# id="hold-wrap" precisely — plain "hold-wrap" also matches the Risk tab's riskhold-wrap
ok('id="hold-wrap"' not in LIVE, "duplicate Dashboard holdings table removed")
ok(">Watchlist" not in LIVE and "Watchlist <span" not in LIVE, "'Watchlist' nav entry absent")

# ── payload ──────────────────────────────────────────────────────────────────
raw = re.search(r"const DATA\s*=\s*(\{.*)", HTML, re.S).group(1)
depth = 0
for i, ch in enumerate(raw):
    if ch == "{":
        depth += 1
    elif ch == "}":
        depth -= 1
        if depth == 0:
            raw = raw[:i + 1]
            break
D = json.loads(raw)

print("\n[3] idea-list prices come from daily_prices, not the weekly fundamentals snapshot")
conn = sqlite3.connect(ROOT / "cache" / "jarvis.db")
latest = {t: c for t, c in conn.execute(
    "SELECT ticker, close FROM daily_prices WHERE date=(SELECT MAX(date) FROM daily_prices)")}
fund = {t: p for t, p in conn.execute("SELECT ticker, current_price FROM fundamentals")}
conn.close()
drift = []
for row in D["top_longs"] + D["top_puts"]:
    tk, shown = row["ticker"], row.get("price")
    if tk in latest and shown:
        if abs(shown - latest[tk]) > 0.01:
            drift.append(f"{tk}: page ${shown:,.2f} vs close ${latest[tk]:,.2f}")
ok(not drift, "every idea row shows the latest daily close", "; ".join(drift[:4]))
# and prove it actually CHANGED something — otherwise the check is vacuous
moved = [t for t in ("DAVE", "MU", "CRWV")
         if t in latest and t in fund and fund[t] and abs(latest[t] - fund[t]) > 0.01]
ok(bool(moved), "the two sources genuinely differ (so the check above is not vacuous)",
   f"stale-vs-fresh differs for: {', '.join(moved) or 'nothing'}")

print("\n[5] themes deduped, age-stamped, collapsed")
names = [t["name"] for t in D["themes"]]
norm = ["".join(ch for ch in n.lower() if ch.isalnum()) for n in names]
ok(len(norm) == len(set(norm)), "no duplicate themes", f"{names}")
ok(all("age_days" in t and "stale" in t for t in D["themes"]), "every theme carries an age stamp")
ok(any(t["stale"] for t in D["themes"]), "stale themes are flagged")
ok("<details class=\"themecard\"" in HTML, "themes render collapsed (<details>)")

print("\n[6] dead columns / null rows")
ok(not any(r.get("est") is not None or r.get("act") is not None or r.get("surp") is not None
           for r in D["earnings"]),
   "no earnings row carries EPS data (so the columns must not render)")
opts = D.get("options") or []
ok(all(o.get("qty") is not None for o in opts), "no option row has a null qty",
   json.dumps(opts))
ok(all(o.get("expiry") for o in opts), "every option row has an expiry")
ok(all(not o.get("notional") for o in opts),
   "option cost is left blank rather than guessed at 100x")

print("\n[4b] stale-feed warning kept for feeds that still drive a signal")
st = [f["ticker"] for f in D["sentinel"].get("stale_feeds", [])]
ok("^VIX3M" in st, "core tape feed ^VIX3M still reported stale", f"stale_feeds={st}")
ok(not ({"EEM", "EWJ", "FXY", "JPY=X", "KRE", "^N225", "BTC-USD"} & set(st)),
   "cross-asset dark feeds no longer listed", f"stale_feeds={st}")

# ── 2 & 7. run the page's real render functions ──────────────────────────────
print("\n[2] one ranked action list, rendered by the page's own code")
ALLJS = "\n".join(re.findall(r"<script>(.*?)</script>", HTML, re.S))


def _slice(src, start_pat):
    """One top-level declaration, from its opening line to just before the next top-level one.

    Running the WHOLE page script under node hangs in its boot path (render loop against a stub
    DOM), so this pulls out only the code under test — which also means a hang in unrelated UI
    code can never mask a moveToday() bug. Cutting on column-0 declarations rather than matching
    braces is deliberate: these functions are dense with nested template literals, and a brace
    counter has to model `${}` inside backticks inside `${}` to stay correct. Line boundaries
    hold because build_dashboard.py emits every top-level declaration at column 0.
    """
    lines = src.splitlines()
    start = next((i for i, ln in enumerate(lines) if re.match(start_pat, ln)), None)
    if start is None:
        raise AssertionError(f"could not find {start_pat!r} in the shipped page")
    nxt = re.compile(r"^(?:function\s|const\s|let\s|var\s|//|/\*|window\.|document\.)")
    end = next((j for j in range(start + 1, len(lines)) if nxt.match(lines[j])), len(lines))
    return "\n".join(lines[start:end])


js = "\n".join([
    _slice(ALLJS, r"const DATA\s*="),
    _slice(ALLJS, r"const _LVL_LABEL\s*="),
    _slice(ALLJS, r"const fmt\s*="),
    _slice(ALLJS, r"function moveToday\s*\("),
])
# Stubs go on globalThis, never as `const` — the page declares its own `$`, and a second
# top-level `const $` is a SyntaxError that would look like the page being broken.
harness = r"""
const __el = () => ({ innerHTML:'', textContent:'', value:'', classList:{toggle(){},add(){},
                      remove(){},contains:()=>false}, style:{}, addEventListener(){},
                      appendChild(){}, setAttribute(){}, querySelectorAll:()=>[] });
globalThis.document = { querySelector: __el, querySelectorAll: () => [], getElementById: __el,
                        addEventListener(){}, createElement: __el, body: __el(),
                        documentElement: __el() };
globalThis.localStorage = { getItem: () => null, setItem(){}, removeItem(){} };
globalThis.window = { addEventListener(){}, removeEventListener(){}, devicePixelRatio: 1,
                      matchMedia: () => ({ matches:false, addEventListener(){} }),
                      location:{ href:'' } };
globalThis.requestAnimationFrame = () => 0;
globalThis.getComputedStyle = () => ({ getPropertyValue: () => '' });
__JS__
console.log('@@' + JSON.stringify({ html: moveToday() }));
"""
script = harness.replace("__JS__", js)
tmp = ROOT / "_scratch_declutter.mjs"
tmp.write_text(script, encoding="utf-8")
try:
    res = subprocess.run(["node", str(tmp)], capture_output=True, text=True, timeout=60)
    if res.returncode != 0:
        ok(False, "moveToday() executes without throwing", res.stderr.strip()[:500])
        rendered = ""
    else:
        line = next(ln for ln in res.stdout.splitlines() if ln.startswith("@@"))
        rendered = json.loads(line[2:])["html"]
        ok(True, "moveToday() executes without throwing")
finally:
    tmp.unlink(missing_ok=True)

if rendered:
    ok("WHAT DO I DO NOW" in rendered, "the single ranked list renders")
    ok(LIVE.count("YOUR MOVE TODAY") == 1,
       "'YOUR MOVE TODAY' appears exactly once in live page code",
       f"found {LIVE.count('YOUR MOVE TODAY')}")
    # the ranking itself: owned EXIT/stop lines must precede not-owned "close the call" lines
    body = rendered.split("DO NOW", 1)[-1].split("WATCH NEXT")[0]
    owned = {h["ticker"] for h in D["holdings"]}
    order = [m for m in re.findall(r"<b>(?:\d+\.)?</b>\s*(?:.*?)\b([A-Z]{2,5})\b", body)]
    first_notowned = next((i for i, t in enumerate(order) if t not in owned and t in
                           {a["ticker"] for a in D["level_alerts"]}), None)
    last_owned = max((i for i, t in enumerate(order) if t in owned), default=-1)
    ok(first_notowned is None or last_owned < first_notowned,
       "positions you OWN rank above calls you merely hold on paper",
       f"order={order}")
    ok("Nothing. No position" in rendered or re.search(r"<b>1\.</b>", rendered) is not None,
       "the list is numbered, or honestly says there is nothing to do")

print("\n[7] buy-zone floor")
sys.path.insert(0, str(ROOT))
import monitor as M  # noqa: E402
cases = {"EXTR": (24.41, 31.0, "zone_blown"), "PENG": (63.80, 70.0, "buy_zone"),
         "NBIX": (152.72, 165.0, "buy_zone"), "MRVL": (222.02, 225.0, "buy_zone")}
for tk, (close, bb, want) in cases.items():
    got = (M._evaluate("WATCH", None, None, bb, close) or {}).get("event")
    ok(got == want, f"{tk} {((close - bb) / bb * 100):+.0f}% vs buy level -> {want}", f"got {got}")

print(f"\n{'=' * 66}")
print(f"{checks - len(fails)}/{checks} checks passed")
if fails:
    print("\nFAILURES:")
    for f in fails:
        print("  - " + f)
sys.exit(1 if fails else 0)
