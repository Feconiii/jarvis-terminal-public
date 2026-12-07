"""Tests for the 2026-11-12 fixes:
  1. mirror_from_droplet.gunzip_stream — the laptop mirror unpacks in Python (no gzip binary on the
     Task Scheduler PATH), and a cut-off transfer is refused rather than swapped in.
  2. data/yf_client news fallback — when yfinance's news endpoint fails (404 since ~2026-09-29),
     Yahoo's RSS feed is parsed into the SAME shape every caller already reads.
No network: everything is fed from bytes in memory."""
import gzip
import io
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("PYTHONUTF8", "1")

import mirror_from_droplet as M  # noqa: E402
from data import yf_client as Y  # noqa: E402


# ── 1. mirror ────────────────────────────────────────────────────────────────
def _payload(n=3_000_000):
    return (b"SQLite format 3\x00" + os.urandom(1024)) * (n // 1040)


def test_gunzip_stream_roundtrip():
    raw = _payload()
    out = io.BytesIO()
    assert M.gunzip_stream(io.BytesIO(gzip.compress(raw, compresslevel=1)), out, chunk=65536) is True
    assert out.getvalue() == raw


def test_gunzip_stream_refuses_truncated_transfer():
    blob = gzip.compress(_payload(), compresslevel=1)
    out = io.BytesIO()
    assert M.gunzip_stream(io.BytesIO(blob[: len(blob) // 2]), out) is False  # ssh dropped mid-way


def test_gunzip_stream_refuses_garbage():
    out = io.BytesIO()
    assert M.gunzip_stream(io.BytesIO(b"bash: gzip: command not found\n"), out) is False
    assert M.gunzip_stream(io.BytesIO(b""), out) is False  # nothing arrived at all


def test_mirror_no_longer_shells_out_to_local_gzip():
    src = (ROOT / "mirror_from_droplet.py").read_text(encoding="utf-8")
    assert '["gzip", "-d"' not in src and "['gzip', '-d'" not in src


# ── 2. news fallback ────────────────────────────────────────────────────────
RSS = b"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<rss version="2.0"><channel><title>Yahoo! Finance: MU News</title>
<item><title>Micron beats estimates and raises guidance</title>
<description>Micron Technology crushed earnings as HBM demand surged.</description>
<link>https://finance.yahoo.com/news/micron-beats-123.html</link>
<pubDate>Wed, 11 Nov 2026 21:05:00 +0000</pubDate></item>
<item><title>Memory stocks slide on probe report</title><description></description>
<link>https://www.reuters.com/markets/memory-slide</link><pubDate>garbage date</pubDate></item>
<item><title></title><link>https://x.com/empty</link></item>
</channel></rss>"""


def test_parse_news_rss_shape_matches_yfinance():
    arts = Y.parse_news_rss(RSS, limit=8)
    assert len(arts) == 2  # the title-less item is dropped
    c = arts[0]["content"]
    assert c["title"].startswith("Micron beats")
    assert c["pubDate"] == "2026-11-11T21:05:00Z"
    assert c["canonicalUrl"]["url"].endswith("micron-beats-123.html")
    assert c["provider"]["displayName"] == "finance.yahoo.com"
    assert arts[1]["content"]["pubDate"] == ""  # unparseable date → empty, never a guess
    assert arts[1]["content"]["provider"]["displayName"] == "reuters.com"


def test_parse_news_rss_limit_and_bad_xml():
    assert len(Y.parse_news_rss(RSS, limit=1)) == 1
    assert Y.parse_news_rss(b"<html>503</html", limit=4) == []
    assert Y.parse_news_rss(b"", limit=4) == []


def test_fetch_news_falls_back_when_yfinance_news_fails(monkeypatch):
    class Boom:
        def __init__(self, *_):
            pass

        @property
        def news(self):
            raise RuntimeError("*** YAHOO! FINANCE IS CURRENTLY DOWN! ***")

    monkeypatch.setattr(Y.yf, "Ticker", Boom)
    monkeypatch.setattr(Y, "fetch_news_rss", lambda t, limit=4: Y.parse_news_rss(RSS, limit))
    arts = Y.fetch_news("MU", limit=8)
    assert len(arts) == 2 and arts[0]["content"]["title"].startswith("Micron")


def test_fetch_news_prefers_yfinance_when_it_works(monkeypatch):
    class Ok:
        def __init__(self, *_):
            pass
        news = [{"content": {"title": "from yfinance"}}]

    monkeypatch.setattr(Y.yf, "Ticker", Ok)
    monkeypatch.setattr(Y, "fetch_news_rss", lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not call RSS")))
    assert Y.fetch_news("MU")[0]["content"]["title"] == "from yfinance"


def test_sentiment_scores_the_fallback_articles(monkeypatch):
    """The real consumer: data/sentiment.fetch_sentiment_signal must produce a signal (not None)
    from RSS-shaped articles — that None is exactly what kept the feed stale for six weeks."""
    from data import sentiment as S
    monkeypatch.setattr(Y, "fetch_news", lambda t, limit=4: Y.parse_news_rss(RSS, limit))
    sig = S.fetch_sentiment_signal("MU")
    assert sig is not None and sig["buzz"] == 2 and sig["n_articles"] == 2
    assert -1.0 <= sig["polarity"] <= 1.0


# ── review fixes (2026-11-12): breaker + short timeout, HTML stripped, mirror Popen failure ──
EMPTY_FEED = b"""<?xml version="1.0"?><rss version="2.0"><channel>
<description>Latest Financial News for </description></channel></rss>"""


class _Resp:
    def __init__(self, body):
        self.body = body

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_rss_breaker_stops_after_three_failures_in_a_row(monkeypatch):
    import urllib.request
    calls = []

    def dead(req, timeout=None):
        calls.append(timeout)
        raise OSError("connection timed out")

    monkeypatch.setattr(urllib.request, "urlopen", dead)
    Y.reset_rss_breaker()
    try:
        for i in range(Y.RSS_MAX_FAILS + 5):
            assert Y.fetch_news_rss(f"T{i}", 8) == []
        assert len(calls) == Y.RSS_MAX_FAILS            # 5 later tickers cost nothing
        assert Y.rss_breaker_open()
        assert all(t is not None and t <= 5 for t in calls)  # short per-ticker timeout
    finally:
        Y.reset_rss_breaker()


def test_rss_breaker_ignores_empty_feeds_and_resets_on_success(monkeypatch):
    import urllib.request
    seq = iter([OSError("blip"), OSError("blip"), EMPTY_FEED, OSError("blip"), OSError("blip"), RSS])

    def flaky(req, timeout=None):
        nxt = next(seq)
        if isinstance(nxt, Exception):
            raise nxt
        return _Resp(nxt)

    monkeypatch.setattr(urllib.request, "urlopen", flaky)
    Y.reset_rss_breaker()
    try:
        out = [Y.fetch_news_rss(t, 8) for t in "ABCDEF"]
        assert out[2] == []                      # a delisted name: valid, empty, NOT a failure
        assert not Y.rss_breaker_open()          # never 3 failures in a row
        assert len(out[5]) == 2                  # still fetching at the end
        monkeypatch.setattr(urllib.request, "urlopen", lambda r, timeout=None: _Resp(b"<html>503"))
        for i in range(Y.RSS_MAX_FAILS):
            Y.fetch_news_rss(f"X{i}", 8)
        assert Y.rss_breaker_open()              # unparseable XML DOES count as a failure
    finally:
        Y.reset_rss_breaker()


def test_rss_breaker_survives_a_short_throttle_burst_and_recovers(monkeypatch):
    """8 sentiment threads share one breaker. A burst of 429s (one per thread) must not end the
    run's headlines, and once tripped it must re-probe after a cool-down and close on success —
    the old breaker tripped on 3 and stayed open for the rest of the ~1,500-name run."""
    import urllib.request
    clock = [1000.0]
    monkeypatch.setattr(Y, "_now", lambda: clock[0])
    state = {"down": True}

    def throttled(req, timeout=None):
        if state["down"]:
            raise OSError("HTTP Error 429: Too Many Requests")
        return _Resp(RSS)

    monkeypatch.setattr(urllib.request, "urlopen", throttled)
    Y.reset_rss_breaker()
    try:
        for i in range(8):                       # one 429 per thread
            Y.fetch_news_rss(f"B{i}", 8)
        assert not Y.rss_breaker_open()          # a burst the width of the pool does not trip it
        for i in range(20):                      # sustained failure does
            Y.fetch_news_rss(f"S{i}", 8)
        assert Y.rss_breaker_open()
        state["down"] = False                    # Yahoo recovers
        assert Y.fetch_news_rss("MU", 8) == []   # still cooling down: no request
        clock[0] += Y.RSS_COOLDOWN_S + 1
        assert len(Y.fetch_news_rss("MU", 8)) == 2   # the probe goes through...
        assert not Y.rss_breaker_open()              # ...and closes the breaker
    finally:
        Y.reset_rss_breaker()


def test_sentiment_retries_names_skipped_by_the_breaker(monkeypatch):
    """Names that arrive while the breaker is open get no request. run_sentiment must retry them
    once and report how many still missed; without it they silently scored on nothing."""
    import urllib.request
    import run_data as R
    calls = {"n": 0}

    def burst_then_ok(req, timeout=None):
        calls["n"] += 1
        if calls["n"] <= Y.RSS_MAX_FAILS:                # a throttle burst trips the breaker
            raise OSError("HTTP Error 429: Too Many Requests")
        return _Resp(RSS)

    monkeypatch.setattr(urllib.request, "urlopen", burst_then_ok)
    got = {}

    def store(t):
        got[t] = Y.fetch_news_rss(t, 8)

    tickers = [f"T{i:02d}" for i in range(40)]
    Y.reset_rss_breaker()
    try:
        missed = R.run_sentiment(tickers, store, workers=1)   # 1 worker: deterministic order
        assert missed == 0, missed
        no_news = sorted(t for t, v in got.items() if not v)
        assert no_news == tickers[:Y.RSS_MAX_FAILS], no_news   # only the real failures are empty
    finally:
        Y.reset_rss_breaker()
        Y.take_rss_skipped()


def test_sentiment_retry_waits_out_a_throttle_window(monkeypatch):
    """Yahoo throttles for 30 s. The retry must WAIT for the breaker's cool-down (not reset it and
    hit the still-throttled feed at once), and a dead feed must stop after one empty round."""
    import urllib.request
    import run_data as R
    clock = [5000.0]
    monkeypatch.setattr(Y, "_now", lambda: clock[0])
    throttled_until = clock[0] + 30

    def throttle(req, timeout=None):
        clock[0] += 0.01                                   # each request takes a moment
        if clock[0] < throttled_until:
            raise OSError("HTTP Error 429: Too Many Requests")
        return _Resp(RSS)

    monkeypatch.setattr(urllib.request, "urlopen", throttle)
    got, slept = {}, []

    def store(t):
        got[t] = Y.fetch_news_rss(t, 8)

    def fake_sleep(s):
        slept.append(s)
        clock[0] += s

    tickers = [f"T{i:02d}" for i in range(40)]
    Y.reset_rss_breaker()
    try:
        missed = R.run_sentiment(tickers, store, workers=1, sleep=fake_sleep)
        assert missed == 0, missed
        assert slept and slept[0] >= 50, slept            # it waited out the cool-down
        assert sum(1 for v in got.values() if v) == 40 - Y.RSS_MAX_FAILS
        # a feed that never comes back: one empty round, then stop (no endless cool-downs)
        Y.reset_rss_breaker()
        Y.take_rss_skipped()
        monkeypatch.setattr(urllib.request, "urlopen",
                            lambda r, timeout=None: (_ for _ in ()).throw(OSError("down")))
        slept.clear()
        missed = R.run_sentiment(tickers, store, workers=1, sleep=fake_sleep)
        assert missed > 0 and len(slept) == 1, (missed, slept)
    finally:
        Y.reset_rss_breaker()
        Y.take_rss_skipped()


def test_rss_summary_and_title_are_plain_text():
    feed = b"""<?xml version="1.0"?><rss version="2.0"><channel><item>
<title>AT&amp;T &lt;b&gt;beats&lt;/b&gt;</title>
<description>&lt;p&gt;Shares &lt;a href="https://x.y"&gt;jumped&lt;/a&gt; 5%&amp;nbsp;on   earnings.&lt;/p&gt;</description>
<link>https://finance.yahoo.com/n.html</link></item></channel></rss>"""
    c = Y.parse_news_rss(feed, 4)[0]["content"]
    assert c["summary"] == "Shares jumped 5% on earnings."
    assert c["title"] == "AT&T beats"
    assert "<" not in c["summary"] and "&nbsp;" not in c["summary"]


def test_rss_double_encoded_markup_cannot_become_a_tag():
    """ElementTree decodes one layer; a double-encoded <img onerror> used to survive the tag strip
    and come out of html.unescape as a live tag."""
    feed = b"""<?xml version="1.0"?><rss version="2.0"><channel><item>
<title>Stocks &amp;lt;img src=x onerror=alert(1)&amp;gt; rally</title>
<description>&amp;lt;script&amp;gt;steal()&amp;lt;/script&amp;gt;Up 5%</description>
<link>https://finance.yahoo.com/n.html</link></item></channel></rss>"""
    c = Y.parse_news_rss(feed, 4)[0]["content"]
    assert "<" not in c["title"] and "<" not in c["summary"], c


def test_plain_keeps_comparisons_that_are_not_tags():
    """Only tag-shaped text is markup: 'EPS < 5 and revenue > 3' must survive (it is escaped on
    render), while real tags are still removed."""
    assert Y._plain("EPS &lt; 5 and revenue &gt; 3") == "EPS < 5 and revenue > 3"
    assert Y._plain("a <b>bold</b> <a href='x'>move</a> <3 > 2") == "a bold move <3 > 2"
    assert "<img" not in Y._plain("&lt;img src=x onerror=alert(1)&gt; up")


def test_dashboard_news_card_escapes_text_and_blocks_non_http_links():
    """Run the shipped page's own newsCard/escH/safeHref (from build_dashboard.TEMPLATE) in node
    against hostile headlines: text must be escaped, a javascript: href dropped."""
    import json
    import re
    import shutil
    import subprocess
    node = shutil.which("node")
    if not node:
        print("    (node not found - skipped)")
        return
    import build_dashboard as B
    fns = [re.search(r"^function %s\(.*$" % n, B.TEMPLATE, re.M) for n in ("escH", "safeHref", "newsCard")]
    assert all(fns), "newsCard/escH/safeHref missing from the page"
    cases = [
        {"title": "<img src=x onerror=alert(1)>", "summary": "<script>x()</script>", "url": "javascript:alert(1)",
         "pub": "<b>pub</b>", "date": "2026-11-13"},
        {"title": "AT&T beats", "summary": "", "url": "https://finance.yahoo.com/a?b=1&c=2\"onmouseover=x"},
        {"title": "plain", "url": " JAVASCRIPT:alert(1)"},
    ]
    js = "\n".join(m.group(0) for m in fns) + "\nconsole.log(JSON.stringify(%s.map(newsCard)));" % json.dumps(cases)
    r = subprocess.run([node, "-e", js], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert "<img" not in out[0] and "<script" not in out[0] and "<b>" not in out[0], out[0]
    assert "href" not in out[0] and "href" not in out[2], (out[0], out[2])
    assert "AT&amp;T beats" in out[1]
    assert 'href="https://finance.yahoo.com/a?b=1&amp;c=2&quot;onmouseover=x"' in out[1], out[1]


def test_company_description_is_escaped_in_the_drill_down():
    """Yahoo's longBusinessSummary is outside text: the drill-down must escape it, and every
    outside-text field the page puts into innerHTML must go through escH."""
    import re
    import build_dashboard as B
    t = B.TEMPLATE
    assert "${d.desc}" not in t, "d.desc still goes into innerHTML raw"
    assert "${escH(d.desc)}" in t
    for raw in ("${a.title}", "${a.summary}", "${a.url}"):      # the news fields (fix #7)
        assert raw not in t, raw
    assert re.search(r"^function escH\(", t, re.M)


def test_mirror_reports_and_cleans_up_when_ssh_cannot_start(monkeypatch):
    import contextlib
    import tempfile
    root = Path(tempfile.mkdtemp())
    monkeypatch.setattr(M, "ROOT", root)
    monkeypatch.setattr(M.TH, "can_ssh_host", lambda: True)
    monkeypatch.setattr(M, "host_stamp", lambda: (1_700_000_000.0, "inactive", "FINISHED"))
    monkeypatch.setattr(M.TH, "mirror_info", lambda: {})

    def no_ssh(*a, **k):
        raise FileNotFoundError(2, "The system cannot find the file specified")

    monkeypatch.setattr(M.subprocess, "Popen", no_ssh)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = M.pull(force=True)
    assert rc == 1
    assert "MIRROR FAILED — could not start the database transfer" in buf.getvalue()
    assert not (root / "cache" / "jarvis.db.tmp").exists()


def test_mirror_write_failure_mid_transfer_is_named_and_ssh_is_killed(monkeypatch):
    """Disk full while writing the .tmp: report THAT (not 'could not start'), kill + reap ssh."""
    import contextlib
    import tempfile
    root = Path(tempfile.mkdtemp())
    monkeypatch.setattr(M, "ROOT", root)
    monkeypatch.setattr(M.TH, "can_ssh_host", lambda: True)
    monkeypatch.setattr(M, "host_stamp", lambda: (1_700_000_000.0, "inactive", "FINISHED"))
    monkeypatch.setattr(M.TH, "mirror_info", lambda: {})
    events = []

    class FakeSsh:
        def __init__(self, *a, **k):
            self.stdout = io.BytesIO(b"x" * 100)
            self.returncode = None

        def kill(self):
            events.append("kill")

        def wait(self, timeout=None):
            events.append("wait")
            return 0

    def disk_full(src, fh):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(M.subprocess, "Popen", FakeSsh)
    monkeypatch.setattr(M, "gunzip_stream", disk_full)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = M.pull(force=True)
    out = buf.getvalue()
    assert rc == 1
    assert "could not start" not in out, out
    assert "broke off while writing" in out and "No space left" in out, out
    assert events[:1] == ["kill"] and "wait" in events, events
    assert not (root / "cache" / "jarvis.db.tmp").exists()


def test_mirror_unexpected_unpack_error_still_reaps_ssh(monkeypatch):
    """A non-OSError out of the unpacker (RuntimeError, zlib.error) must still kill + reap ssh and
    remove the half-written .tmp — the old handler caught only OSError (follow-up R4)."""
    import contextlib
    import tempfile
    root = Path(tempfile.mkdtemp())
    monkeypatch.setattr(M, "ROOT", root)
    monkeypatch.setattr(M.TH, "can_ssh_host", lambda: True)
    monkeypatch.setattr(M, "host_stamp", lambda: (1_700_000_000.0, "inactive", "FINISHED"))
    monkeypatch.setattr(M.TH, "mirror_info", lambda: {})
    events = []

    class FakeSsh:
        def __init__(self, *a, **k):
            self.stdout = io.BytesIO(b"x" * 100)
            self.returncode = None

        def kill(self):
            events.append("kill")

        def wait(self, timeout=None):
            events.append("wait")
            return 0

    def boom(src, fh):
        raise RuntimeError("unpacker blew up")

    monkeypatch.setattr(M.subprocess, "Popen", FakeSsh)
    monkeypatch.setattr(M, "gunzip_stream", boom)
    buf = io.StringIO()
    rc = None
    with contextlib.redirect_stdout(buf):
        with contextlib.suppress(RuntimeError):
            rc = M.pull(force=True)
    assert events[:1] == ["kill"] and "wait" in events, events
    assert not (root / "cache" / "jarvis.db.tmp").exists()
    assert rc == 1 and "MIRROR FAILED" in buf.getvalue(), (rc, buf.getvalue())


# ── plain runner (this project runs tests as scripts; pytest is not installed) ──
class _MonkeyPatch:
    def __init__(self):
        self._undo = []

    def setattr(self, obj, name, value):
        self._undo.append((obj, name, getattr(obj, name)))
        setattr(obj, name, value)

    def undo(self):
        for obj, name, old in reversed(self._undo):
            setattr(obj, name, old)
        self._undo.clear()


def main() -> int:
    import inspect
    import traceback
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        mp = _MonkeyPatch()
        try:
            fn(mp) if "monkeypatch" in inspect.signature(fn).parameters else fn()
            print(f"  OK    {name}")
        except Exception:
            failed += 1
            print(f"  FAIL  {name}\n{traceback.format_exc()}")
        finally:
            mp.undo()
    print("ALL OK" if not failed else f"{failed} FAILED", f"({len(tests)} tests)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
