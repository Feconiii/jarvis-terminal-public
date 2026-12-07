"""An alert is marked SENT only after the push actually went out (2026-11-13 review, M3).

Before: the brief relay saved the brief's hash, and the action / earnings / profit-protect checks
stamped their de-dup files, BEFORE knowing whether ntfy accepted the push. One failed push (ntfy
down, network blip) silenced that alert for good: the next cycle saw it as "already sent".
Now a failed push leaves the alert un-stamped, so the next cycle tries again; a delivered one
still fires exactly once. No network: send_system is faked.
Run:  python tests/test_alert_delivery.py"""
import json
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("PYTHONUTF8", "1")

from sentinel import alert as A  # noqa: E402
from sentinel import db as DB  # noqa: E402
from sentinel import earnings_watch as EW  # noqa: E402
from sentinel import relay as R  # noqa: E402


class Push:
    """Fake send_system: records every attempt, delivers only while `up` is True."""
    def __init__(self, up):
        self.up, self.sent = up, []

    def __call__(self, conn, cfg, title, body, prio="default", tag=""):
        self.sent.append(title)
        return self.up


class Patch:
    def __init__(self):
        self.undo = []

    def set(self, obj, name, val):
        self.undo.append((obj, name, getattr(obj, name)))
        setattr(obj, name, val)

    def restore(self):
        for obj, name, val in reversed(self.undo):
            setattr(obj, name, val)


def _cfg(td):
    return {"runtime_dir": td, "alerts": {"enabled": True, "ntfy_topic": "test-topic"}}


PLAN = {"ranked": [{"ticker": "AAA", "tier": 2, "value": 1000.0, "stop": 80.0}]}


def test_action_alert_retries_after_a_failed_push():
    p = Patch()
    try:
        with tempfile.TemporaryDirectory() as td:
            push = Push(up=False)
            p.set(A, "send_system", push)
            A.check_actions(None, _cfg(td), PLAN, book_fresh=True)
            push.up = True
            A.check_actions(None, _cfg(td), PLAN, book_fresh=True)    # retried, delivered
            A.check_actions(None, _cfg(td), PLAN, book_fresh=True)    # now silent
            assert len(push.sent) == 2, push.sent
    finally:
        p.restore()


def test_alerts_switched_off_stay_quiet():
    """With alerts off nothing was meant to go out: no 'push FAILED' line every cycle."""
    p = Patch()
    try:
        with tempfile.TemporaryDirectory() as td:
            p.set(A, "send_system", Push(up=False))
            cfg = {"runtime_dir": td, "alerts": {"enabled": False}}
            assert A.check_actions(None, cfg, PLAN, book_fresh=True) is None
    finally:
        p.restore()


def test_profit_protect_retries_after_a_failed_push():
    hot = [{"ticker": "HHH", "score": 75.0, "why": "x", "stop": {}}]
    p = Patch()
    try:
        with tempfile.TemporaryDirectory() as td:
            push = Push(up=False)
            p.set(A, "send_system", push)
            A.check_overheat(None, _cfg(td), hot)
            push.up = True
            A.check_overheat(None, _cfg(td), hot)
            A.check_overheat(None, _cfg(td), hot)
            assert len(push.sent) == 2, push.sent
    finally:
        p.restore()


def test_earnings_alert_retries_after_a_failed_push():
    row = {"ticker": "EEE", "date": "2099-01-02", "value": 500.0}
    p = Patch()
    try:
        p.set(EW, "upcoming", lambda *a, **k: [row])
        p.set(EW, "due_next_session", lambda rows: rows)
        p.set(EW, "material", lambda rows, state: (rows, "material"))
        p.set(EW, "to_text", lambda *a, **k: "body")
        with tempfile.TemporaryDirectory() as td:
            push = Push(up=False)
            p.set(A, "send_system", push)
            args = (None, _cfg(td), [{"ticker": "EEE"}], {"EEE": {}}, 10000.0)
            A.check_earnings(*args, book_fresh=True)
            push.up = True
            A.check_earnings(*args, book_fresh=True)
            A.check_earnings(*args, book_fresh=True)
            assert len(push.sent) == 2, push.sent
    finally:
        p.restore()


def test_brief_relay_retries_after_a_failed_push():
    brief = {"title": "Jarvis pre-market brief", "body": "hello", "data_sha": None}

    def fake_git(*args, timeout=60):
        out = json.dumps(brief) if args[0] == "show" else ""
        return SimpleNamespace(returncode=0, stdout=out, stderr="")

    p = Patch()
    try:
        p.set(R, "_git", fake_git)
        p.set(DB, "log_health", lambda *a, **k: None)
        with tempfile.TemporaryDirectory() as td:
            push = Push(up=False)
            p.set(A, "send_system", push)
            R.check_and_deliver(None, _cfg(td))
            R.check_and_deliver(None, _cfg(td))     # still failing: tried again, no blind alarm
            assert push.sent == ["Jarvis pre-market brief"] * 2, push.sent
            state = Path(td) / "relay_state.json"
            assert not state.exists() or "last_hash" not in json.loads(state.read_text()), \
                state.read_text()
            push.up = True
            R.check_and_deliver(None, _cfg(td))     # delivered once
            R.check_and_deliver(None, _cfg(td))     # then silent
            assert push.sent == ["Jarvis pre-market brief"] * 3, push.sent
            assert json.loads(state.read_text())["blind_streak"] == 1, state.read_text()
    finally:
        p.restore()


def main() -> int:
    import traceback
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"  OK    {name}")
        except Exception:
            failed += 1
            print(f"  FAIL  {name}\n{traceback.format_exc()}")
    print("ALL OK" if not failed else f"{failed} FAILED", f"({len(tests)} tests)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
