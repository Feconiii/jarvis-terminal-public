"""
data/market_data.py — Daily OHLCV prices, 3yr lookback, incremental updates.
Stores in SQLite daily_prices table.
"""
import pandas as pd
from database import get_conn
from data.yf_client import download_ohlcv, download_ohlcv_batch
from config import OUTPUT_DIR
import logging

log = logging.getLogger(__name__)

def get_last_stored_date(ticker: str) -> str | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT MAX(date) as d FROM daily_prices WHERE ticker=?", (ticker,)
        ).fetchone()
    return row["d"] if row else None

def _ohlcv_rows(ticker: str, raw: pd.DataFrame) -> list[tuple]:
    """A raw yfinance OHLCV frame as daily_prices rows (the one write format)."""
    if raw is None or raw.empty:
        return []
    df = raw.reset_index()
    df.columns = [str(c).lower() for c in df.columns]
    if "date" not in df.columns:
        first = "datetime" if "datetime" in df.columns else df.columns[0]
        df = df.rename(columns={first: "date"})
    df["date"] = df["date"].astype(str)

    rows = []
    for _, row in df.iterrows():
        vol = row.get("volume", 0)
        rows.append((
            ticker, str(row.get("date", "")),
            float(row.get("open", 0) or 0),
            float(row.get("high", 0) or 0),
            float(row.get("low", 0) or 0),
            float(row.get("close", 0) or 0),
            0 if pd.isna(vol) else int(vol or 0),   # a NaN volume used to raise and drop the frame
            float(row.get("close", 0) or 0),
        ))
    return rows


def _store_ohlcv(ticker: str, raw: pd.DataFrame) -> None:
    """Normalise a raw yfinance OHLCV frame and upsert it into daily_prices.

    Single source of truth for the price-write format — used by BOTH the
    single-ticker path (fetch_prices) and the batched path (bulk_refresh), so
    the two can never drift apart. Idempotent (INSERT OR REPLACE).
    """
    rows = _ohlcv_rows(ticker, raw)
    if rows:
        with get_conn() as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO daily_prices (ticker,date,open,high,low,close,volume,adj_close) VALUES (?,?,?,?,?,?,?,?)",
                rows,
            )

def fetch_prices(ticker: str, period: str = "3y") -> pd.DataFrame:
    """Fetch one ticker via yf_client, store incrementally, return full history."""
    last = get_last_stored_date(ticker)
    try:
        df = download_ohlcv(ticker, period=period, start=last)
        if df.empty:
            return _load_from_db(ticker)
        _store_ohlcv(ticker, df)
        return _load_from_db(ticker)
    except Exception as e:
        log.warning(f"Price fetch failed for {ticker}: {e}")
        return _load_from_db(ticker)

def _load_from_db(ticker: str) -> pd.DataFrame:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM daily_prices WHERE ticker=? ORDER BY date", (ticker,)
        ).fetchall()
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame([dict(r) for r in rows])
    df["date"] = pd.to_datetime(df["date"])
    df = df.set_index("date")
    return df

def get_price_history(ticker: str) -> pd.DataFrame:
    """Read-only price history from the DB (no network) — used by the scoring path,
    where prices were already refreshed in the data step. This is what keeps the
    momentum factor from re-downloading every ticker over the network."""
    return _load_from_db(ticker)


def get_latest_price(ticker: str) -> float:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT close FROM daily_prices WHERE ticker=? ORDER BY date DESC LIMIT 1", (ticker,)
        ).fetchone()
    return float(row["close"]) if row else 0.0

def bulk_refresh(tickers: list[str], progress_cb=None):
    """Refresh prices for all tickers using batched downloads (the fast path).

    Tickers are bucketed by their last-stored date so each bucket is a SINGLE
    yf.download() call — one call for a fresh full-history load, ~one call for a
    daily incremental. Anything a batch misses falls back to the per-ticker
    fetch, so daily_prices ends up identical to the old one-at-a-time path,
    just ~18x faster. Idempotent (INSERT OR REPLACE).
    """
    tickers = list(dict.fromkeys(t for t in tickers if t))   # de-dupe, keep order
    total = len(tickers)
    if total == 0:
        return

    # Bucket by last-stored date: None => needs a full 3y history pull.
    buckets: dict = {}
    for t in tickers:
        buckets.setdefault(get_last_stored_date(t), []).append(t)

    fetched: dict = {}
    for last_date, group in buckets.items():
        if last_date:
            fetched.update(download_ohlcv_batch(group, start=last_date))
        else:
            fetched.update(download_ohlcv_batch(group, period="3y"))

    # Write everything; retry per-ticker for anything the batch didn't return,
    # so we never silently drop a name.
    done = 0
    for t in tickers:
        try:
            df = fetched.get(t)
            if df is None or df.empty:
                fetch_prices(t)          # fallback path (also stores via _store_ohlcv)
            else:
                _store_ohlcv(t, df)
        except Exception as e:
            log.warning(f"Price store failed for {t}: {e}")
        done += 1
        if progress_cb:
            progress_cb(done, total, t)


# ── History backfill ──────────────────────────────────────────────────────────
#
# WHY THIS EXISTS (2026-08-12). bulk_refresh() buckets by last-stored date, so the moment a
# ticker has ANY rows it is only ever fetched FORWARD from its newest bar. A ticker that first
# landed with a partial series is therefore frozen partial forever — the incremental path can
# never reach backwards to repair it.
#
# That is not hypothetical. Found while asking why the engine never surfaced the big trending
# names: ANET, BE, OUST, IOT and BCRX all started at 2025-12-08 with ~170 bars while Yahoo
# serves 752 back to 2023-08-14. CRWV and SNDK
# were missing half their real history too, which is exactly why a point-in-time check said the
# engine "could not see" them a year ago. It could have; we had simply never downloaded them.
#
# The damage is silent and specific: factors/momentum.py falls back to `safe_ret(len(close)-1)`
# under 252 bars, so a truncated name gets a SHORT-window return scored on the 12-month scale.
# It does not read as missing — it reads as a confident number.
#
# Cheap enough to run every refresh: only names whose stored history starts inside the
# provider's own 3y horizon are candidates (~50 of 1,600), in one or two batched calls.
# Genuinely young listings (a 2026 IPO) are confirmed complete and rewritten with nothing —
# "young" and "truncated" are distinguished by asking the provider, never assumed.

def _first_stored_dates() -> dict:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT ticker, MIN(date) AS f, COUNT(*) AS n FROM daily_prices GROUP BY ticker"
        ).fetchall()
    return {r["ticker"]: (r["f"], r["n"]) for r in rows}


def find_truncated(tickers: list[str] | None = None, buffer_days: int = 45) -> list[str]:
    """Tickers whose stored history starts INSIDE the provider's 3y window — i.e. names that
    could plausibly have more history available than we hold. A name already reaching back
    past that horizon cannot be repaired further and is not a candidate."""
    from datetime import date, timedelta
    cutoff = (date.today() - timedelta(days=3 * 365 - buffer_days)).isoformat()
    first = _first_stored_dates()
    pool = tickers if tickers is not None else list(first)
    return [t for t in pool if t in first and first[t][0] > cutoff]


def backfill_history(tickers: list[str] | None = None, chunk: int = 50) -> dict:
    """Re-pull full 3y history for truncated series and upsert it.

    Returns {"checked", "repaired": {ticker: bars_added}, "already_full": [...], "no_data": [...]}.
    Idempotent — _store_ohlcv is INSERT OR REPLACE, so re-running rewrites identical rows.
    """
    cands = find_truncated(tickers)
    report = {"checked": len(cands), "repaired": {}, "already_full": [], "no_data": []}
    if not cands:
        return report

    first = _first_stored_dates()
    for i in range(0, len(cands), chunk):
        group = cands[i:i + chunk]
        try:
            fetched = download_ohlcv_batch(group, period="3y")
        except Exception as e:                        # never let a repair pass break the refresh
            log.warning("backfill batch failed (%s...): %s", group[0], e)
            continue
        for t in group:
            df = fetched.get(t)
            if df is None or df.empty:
                report["no_data"].append(t)
                continue
            provider_first = str(df.index[0].date()) if hasattr(df.index[0], "date") else str(df.index[0])[:10]
            have_first, have_n = first.get(t, ("9999-99-99", 0))
            if provider_first >= have_first:
                report["already_full"].append(t)      # genuinely young listing, not a gap
                continue
            try:
                _store_ohlcv(t, df)
                report["repaired"][t] = max(0, len(df) - have_n)
            except Exception as e:
                log.warning("backfill store failed for %s: %s", t, e)
                report["no_data"].append(t)
    if report["repaired"]:
        log.info("Backfill repaired %d truncated price series (+%d bars): %s",
                 len(report["repaired"]), sum(report["repaired"].values()),
                 ", ".join(sorted(report["repaired"])[:12]))
    return report


# ── Split repair ─────────────────────────────────────────────────────────────
#
# WHY THIS EXISTS (2026-11-13). Prices are stored ADJUSTED (auto_adjust=True). When a company
# splits, Yahoo re-adjusts its WHOLE history — but bulk_refresh only ever fetches forward, so our
# pre-split rows stay at the old scale forever and the series shows a crash that never happened.
# Found because the rotation monitor printed "MTUM-SPY 3mo -76.5%": MTUM split 4:1 on 2026-11-05
# and we held 272.86 -> 62.60. A scan of the stored data found 11 such series (CRWD 4:1, KLAC 10:1,
# APH, MNST ... plus isolated unadjusted bars like HON's and MLI's); momentum read KLAC's 12-1m
# return as −85% (real +46%) and DD's as +222% (real +9%).
#
# Same rule as backfill_history: never assume, ask the provider. A one-day jump outside
# JUMP_DOWN..JUMP_UP is only a SUSPECT (the band is tight enough to catch 3:2 and 2:3). Our rows are
# STALE when our move and Yahoo's move on the same dates disagree AND Yahoo's is the calmer one;
# then the provider's span is rewritten and any older rows are rescaled by the measured factor.
# If Yahoo shows the same move, it really happened (^VIX, a biotech readout) and nothing is
# touched — and that pair is remembered (SPLIT_MEMO) so it is not downloaded again every refresh.
# Never rewritten from a provider frame that is short at either end or thinner than what we hold.

JUMP_DOWN, JUMP_UP = 0.71, 1.40     # prev/close outside this band (−29% / +40% in a day) = suspect
AGREE = 0.10                        # stored vs provider move on the same dates within 10% = agree
EDGE_SLACK_DAYS = 7                 # provider may START this many days inside our span (never end early)
SPLIT_MEMO = "split_checked.json"   # in the DB's folder: pairs already confirmed real/unconfirmed


def find_jump_suspects(tickers: list[str] | None = None) -> dict:
    """{ticker: [(prev_date, date, stored_ratio), ...]} for every stored one-day jump outside the
    band. stored_ratio = prev close / close (a 4:1 split ≈ 4.0). The band test runs IN SQL so only
    the suspect rows reach Python (the table is ~1.4M rows; the droplet has <1 GB)."""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT ticker, prev_date, date, prev / close AS ratio FROM ("
            "  SELECT ticker, date, close, "
            "  LAG(close) OVER (PARTITION BY ticker ORDER BY date) AS prev, "
            "  LAG(date)  OVER (PARTITION BY ticker ORDER BY date) AS prev_date "
            "  FROM daily_prices WHERE close > 0"
            ") WHERE prev IS NOT NULL AND (prev / close > ? OR prev / close < ?)",
            (JUMP_UP, JUMP_DOWN),
        ).fetchall()
    keep = set(tickers) if tickers is not None else None
    out: dict = {}
    for r in rows:
        if keep is not None and r["ticker"] not in keep:
            continue
        out.setdefault(r["ticker"], []).append((r["prev_date"], r["date"], round(r["ratio"], 3)))
    return out


def _memo_path():
    import database
    return database.DB_PATH.parent / SPLIT_MEMO


MEMO_MIN_AGE_DAYS = 30     # a jump younger than this is re-checked EVERY run: Yahoo often applies a
                           # split a day late, and one partial frame must not settle anything
MEMO_RECHECK_DAYS = 60     # a remembered pair is asked again after this long


def _load_memo() -> dict:
    """{pair_key: ISO date it was last confirmed}. Anything unreadable = empty (re-check all)."""
    import json
    try:
        m = json.loads(_memo_path().read_text(encoding="utf-8"))
        return m if isinstance(m, dict) else {}
    except Exception:
        return {}


def _memo_fresh(memo: dict, key: str, today: str) -> bool:
    seen = memo.get(key)
    try:                       # a hand-edited / truncated memo value = not fresh (re-check), never a crash
        return bool(seen) and _shift(str(seen)[:10], MEMO_RECHECK_DAYS) > today
    except Exception:
        return False


def _save_memo(memo: dict) -> None:
    import json
    try:
        _memo_path().write_text(json.dumps(memo, sort_keys=True), encoding="utf-8")
    except Exception as e:
        log.warning("split memo not saved (next run re-checks, nothing lost): %s", e)


def _pair_key(t, d0, d1) -> str:
    return f"{t}|{str(d0)[:10]}|{str(d1)[:10]}"


def _stored_span(ticker: str) -> tuple:
    with get_conn() as conn:
        r = conn.execute("SELECT MIN(date), MAX(date) FROM daily_prices WHERE ticker=?",
                         (ticker,)).fetchone()
    return str(r[0])[:10], str(r[1])[:10]


def _stored_count(ticker: str, first: str, last: str) -> int:
    with get_conn() as conn:
        return conn.execute("SELECT COUNT(*) FROM daily_prices WHERE ticker=? AND date BETWEEN ? AND ?",
                            (ticker, first, last + "~")).fetchone()[0]


def _shift(day: str, days: int) -> str:
    from datetime import date, timedelta
    return (date.fromisoformat(day) + timedelta(days=days)).isoformat()


def _verdict(pairs, px) -> str:
    """'stale' | 'real' | 'unconfirmed' for one ticker's suspect pairs against provider closes."""
    import math
    missing = False
    for d0, d1, rs in pairs:
        p0, p1 = px.get(str(d0)[:10]), px.get(str(d1)[:10])
        if not (p0 and p1):
            missing = True
            continue
        rp = p0 / p1
        # disagree, and the provider is the CALMER series (a split on a real-move day: ours 5.7,
        # Yahoo's 1.43). A provider glitch that is jumpier than our row never wins.
        if abs(rs / rp - 1) > AGREE and abs(math.log(rp)) < abs(math.log(rs)):
            return "stale"
    return "unconfirmed" if missing else "real"


RETRY_PAUSE_S = 2.0       # one breath before the single-name second ask (never per name)
MAX_SEGMENT_SPREAD = 1.10  # a re-adjustment multiplies a whole stretch by ONE factor; measured on the
                           # 13 real repairs of 2026-11-13/14 the ratio held within 1.0062x (dividend
                           # drift). SUPN's frame varied 4.08x: not a split, a broken provider history.


def _segment_spread(t: str, pairs, px: dict, lo: str, s_last: str) -> float:
    """Worst max/min of provider close / our close inside any stretch between our stored jumps,
    over the dates both hold from `lo`. A split re-adjustment rescales each stretch by a constant,
    so this stays ~1.0; a provider frame that is another history (SUPN 2026-11-14: a duplicated
    bar made it look 'calmer' while its 2024 prices were a third of ours) spreads wide.
    Found because the 11-13 dry run and the 11-14 live pass both 'repaired' SUPN wrongly."""
    cuts = sorted({str(d1)[:10] for _, d1, _ in pairs})
    with get_conn() as conn:
        rows = conn.execute("SELECT date, close FROM daily_prices WHERE ticker=? AND date BETWEEN ? AND ? "
                            "AND close > 0 ORDER BY date", (t, lo, s_last + "~")).fetchall()
    worst, seg, b = 1.0, [], 0
    for d, c in rows:
        d = str(d)[:10]
        while b < len(cuts) and d >= cuts[b]:
            if seg:
                worst = max(worst, max(seg) / min(seg))
            seg, b = [], b + 1
        if d in px:
            seg.append(px[d] / c)
    if seg:
        worst = max(worst, max(seg) / min(seg))
    return worst


def _settle(t: str, pairs, df, horizon: str) -> tuple:
    """Judge one ticker against one provider frame and, when our rows are stale, rewrite them.

    Returns (outcome, reason, frame_first): outcome is 'repaired' | 'real' | 'unconfirmed' |
    'no_data'; reason names the guard that refused (empty when nothing was refused); frame_first
    is the provider's first date (None without a usable frame). The ONE place the guards live, so
    the batch pass and the second ask can never judge a name differently."""
    if df is not None and "Close" in getattr(df, "columns", []):
        df = df[df["Close"].notna() & (df["Close"] > 0)]
    if df is None or df.empty or "Close" not in df.columns:
        return "no_data", "no frame from the provider", None
    px = {str(ix)[:10]: float(v) for ix, v in df["Close"].items()}
    frame_first = min(px)
    verdict = _verdict(pairs, px)
    if verdict != "stale":
        return verdict, ("jump dates missing from the provider's frame"
                         if verdict == "unconfirmed" else ""), frame_first
    rows = _ohlcv_rows(t, df)
    p_first, p_last = rows[0][1][:10], rows[-1][1][:10]
    s_first, s_last = _stored_span(t)
    if p_last < s_last:                               # our newest bar must be in its frame
        return "no_data", f"short tail (provider ends {p_last}, we hold {s_last})", frame_first
    if p_first > _shift(max(s_first, horizon), EDGE_SLACK_DAYS):
        return "no_data", f"short head (provider starts {p_first})", frame_first
    lo = max(s_first, p_first)
    have, got = _stored_count(t, lo, s_last), sum(1 for r in rows if r[1][:10] >= lo)
    if got < 0.95 * have:
        return "no_data", f"thin frame ({got} bars vs our {have})", frame_first
    spread = _segment_spread(t, pairs, px, lo, s_last)
    if spread > MAX_SEGMENT_SPREAD:
        return "no_data", (f"provider history is not a rescale of ours (its ratio to our closes "
                           f"varies {spread:.2f}x between jumps)"), frame_first
    with get_conn() as conn:                          # one transaction: never half-replaced
        k = 1.0
        if s_first < p_first:                         # we hold rows older than Yahoo's window
            near = conn.execute(
                "SELECT date, close FROM daily_prices WHERE ticker=? AND date BETWEEN ? AND ? "
                "AND close > 0 ORDER BY date", (t, p_first, _shift(p_first, 10) + "~")).fetchall()
            common = [(str(d)[:10], c) for d, c in near if str(d)[:10] in px]
            if not common:                            # can't measure the factor → never guess it
                return "no_data", "no common date to measure the split factor", frame_first
            k = px[common[0][0]] / common[0][1]
        if abs(k - 1) > 0.02:                         # a split: older rows are at the old scale too
            conn.execute(
                "UPDATE daily_prices SET open=open*?, high=high*?, low=low*?, "
                "close=close*?, adj_close=adj_close*?, volume=CAST(volume/? AS INTEGER) "
                "WHERE ticker=? AND date<?", (k, k, k, k, k, k, t, p_first))
        conn.execute("DELETE FROM daily_prices WHERE ticker=? AND date BETWEEN ? AND ?",
                     (t, p_first, p_last + "~"))
        conn.executemany(
            "INSERT OR REPLACE INTO daily_prices (ticker,date,open,high,low,close,volume,adj_close) VALUES (?,?,?,?,?,?,?,?)",
            rows,
        )
    return "repaired", "", frame_first


def _worth_asking_again(outcome: str, pairs, frame_first) -> bool:
    """A refusal (no_data) is always asked again; an 'unconfirmed' only when a missing jump lies
    INSIDE the provider's window (a jump older than Yahoo's 3y can never be confirmed, and asking
    again only costs a download). 'real' is an answer, never re-asked."""
    if outcome == "no_data":
        return True
    if outcome == "unconfirmed":
        return frame_first is None or any(str(d1)[:10] >= frame_first for _, d1, _ in pairs)
    return False


def repair_splits(tickers: list[str] | None = None, chunk: int = 50,
                  today: str | None = None) -> dict:
    """Replace stored histories that the provider has re-adjusted (splits) since we fetched them.

    Returns {"suspects", "repaired": {ticker: [stored ratios]}, "real", "unconfirmed", "no_data",
    "skipped_known", "reasons": {ticker: why it was not repaired}, "asked_again": [tickers]}.
    - stale (→ repaired): see _verdict. The provider's span is replaced; rows older than it are
      rescaled by the factor measured on the provider's first date (kept as-is when ≈1).
    - real / unconfirmed: untouched. Remembered (so not re-downloaded every refresh) only when the
      jump is older than MEMO_MIN_AGE_DAYS — and an unconfirmed pair only when it predates the
      provider's frame (it can never be confirmed) — and asked again after MEMO_RECHECK_DAYS.
    - no_data: nothing usable came back, or the frame is short at either end (more than
      EDGE_SLACK_DAYS inside our span, where Yahoo's 3y window reaches) or thinner than what we
      hold over the same span (Yahoo has served ~170 bars for a 752-bar name) → untouched.

    SECOND ASK (2026-11-14). The batched answer is not final: on the 11-14 02:00 UTC refresh the
    batch call refused CRWD, CTVA, MTUM, SFBS and SUPN as no_data, though the same pass re-run an
    hour later repaired all five from full frames. Every no_data (and every unconfirmed name whose
    missing jump sits inside the provider's window) is asked again ONE AT A TIME, through the same
    _settle guards; only that second answer is reported and remembered."""
    import time
    from datetime import date
    today = today or date.today().isoformat()
    horizon = _shift(today, -(3 * 365 - 30))                               # inside Yahoo's 3y
    memo_before = _shift(today, -MEMO_MIN_AGE_DAYS)
    memo = _load_memo()
    found = find_jump_suspects(tickers)
    suspects = {t: p for t, p in found.items()
                if any(not _memo_fresh(memo, _pair_key(t, d0, d1), today) for d0, d1, _ in p)}
    report = {"suspects": len(suspects), "repaired": {}, "real": [], "unconfirmed": [],
              "no_data": [], "skipped_known": len(found) - len(suspects), "reasons": {},
              "asked_again": []}
    outcome: dict = {}                                 # ticker -> (outcome, reason, frame_first)

    def judge(t, df):
        try:
            return _settle(t, suspects[t], df, horizon)
        except Exception as e:                         # one bad name never stops the pass
            log.warning("split repair failed for %s (rows untouched): %s", t, e)
            return "no_data", f"error: {e}", None

    names = sorted(suspects)
    for i in range(0, len(names), chunk):
        group = names[i:i + chunk]
        try:
            fetched = download_ohlcv_batch(group, period="3y")
        except Exception as e:                         # never let a repair pass break the refresh
            log.warning("split repair batch failed (%s...): %s", group[0], e)
            fetched = {}
        for t in group:
            outcome[t] = judge(t, fetched.get(t))

    again = [t for t in names if _worth_asking_again(outcome[t][0], suspects[t], outcome[t][2])]
    if again:
        time.sleep(RETRY_PAUSE_S)
        for t in again:
            try:
                df = download_ohlcv(t, period="3y")
            except Exception as e:
                log.warning("split repair second ask failed for %s: %s", t, e)
                df = None
            first = outcome[t]
            outcome[t] = judge(t, df)
            if outcome[t][0] == "repaired":
                log.info("Split repair: %s repaired on the second ask (batch said: %s)",
                         t, first[1] or first[0])
        report["asked_again"] = again

    for t in names:
        result, reason, frame_first = outcome[t]
        if result == "repaired":
            report["repaired"][t] = [s[2] for s in suspects[t]]
            continue
        report[result].append(t)
        if reason:
            report["reasons"][t] = reason
        if result == "no_data":
            continue                                    # a refusal settles nothing: ask next run
        for d0, d1, _ in suspects[t]:                   # only settled, old jumps are remembered
            if str(d1)[:10] >= memo_before:
                continue
            if result == "unconfirmed" and frame_first and str(d1)[:10] >= frame_first:
                continue                                # inside the window: confirmable later
            memo[_pair_key(t, d0, d1)] = today
    _save_memo(memo)
    if report["repaired"]:
        log.info("Split repair: %d price series re-adjusted to the provider's history: %s",
                 len(report["repaired"]), ", ".join(sorted(report["repaired"])[:15]))
    return report
