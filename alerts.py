"""
alerts.py — push notifications to the owner's phone when the regime turns (or credit cracks).

Channel: ntfy.sh — free, open-source, no signup, no API key. The owner installs the "ntfy"
app, subscribes to his private topic, and the terminal POSTs to https://ntfy.sh/<topic>
→ instant phone push. Topic acts like a password (anyone who knows it can read), so it's
a random unguessable string stored in cache/alerts.json.

Fires (de-duped, only on CHANGE) from the daily refresh:
  • regime DOWNGRADE / upgrade (label band change)  — the rotate-to-cash signal
  • high-yield credit spreads WIDENING               — the earliest crash tell

Setup:  python alerts.py setup            (generate a topic)
        python alerts.py test             (send a test push)
        python alerts.py status
"""
import sys
import json
import logging
from pathlib import Path

ROOT = Path(__file__).parent
CFG = ROOT / "cache" / "alerts.json"
log = logging.getLogger(__name__)

ORDER = ["RISK-OFF", "DEFENSIVE", "NEUTRAL", "CONSTRUCTIVE", "AGGRESSIVE"]


def _load():
    try:
        return json.loads(CFG.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save(cfg):
    CFG.parent.mkdir(parents=True, exist_ok=True)
    CFG.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


def notify(title, message, priority="default", tags="", topic=None):
    """Push one notification. priority: max|high|default|low|min. tags: emoji shortcodes."""
    topic = topic or _load().get("ntfy_topic")
    if not topic:
        log.debug("notify: no topic configured")
        return False
    try:
        import requests
        # HTTP headers must be latin-1/ASCII — strip any emoji from Title (use Tags for emoji,
        # which ntfy renders); the message BODY is UTF-8 and can carry anything.
        safe_title = title.encode("ascii", "ignore").decode().strip() or "Jarvis Terminal"
        r = requests.post(f"https://ntfy.sh/{topic}", data=message.encode("utf-8"),
                          headers={"Title": safe_title, "Priority": priority, "Tags": tags}, timeout=10)
        return r.status_code == 200
    except Exception as e:
        log.debug("notify: %s", e)
        return False


def check_and_alert(regime):
    """Compare today's regime to the last alerted state; push on a band change or credit
    widening. De-duped via cache/alerts.json so it never spams the same event twice."""
    cfg = _load()
    if not cfg.get("ntfy_topic") or not regime.get("ok"):
        return []
    sent = []
    cur = regime["label"]
    last = cfg.get("last_label")
    if last and last != cur and cur in ORDER and last in ORDER:
        down = ORDER.index(cur) < ORDER.index(last)
        arrow = "DOWNGRADE" if down else "upgrade"
        watch = (regime.get("weakest") or [{}])[0].get("note", "")
        if notify(f"Regime {arrow}: {last} -> {cur}",
                  f"Score {regime['score']}/100 · lean {regime['equity_pct']}% long / "
                  f"{regime['cash_pct']}% cash. Watch: {watch}.",
                  priority="high" if down else "default",
                  tags="rotating_light" if down else "chart_with_upwards_trend"):
            sent.append(f"regime {last}->{cur}")
    # credit is the earliest crash tell — alert when it starts widening
    ci = (regime.get("indicators") or {}).get("credit", {})
    note = ci.get("note", "")
    if ci and ("widening" in note or ci.get("score", 100) < 45) and cfg.get("last_credit_note") != note:
        if notify("Credit spreads widening",
                  f"{note} ({ci.get('detail','')}). Credit cracks tend to lead equity selloffs — watch the regime.",
                  priority="high", tags="chart_with_downwards_trend"):
            sent.append("credit widening")
        cfg["last_credit_note"] = note
    cfg["last_label"] = cur
    _save(cfg)
    return sent


def _cli():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    cfg = _load()
    if cmd == "setup":
        topic = sys.argv[2] if len(sys.argv) > 2 else "jarvis-" + __import__("secrets").token_hex(5)
        cfg["ntfy_topic"] = topic
        _save(cfg)
        print(f"Topic set: {topic}")
        print("On your phone: install the free 'ntfy' app → Subscribe → enter this exact topic.")
        print("Then run:  python alerts.py test")
    elif cmd == "test":
        ok = notify("Jarvis Terminal connected",
                    "Alerts are live. You'll get a push when the market regime turns or credit starts widening.",
                    priority="default", tags="white_check_mark")
        print("Sent — check your phone." if ok else "No topic set. Run: python alerts.py setup")
    else:
        t = cfg.get("ntfy_topic")
        print(f"ntfy topic: {t or '(not set — run: python alerts.py setup)'}")
        print(f"last regime alerted: {cfg.get('last_label', '—')}")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    _cli()
