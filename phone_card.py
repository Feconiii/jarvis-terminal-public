"""phone_card.py — the terminal as ONE phone-sized page, built from the scrubbed snapshot.

    python phone_card.py            # writes output/jarvis_phone.html (and prints the path)
    python phone_card.py --stdout   # print the HTML instead

Where it runs: on the laptop it builds the same scrubbed snapshot publish_terminal.py ships (so what
he sees on the phone is exactly what left the laptop — no dollars); in a phone cloud session it reads
the published snapshot through jarvis_view. The /jarvis-phone skill then publishes the file as a
PRIVATE Claude Artifact he opens in the Claude app.

Design rules (the dashboard's, kept): missing = "n/a", never a default; every section states its
as-of date; the freshness bar is computed AT VIEW TIME from generated_utc (amber after 18h, red after
40h) so a stale page can never look fresh; no external resources at all (renders on cellular with
nothing to fetch); one column, tables scroll inside their card, the page never pans sideways.
"""
from __future__ import annotations

import argparse
import html
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "output" / "jarvis_phone.html"
FRAG = ROOT / "output" / "jarvis_phone_artifact.html"

CSS = """
:root{--bg:#05080d;--panel:#0a0e15;--panel2:#0f1521;--border:#1b2535;--accent:#34d2e8;--green:#22e0a1;--red:#ff5470;--amber:#f7b733;--text:#cdd6e2;--muted:#7a8799;--mono:ui-monospace,Menlo,Consolas,monospace}
*{box-sizing:border-box}html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--text);font:15px/1.45 -apple-system,"Segoe UI",Roboto,sans-serif;padding:0 0 40px}
.wrap{max-width:640px;margin:0 auto;padding:0 12px}
h1{font-size:18px;letter-spacing:2px;text-transform:uppercase;margin:16px 0 4px}
.sub{color:var(--muted);font-size:12px;margin-bottom:10px}
.fresh{border-radius:6px;padding:10px 12px;font-size:13px;margin:10px 0;border:1px solid var(--border);background:var(--panel2)}
.fresh.ok{border-color:rgba(34,224,161,.4)}.fresh.warn{border-color:var(--amber);color:var(--amber)}.fresh.bad{border-color:var(--red);color:var(--red);font-weight:600}
.card{background:var(--panel);border:1px solid var(--border);border-radius:6px;margin:12px 0;overflow:hidden}
.card h2{margin:0;padding:10px 12px;font-size:12px;letter-spacing:1px;text-transform:uppercase;border-bottom:1px solid var(--border);border-left:3px solid var(--accent);background:linear-gradient(180deg,rgba(52,210,232,.06),transparent);display:flex;justify-content:space-between;gap:8px}
.card h2 small{color:var(--muted);font-weight:400;letter-spacing:0;text-transform:none;font-size:11px}
.body{padding:10px 12px}
.move{font-size:16px;font-weight:600;line-height:1.4}
.veto{color:var(--red);font-weight:700}
ul{margin:6px 0 0;padding-left:18px}li{margin:4px 0}
.scroll{overflow-x:auto;-webkit-overflow-scrolling:touch}
table{border-collapse:collapse;width:100%;font-size:13px;min-width:100%}
th{color:var(--muted);font-weight:600;font-size:10px;text-transform:uppercase;letter-spacing:.6px;text-align:right;padding:6px 8px;border-bottom:1px solid var(--border);white-space:nowrap;background:#0c1119}
td{padding:7px 8px;text-align:right;border-bottom:1px solid rgba(27,37,53,.6);white-space:nowrap;font-family:var(--mono);font-size:12.5px}
th:first-child,td:first-child{text-align:left;position:sticky;left:0;background:var(--panel);font-family:inherit;font-weight:600}
.up{color:var(--green)}.down{color:var(--red)}.mut{color:var(--muted)}
.tag{display:inline-block;padding:1px 6px;border-radius:3px;font-size:10.5px;font-weight:700;letter-spacing:.4px;font-family:var(--mono)}
.BUY,.HOLD,.COMPOUND{background:rgba(34,224,161,.14);color:var(--green)}.EXIT,.SHORT{background:rgba(255,84,112,.14);color:var(--red)}.WATCH{background:rgba(247,183,51,.14);color:var(--amber)}.AVOID{background:var(--panel2);color:var(--muted)}
.grade{display:inline-block;min-width:34px;text-align:center;padding:1px 5px;border-radius:3px;font-weight:700}
.kv{display:grid;grid-template-columns:1fr 1fr;gap:6px 12px;font-size:13px}.kv b{font-family:var(--mono);font-weight:600}
.alert{border-left:3px solid var(--red);padding:8px 10px;margin:8px 0;background:rgba(255,84,112,.06);border-radius:0 4px 4px 0;font-size:13px}
.alert.hit{border-left-color:var(--green);background:rgba(34,224,161,.06)}
.note{color:var(--muted);font-size:12px;margin-top:8px}
.foot{color:var(--muted);font-size:11.5px;margin-top:20px;line-height:1.6}
"""


def esc(x) -> str:
    """HTML-escape, and drop the publisher's redaction marker: "EXIT ALM ($[on laptop])" reads as
    "EXIT ALM" on the phone — the dollars are simply absent, which is the point."""
    s = "" if x is None else str(x)
    s = s.replace(" ($[on laptop])", "").replace("($[on laptop])", "").replace("$[on laptop]", "").replace("  ", " ")
    return html.escape(s)


def num(x, d=1, suffix="", none="n/a"):
    try:
        if x is None:
            return none
        return f"{float(x):,.{d}f}{suffix}"
    except Exception:
        return none


def pct(x, d=1, signed=True):
    if x is None:
        return '<span class="mut">n/a</span>'
    try:
        v = float(x)
    except Exception:
        return esc(x)
    cls = "up" if v > 0 else ("down" if v < 0 else "mut")
    return f'<span class="{cls}">{"+" if signed and v > 0 else ""}{v:.{d}f}%</span>'


def grade(g):
    if g is None:
        return '<span class="mut">n/a</span>'
    v = float(g)
    col = "#22e0a1" if v >= 60 else ("#f7b733" if v >= 48 else "#ff5470")
    return f'<span class="grade" style="background:{col}22;color:{col}">{v:.0f}</span>'


def tag(call):
    if not call:
        return '<span class="mut">—</span>'
    return f'<span class="tag {esc(call)}">{esc(call)}</span>'


def section(title, body_html, small=""):
    return f'<div class="card"><h2>{esc(title)}<small>{esc(small)}</small></h2>{body_html}</div>'


def table(cols, rows):
    """cols: [(header, key_or_fn)] ; rows: dicts. fn(row) -> html."""
    th = "".join(f"<th>{esc(h)}</th>" for h, _ in cols)
    trs = []
    for r in rows:
        tds = []
        for _, k in cols:
            v = k(r) if callable(k) else esc(r.get(k))
            tds.append(f"<td>{v}</td>")
        trs.append("<tr>" + "".join(tds) + "</tr>")
    if not trs:
        return '<div class="body mut">nothing to show</div>'
    return f'<div class="scroll"><table><thead><tr>{th}</tr></thead><tbody>{"".join(trs)}</tbody></table></div>'


def render(s: dict) -> str:
    gen = s.get("generated_utc") or ""
    calls = s.get("verdicts") or {}
    book = s.get("book") or []
    actions = s.get("actions") or {}
    regime = s.get("regime") or {}
    sen = s.get("sentinel") or {}
    wn = sen.get("whatnow") or {} if isinstance(sen, dict) else {}
    brief = (s.get("brief") or {}).get("bottom_line") or {}
    alerts = s.get("level_alerts") or []
    held = set(s.get("held_tickers") or [])
    receipts = s.get("phone_receipts") or []

    # ── your move ─────────────────────────────────────────────────────────
    parts = []
    if actions.get("sentinel_veto"):
        parts.append(f'<div class="veto">TACTICAL VETO — Sentinel state {esc(actions["sentinel_veto"])}: no new buys until it clears.</div>')
    if brief.get("move"):
        parts.append(f'<div class="move">{esc(brief["move"])}</div>')
        if brief.get("move_why"):
            parts.append(f'<div class="note">{esc(brief["move_why"])}</div>')
    elif wn.get("headline"):
        parts.append(f'<div class="move">{esc(wn["headline"])}</div>')
    if wn.get("do"):
        parts.append("<ul>" + "".join(f"<li>{esc(x)}</li>" for x in wn["do"][:6]) + "</ul>")
    if actions.get("funds"):
        parts.append(f'<div class="note">Open EXIT calls not yet executed (they fund anything new): <b>{esc(", ".join(actions["funds"]))}</b></div>')
    buys = actions.get("buys") or []
    if buys:
        parts.append('<div class="note" style="margin-top:10px">Vetted BUY actions (size = conviction, as % of book):</div>')
        parts.append(table([("Name", lambda r: f'<b>{esc(r.get("ticker"))}</b> <span class="mut">{esc((r.get("conviction") or "").upper())}</span>'),
                            ("Size", lambda r: num(r.get("weight_pct"), 1, "%")),
                            ("Price", lambda r: num(r.get("price"), 2)),
                            ("Entry ≤", lambda r: num(r.get("entry_lo"), 2)),
                            ("Stop", lambda r: num(r.get("invalid"), 2) + (f' <span class="mut">({num(r.get("invalid_pct"), 0)}%)</span>' if r.get("invalid_pct") is not None else "")),
                            ("Target", lambda r: num(r.get("target"), 2)),
                            ("Upside", lambda r: pct(r.get("upside")))], buys))
    tr = actions.get("track") or {}
    if tr:
        parts.append(f'<div class="note">Track record: <b>{tr.get("working")}/{tr.get("total")}</b> calls working · '
                     f'<b>{tr.get("beating")}/{tr.get("beating_total")}</b> beating SPY · median hold {tr.get("median_days")} days</div>')
    er = (actions.get("earnings_risk") or {}).get("meta") or {}
    if er:
        parts.append(f'<div class="note">Earnings in the next {er.get("horizon_days")} days: {er.get("n_held")} held name(s), '
                     f'{num(er.get("pct_at_risk"), 1, "%")} of the book' + (f' · date unknown for {esc(", ".join(er.get("unknown_date") or []))}' if er.get("unknown_date") else "") + "</div>")
    your_move = section("Your move today", f'<div class="body">{"".join(parts) or "<span class=mut>nothing — no line of yours was crossed and no vetted buy has room</span>"}</div>',
                        f"as of {s.get('prices_as_of') or 'n/a'}")

    # ── lines crossed ──────────────────────────────────────────────────────
    al = []
    for a in alerts:
        cls = "alert hit" if a.get("event") in ("target_hit", "buy_zone") else "alert"
        al.append(f'<div class="{cls}"><b>{esc(a.get("title"))}</b> — level {num(a.get("level"), 2)}, close {num(a.get("close"), 2)} ({pct(a.get("pct"))}) on {esc(a.get("date"))}. Thesis check, not an auto-sell.</div>')
    lines = section("Lines you set that were crossed", f'<div class="body">{"".join(al) or "<span class=mut>none</span>"}</div>', f"{len(alerts)} open")

    # ── regime + sentinel ──────────────────────────────────────────────────
    rg = ""
    if regime.get("label"):
        rg += (f'<div class="kv"><span>Regime</span><b>{esc(regime.get("label"))} ({num(regime.get("score"), 0)}/100)</b>'
               f'<span>Lean</span><b>{num(regime.get("equity_pct"), 0)}% long / {num(regime.get("cash_pct"), 0)}% cash</b>'
               f'<span>In regime</span><b>{regime.get("duration_days")} day(s)</b>'
               f'<span>Cycle</span><b>{esc((regime.get("cycle") or {}).get("phase") or "n/a")}</b></div>')
        if regime.get("bottom_line"):
            rg += f'<div class="note">{esc(regime["bottom_line"])}</div>'
    else:
        rg += '<div class="mut">regime model did not run on the laptop — no read</div>'
    if isinstance(sen, dict) and sen.get("state"):
        rg += (f'<div class="kv" style="margin-top:10px"><span>Sentinel (droplet)</span><b>{esc(sen.get("state"))}</b>'
               f'<span>Tactical / fragility</span><b>{num(sen.get("tactical"), 0)} / {num(sen.get("fragility"), 0)}</b></div>'
               f'<div class="note">Sentinel read as of {esc(sen.get("asof"))} (baked at the laptop\'s build; the phone session reads the live one).</div>')
    macro = section("Macro & tactical", f'<div class="body">{rg}</div>', f"scored {s.get('scored_date') or 'n/a'}")

    # ── book ───────────────────────────────────────────────────────────────
    def stop_dist(r):
        v = calls.get(r.get("ticker")) or {}
        st, px = v.get("stop"), r.get("price")
        if st is None or not px:
            return '<span class="mut">n/a</span>'
        return pct((px - st) / st * 100)
    bk = table([("Name", lambda r: f'<b>{esc(r.get("ticker"))}</b><br><span class="mut" style="font-size:10px">{esc((r.get("sector") or "")[:18])}</span>'),
                ("Wt", lambda r: num(r.get("weight_pct"), 1, "%")),
                ("Grade", lambda r: grade(r.get("grade")) if not r.get("is_fund") else '<span class="mut">fund</span>'),
                ("Call", lambda r: tag((calls.get(r.get("ticker")) or {}).get("call"))),
                ("Price", lambda r: num(r.get("price"), 2)),
                ("Day", lambda r: pct(r.get("day_change_pct"))),
                ("Stop", lambda r: num((calls.get(r.get("ticker")) or {}).get("stop"), 2)),
                ("To stop", stop_dist),
                ("Target", lambda r: num((calls.get(r.get("ticker")) or {}).get("target"), 2))], book)
    bookcard = section("My book (weights)", bk + f'<div class="body note">{len(book)} positions · synced {esc(s.get("book_synced_at") or "n/a")} · dollars never leave the laptop — open Robinhood for sizes.</div>',
                       f"synced {s.get('book_synced_at') or 'n/a'}")

    # ── calls scorecard ────────────────────────────────────────────────────
    cl = [v for v in calls.values() if isinstance(v, dict) and v.get("call") not in (None, "AVOID")]
    cl.sort(key=lambda v: (v.get("date") or ""), reverse=True)
    sc = table([("Name", lambda r: f'<b>{esc(r.get("ticker"))}</b>{"<span class=mut> ·held</span>" if r.get("ticker") in held else ""}'),
                ("Call", lambda r: tag(r.get("call")) + f' <span class="mut">{esc((r.get("conviction") or "")[:1].upper())}</span>'),
                ("Since", lambda r: esc(r.get("date"))),
                ("At", lambda r: num(r.get("price_at_call"), 2)),
                ("Now", lambda r: num(r.get("price"), 2)),
                ("Ret", lambda r: pct(r.get("since"))),
                ("vs SPY", lambda r: pct(r.get("alpha"))),
                ("Stop", lambda r: num(r.get("stop"), 2)),
                ("Target", lambda r: num(r.get("target") if r.get("target") is not None else r.get("buy_below"), 2))], cl)
    callcard = section("Jarvis calls", sc, f"{len(cl)} open")

    # ── earnings next 14d ──────────────────────────────────────────────────
    ev = [e for e in (s.get("earnings") or []) if e.get("ticker")][:20]
    evh = table([("Name", lambda r: f'<b>{esc(r.get("ticker"))}</b>{"<span class=mut> ·held</span>" if r.get("owned") else ""}'),
                 ("Date", "date"), ("Grade", lambda r: grade(r.get("grade"))),
                 ("Call", lambda r: tag((calls.get(r.get("ticker")) or {}).get("call")))], ev)
    macro_ev = [e for e in (s.get("earnings") or []) if not e.get("ticker")][:6]
    if macro_ev:
        evh += '<div class="body note">Macro: ' + " · ".join(f'{esc(e.get("date"))} {esc(e.get("name") or e.get("kind"))}' for e in macro_ev) + "</div>"
    evcard = section("Earnings & events, next 14 days", evh)

    # ── brief bottom line ──────────────────────────────────────────────────
    def bl(items):
        return "<ul>" + "".join(f"<li>{esc(x).replace('**', '')}</li>" for x in (items or [])[:6]) + "</ul>" if items else '<span class="mut">n/a</span>'
    bb = ""
    if brief:
        bb = (f'<div class="body"><b>What\'s good</b>{bl(brief.get("good"))}<b>What\'s bad</b>{bl(brief.get("bad"))}'
              f'<b>What this means for you</b> <span class="mut">(arithmetic, not forecast)</span>{bl(brief.get("means"))}</div>')
    else:
        bb = '<div class="body mut">no brief for this refresh — market_brief.py failed at build time; nothing is hidden</div>'
    briefcard = section("Market brief — bottom line", bb, f"as of {(s.get('brief') or {}).get('as_of') or 'n/a'}")

    # ── top longs ──────────────────────────────────────────────────────────
    tl = table([("Name", lambda r: f'<b>{esc(r.get("ticker"))}</b>{"<span class=mut> ·held</span>" if r.get("ticker") in held else ""}<br><span class="mut" style="font-size:10px">{esc((r.get("name") or "")[:22])}</span>'),
                ("Grade", lambda r: grade(r.get("grade"))), ("Mom", lambda r: num(r.get("mom"), 0)),
                ("Call", lambda r: tag(r.get("call"))), ("Price", lambda r: num(r.get("price"), 2))], (s.get("top_longs") or [])[:12])
    tlcard = section("Top graded longs", tl + '<div class="body note">A grade is a screen, never a call — UNVETTED names need research first (/jarvis-longs).</div>', "screen, not calls")

    # ── phone receipts + feeds ─────────────────────────────────────────────
    rc = ""
    if receipts:
        rc = "<ul>" + "".join(f'<li><b>{esc(r.get("ticker") or r.get("kind"))} {esc(r.get("call") or "")}</b> — {esc(r.get("result"))} {esc(str(r.get("at"))[:10])}'
                              + (f': {esc(r.get("detail"))}' if r.get("result") == "refused" else "") + "</li>" for r in receipts[-8:][::-1]) + "</ul>"
    feeds = s.get("feeds") or []
    fd = " · ".join(f'{esc(f.get("feed"))} <b class="{"up" if f.get("status") == "OK" else "down"}">{esc(f.get("status"))}</b>' for f in feeds)
    foot = (f'<div class="foot">{("Calls you queued from the phone: " + rc) if rc else ""}'
            f'Feeds: {fd or "n/a"}<br>Snapshot {esc(gen)} · prices {esc(s.get("prices_as_of"))} · scored {esc(s.get("scored_date"))} · code {esc(s.get("code_sha"))}<br>'
            f'This page is the laptop\'s last refresh, scrubbed: weights and levels, no dollar figures. It is not live. Nothing here is an order.</div>')

    fresh_js = f"""
(function(){{var g=new Date("{esc(gen)}");var el=document.getElementById('fresh');if(!(g instanceof Date)||isNaN(g)){{el.textContent='Snapshot time unknown';el.className='fresh bad';return;}}
var h=(Date.now()-g.getTime())/36e5;var t=h<1?Math.round(h*60)+' min':(h<48?h.toFixed(1)+' h':(h/24).toFixed(1)+' days');
el.textContent='Host published this '+t+' ago · prices as of {esc(s.get("prices_as_of") or "n/a")}'+(h>=40?' — STALE: do not act on these numbers':(h>=18?' — getting old':''));
el.className='fresh '+(h>=40?'bad':(h>=18?'warn':'ok'));}})();"""

    inner = (f'<title>Jarvis Phone</title><style>{CSS}</style><div class="wrap">'
             f'<h1>Jarvis · phone</h1><div class="sub">{len(book)} positions · {len(cl)} open calls · {len(alerts)} line(s) crossed</div>'
             f'<div id="fresh" class="fresh">…</div>'
             f'{your_move}{lines}{macro}{bookcard}{callcard}{evcard}{briefcard}{tlcard}{foot}'
             f'</div><script>{fresh_js}</script>')
    return inner


# The head that makes the served page an APP rather than a web page (2026-09-07): standalone
# home-screen launch, a status bar tinted to the terminal's own black instead of Safari's white,
# and no white rubber-band when the scroll runs past the end. The ARTIFACT copy never sees this —
# it is a fragment, and claude.ai writes its own head.
APP_HEAD = (
    '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">'
    '<meta name="apple-mobile-web-app-capable" content="yes">'
    '<meta name="mobile-web-app-capable" content="yes">'
    '<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">'
    '<meta name="apple-mobile-web-app-title" content="Jarvis">'
    '<meta name="theme-color" content="#05080d">'
    '<meta name="theme-color" media="(prefers-color-scheme: light)" content="#05080d">'
    '<meta name="theme-color" media="(prefers-color-scheme: dark)" content="#05080d">'
    '<meta name="format-detection" content="telephone=no">'
    '<link rel="apple-touch-icon" href="/apple-touch-icon.png">'
    '<link rel="manifest" href="/manifest-phone.webmanifest">'
    '<style>html{background:#05080d;overscroll-behavior:none}'
    'body{background:#05080d;overscroll-behavior-y:none;'
    'padding-top:env(safe-area-inset-top);padding-bottom:calc(40px + env(safe-area-inset-bottom))}</style>'
)


def full_document(fragment: str) -> str:
    return ('<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
            + APP_HEAD + '</head><body>'
            + fragment + '</body></html>')


def load_snapshot() -> dict:
    sys.path.insert(0, str(ROOT))
    if (ROOT / "cache" / "jarvis.db").exists():
        import publish_terminal as P
        return P.build()                      # scrubbed + asserted, exactly what leaves the laptop
    import jarvis_view as JV
    snap, prov = JV.snapshot()
    if not snap:
        raise SystemExit(f"NO TERMINAL DATA — {prov}")
    return snap


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stdout", action="store_true")
    ap.add_argument("--snapshot", help="render from this JSON file instead (verifier)")
    a = ap.parse_args(argv)
    snap = json.loads(Path(a.snapshot).read_text(encoding="utf-8")) if a.snapshot else load_snapshot()
    page = render(snap)
    import re
    if re.search(r"\$\s?\d", page):
        raise SystemExit("REFUSED: a dollar figure reached the phone page")
    if a.stdout:
        sys.stdout.write(full_document(page))
        return 0
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(full_document(page), encoding="utf-8")            # a complete page (open it anywhere)
    FRAG.write_text(page, encoding="utf-8")                           # what the Artifact tool wants (it adds the shell)
    print(f"phone page written: {OUT} ({len(page) // 1024} KB) · artifact fragment: {FRAG.name} · "
          f"snapshot {snap.get('generated_utc')} · prices {snap.get('prices_as_of')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
