"""
data/superinvestors.py — 13F superinvestor cloning (free, keyless).

Tracks what a curated set of proven investors actually own, straight from their SEC
13F-HR filings (public, no key). Pipeline per fund:
  latest two 13F-HR filings  →  parse info tables (cusip, value, shares)
  →  CUSIP → ticker via OpenFIGI (keyless, cached permanently)
  →  diff vs prior quarter (new / add / trim / sell)
  →  store in institutional_holdings (the existing institutional factor reads it)

13F is quarterly (filed ~45 days after quarter-end), so a weekly refresh is plenty.
Everything degrades gracefully — a fund that fails to fetch is simply skipped.
"""
import json
import time
import re
import logging
import xml.etree.ElementTree as ET
from pathlib import Path

import requests

from database import get_conn

log = logging.getLogger(__name__)

ROOT = Path(__file__).parent.parent
CUSIP_CACHE = ROOT / "cache" / "cusip_map.json"
HEADERS = {"User-Agent": "jarvis-terminal your-email@example.com", "Accept-Encoding": "gzip"}
TOP_N = 25   # track each fund's top-N holdings by value (their conviction book)

# Verified CIKs (entity names confirmed against EDGAR submissions)
SUPERINVESTORS = {
    "Buffett (Berkshire)": 1067983,
    "Burry (Scion)": 1649339,
    "Ackman (Pershing Sq)": 1336528,
    "Klarman (Baupost)": 1061768,
    "Tepper (Appaloosa)": 1656456,
    "Marks (Oaktree)": 949509,
    "Coleman (Tiger Global)": 1167483,
    "Druckenmiller (Duquesne)": 1536411,
    "Gates Foundation": 1166559,
    "Li Lu (Himalaya)": 1709323,
    "Einhorn (Greenlight)": 1079114,
    "Loeb (Third Point)": 1040273,
    "Icahn": 921669,
    "Lone Pine": 1061165,
    "Viking Global": 1103804,
    "Coatue": 1135730,
    # Added 2026-07-09 — CIK + entity name + fresh Q1'26 13F-HR verified live vs EDGAR
    # submissions (concentrated, high-conviction books; ValueAct skipped — its findable
    # CIK 1351069 last filed 13F-HR in 2008, files under a different entity now).
    "Hohn (TCI)": 1647251,
    "Massey (Altarock)": 1631014,
    "Pabrai (Dalal St)": 1549575,
    "Akre Capital": 1112520,
}


def _get(url, json_resp=False, tries=3):
    for i in range(tries):
        try:
            r = requests.get(url, headers=HEADERS, timeout=20)
            if r.status_code == 200:
                return r.json() if json_resp else r.text
        except Exception as e:
            log.debug("get %s: %s", url, e)
        time.sleep(0.6)
    return None


def _load_cusip_map():
    try:
        return json.loads(CUSIP_CACHE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_cusip_map(m):
    CUSIP_CACHE.parent.mkdir(parents=True, exist_ok=True)
    CUSIP_CACHE.write_text(json.dumps(m), encoding="utf-8")


def cusip_to_ticker(cusips):
    """Batch CUSIP→ticker via OpenFIGI (keyless: 10 jobs/request, ~25 req/min). Cached
    permanently — CUSIP→ticker never changes, so only new cusips ever hit the network."""
    cache = _load_cusip_map()
    missing = sorted({c for c in cusips if c and c not in cache})
    for i in range(0, len(missing), 10):
        batch = missing[i:i + 10]
        body = [{"idType": "ID_CUSIP", "idValue": c} for c in batch]
        try:
            r = requests.post("https://api.openfigi.com/v3/mapping", json=body,
                              headers={"Content-Type": "application/json"}, timeout=20)
            if r.status_code == 200:
                for c, res in zip(batch, r.json()):
                    data = res.get("data") or []
                    tk = None
                    for d in data:
                        if d.get("marketSector") == "Equity" and d.get("ticker"):
                            tk = d["ticker"]; break
                    if not tk and data:
                        tk = data[0].get("ticker")
                    cache[c] = tk   # may be None — caches the miss too
            else:
                for c in batch:
                    cache.setdefault(c, None)
        except Exception as e:
            log.debug("openfigi batch: %s", e)
        time.sleep(2.5)   # stay under the keyless 25/min limit
    _save_cusip_map(cache)
    return cache


def _parse_infotable(xml):
    """Return {cusip: {'value':$, 'shares':n, 'name':str}} aggregated across lots."""
    if not xml:
        return {}
    xml = re.sub(r'xmlns(:\w+)?="[^"]*"', "", xml)        # namespace declarations
    xml = re.sub(r"<(/?)[A-Za-z0-9]+:", r"<\1", xml)       # prefixed tags  (n1:infoTable → infoTable)
    xml = re.sub(r'\s[A-Za-z0-9]+:([A-Za-z]+=)', r" \1", xml)  # prefixed attrs (xsi:schemaLocation= → schemaLocation=)
    try:
        root = ET.fromstring(xml)
    except Exception as e:
        log.debug("parse infotable: %s", e)
        return {}
    out = {}
    for it in root.findall(".//infoTable"):
        cusip = (it.findtext("cusip") or "").strip().upper()
        if not cusip:
            continue
        try:
            val = int(float(it.findtext("value") or 0))
        except Exception:
            val = 0
        sh_el = it.find(".//sshPrnamt")
        try:
            sh = int(float((sh_el.text if sh_el is not None else 0) or 0))
        except Exception:
            sh = 0
        d = out.setdefault(cusip, {"value": 0, "shares": 0, "name": (it.findtext("nameOfIssuer") or "").strip()})
        d["value"] += val
        d["shares"] += sh
    return out


def _fund_13f_quarters(cik, n=2):
    """Latest n 13F-HR holdings dicts for a fund: [(report_date, {cusip: {...}}), ...]."""
    sub = _get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json", json_resp=True)
    if not sub:
        return []
    rec = sub["filings"]["recent"]
    idxs = [i for i, f in enumerate(rec["form"]) if f == "13F-HR"][:n]
    out = []
    for i in idxs:
        acc = rec["accessionNumber"][i].replace("-", "")
        rdate = rec["reportDate"][i]
        li = _get(f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc}/index.json", json_resp=True)
        if not li:
            continue
        xml_name = next((x["name"] for x in li["directory"]["item"]
                         if x["name"].endswith(".xml") and "primary_doc" not in x["name"]), None)
        if not xml_name:
            continue
        xml = _get(f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc}/{xml_name}")
        holds = _parse_infotable(xml)
        if holds:
            out.append((rdate, holds))
        time.sleep(0.3)
    return out


def refresh_superinvestors():
    """Rebuild institutional_holdings from the tracked funds' latest 13Fs. Full replace."""
    all_rows = []
    all_cusips = set()
    fund_data = {}
    for name, cik in SUPERINVESTORS.items():
        qs = _fund_13f_quarters(cik, n=2)
        if not qs:
            log.info("superinvestors: %s — no 13F", name)
            continue
        rdate, cur = qs[0]
        prev = qs[1][1] if len(qs) > 1 else {}
        # top-N by value = the conviction book
        top = sorted(cur.items(), key=lambda kv: -kv[1]["value"])[:TOP_N]
        total_val = sum(v["value"] for _, v in top) or 1
        fund_data[name] = (rdate, top, prev, total_val)
        all_cusips.update(c for c, _ in top)
        all_cusips.update(prev.keys())
        log.info("superinvestors: %s — %d holdings (top %d kept)", name, len(cur), len(top))

    cmap = cusip_to_ticker(all_cusips)

    for name, (rdate, top, prev, total_val) in fund_data.items():
        for cusip, d in top:
            tk = cmap.get(cusip)
            if not tk:
                continue
            prev_sh = prev.get(cusip, {}).get("shares", 0)
            all_rows.append((
                name, tk.upper(), rdate, d["shares"], d["value"],
                round(d["value"] / total_val * 100, 2), prev_sh, d["shares"] - prev_sh,
            ))

    if not all_rows:
        log.warning("superinvestors: nothing to store")
        return 0
    with get_conn() as conn:
        conn.execute("DELETE FROM institutional_holdings")
        conn.executemany(
            "INSERT INTO institutional_holdings "
            "(fund_name,ticker,report_date,shares_held,market_value,pct_portfolio,prev_shares,change_shares) "
            "VALUES (?,?,?,?,?,?,?,?)", all_rows,
        )
    log.info("superinvestors: stored %d holdings across %d funds", len(all_rows), len(fund_data))
    return len(all_rows)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    n = refresh_superinvestors()
    print(f"\nstored {n} superinvestor holdings")
    with get_conn() as c:
        c.row_factory = __import__("sqlite3").Row
        print("\nMost-owned among superinvestors:")
        for r in c.execute("""SELECT ticker, COUNT(*) n, SUM(change_shares>0) adds
                              FROM institutional_holdings GROUP BY ticker
                              ORDER BY n DESC LIMIT 12"""):
            print(f"  {r['ticker']:6} held by {r['n']:2} funds  ({r['adds']} added/new)")
