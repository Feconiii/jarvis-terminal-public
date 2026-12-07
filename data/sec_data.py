"""
data/sec_data.py — SEC EDGAR: Form 4 insider transactions, 10-K/10-Q filings.
Properly parses Form 4 XML. Flags CEO/CFO buys. Detects cluster buying.
"""
import requests, re, time, json
from datetime import datetime, timedelta
from pathlib import Path
from xml.etree import ElementTree as ET
from database import get_conn
from config import ANALYSIS_CFG
import logging

log = logging.getLogger(__name__)
HEADERS = {"User-Agent": "JarvisHedgeFund research@jarvis.local", "Accept-Encoding": "gzip"}
EDGAR   = "https://data.sec.gov"
INSIDER_DAYS = ANALYSIS_CFG.get("insider_days", 180)

CEO_CFO_TITLES = {"ceo","chief executive","cfo","chief financial","president","chairman"}

def _is_ceo_cfo(title: str) -> bool:
    t = title.lower()
    return any(k in t for k in CEO_CFO_TITLES)

# ticker -> CIK map, downloaded ONCE and cached (memory + disk, ~30d refresh).
# The old get_cik() re-downloaded the full ~1MB company_tickers.json on EVERY
# call — 100 tickers = 100 identical downloads; this was most of the insider
# step's ~9.5 min. Cache pattern mirrors cache/cusip_map.json (13F cloning).
_CIK_CACHE_FILE = Path(__file__).parent.parent / "cache" / "cik_map.json"
_CIK_MAP: dict | None = None

def _cik_map() -> dict:
    global _CIK_MAP
    if _CIK_MAP is not None:
        return _CIK_MAP
    try:
        age_ok = (_CIK_CACHE_FILE.exists() and
                  (datetime.now().timestamp() - _CIK_CACHE_FILE.stat().st_mtime) < 30 * 86400)
        if age_ok:
            _CIK_MAP = json.loads(_CIK_CACHE_FILE.read_text(encoding="utf-8"))
            if _CIK_MAP:
                return _CIK_MAP
    except Exception:
        pass
    try:
        r = requests.get("https://www.sec.gov/files/company_tickers.json", headers=HEADERS, timeout=15)
        _CIK_MAP = {v["ticker"].upper(): str(v["cik_str"]).zfill(10) for v in r.json().values()}
        _CIK_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        _CIK_CACHE_FILE.write_text(json.dumps(_CIK_MAP), encoding="utf-8")
    except Exception as e:
        log.warning(f"CIK map fetch failed: {e}")
        _CIK_MAP = {}
    return _CIK_MAP

def get_cik(ticker: str) -> str | None:
    return _cik_map().get(ticker.upper().replace("-", "."))

def fetch_insider_transactions(ticker: str, days: int = None) -> list[dict]:
    """Parse Form 4 XML — extract real transaction data."""
    days = days or INSIDER_DAYS
    cik  = get_cik(ticker)
    if not cik:
        return []
    cutoff = (datetime.now() - timedelta(days=days)).date().isoformat()
    # Incremental: only pull filings we don't already have — weekly re-runs then cost
    # ~1 request for a name with no new Form 4s instead of re-parsing 180 days. `>=`
    # re-covers the boundary day; the (ticker, filing_date, insider, code) PK dedupes.
    try:
        with get_conn() as conn:
            row = conn.execute("SELECT MAX(filing_date) AS d FROM insider_transactions "
                               "WHERE ticker=?", (ticker,)).fetchone()
        if row and row["d"]:
            cutoff = max(cutoff, row["d"])
    except Exception:
        pass   # fall back to the full window — slower, never wrong
    try:
        url = f"{EDGAR}/submissions/CIK{cik}.json"
        r   = requests.get(url, headers=HEADERS, timeout=15)
        sub = r.json()
        recent   = sub.get("filings",{}).get("recent",{})
        forms    = recent.get("form",[])
        dates    = recent.get("filingDate",[])
        accessions = recent.get("accessionNumber",[])

        form4s = [(acc,d) for form,d,acc in zip(forms,dates,accessions)
                  if form in ("4","4/A") and d >= cutoff][:30]

        transactions = []
        for acc, filing_date in form4s:
            try:
                acc_fmt  = acc.replace("-","")
                cik_int  = int(cik)
                idx_url  = f"https://www.sec.gov/Archives/edgar/data/{cik_int}/{acc_fmt}/index.json"
                idx_r    = requests.get(idx_url, headers=HEADERS, timeout=10)
                if idx_r.status_code != 200:
                    continue
                idx = idx_r.json()
                for item in idx.get("directory",{}).get("item",[]):
                    if item["name"].endswith(".xml") and "form4" in item["name"].lower():
                        xml_url = f"https://www.sec.gov/Archives/edgar/data/{cik_int}/{acc_fmt}/{item['name']}"
                        xml_r   = requests.get(xml_url, headers=HEADERS, timeout=10)
                        txns    = _parse_form4_xml(xml_r.text, ticker, filing_date)
                        transactions.extend(txns)
                        break
                time.sleep(0.1)
            except Exception:
                continue

        # Persist to DB
        if transactions:
            with get_conn() as conn:
                conn.executemany("""
                    INSERT OR REPLACE INTO insider_transactions
                    (ticker,filing_date,insider_name,insider_title,transaction_type,
                     transaction_code,shares,price,value,ownership_type,is_ceo_cfo)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?)
                """, [(
                    t["ticker"],t["filing_date"],t["insider_name"],t["insider_title"],
                    t["transaction_type"],t["transaction_code"],t["shares"],t["price"],
                    t["value"],t["ownership_type"],int(t["is_ceo_cfo"])
                ) for t in transactions])

        return transactions
    except Exception as e:
        log.warning(f"Form 4 fetch failed for {ticker}: {e}")
        return []

def _parse_form4_xml(xml_text: str, ticker: str, filing_date: str) -> list[dict]:
    txns = []
    try:
        root = ET.fromstring(xml_text)
        ns   = {"e": root.tag.split("}")[0].strip("{")} if "}" in root.tag else {}

        def find(node, tag):
            el = node.find(f".//{tag}")
            if el is None and ns:
                el = node.find(f".//{{{''.join(ns.values())}}}{tag}")
            return el.text.strip() if el is not None and el.text else ""

        name  = find(root, "rptOwnerName") or "Unknown"
        title = find(root, "officerTitle") or ""
        is_officer = root.find(".//isOfficer")
        is_director = root.find(".//isDirector")

        for txn in root.findall(".//nonDerivativeTransaction") + root.findall(".//derivativeTransaction"):
            code  = find(txn, "transactionCode")
            if code not in ("P","S"):  # only open-market buys/sells
                continue
            shares_el = txn.find(".//transactionShares/value")
            price_el  = txn.find(".//transactionPricePerShare/value")
            own_el    = txn.find(".//directOrIndirectOwnership/value")

            shares = float(shares_el.text) if shares_el is not None and shares_el.text else 0
            price  = float(price_el.text)  if price_el  is not None and price_el.text  else 0
            value  = shares * price
            txn_type = "BUY" if code == "P" else "SELL"

            txns.append({
                "ticker":           ticker,
                "filing_date":      filing_date,
                "insider_name":     name,
                "insider_title":    title,
                "transaction_type": txn_type,
                "transaction_code": code,
                "shares":           shares,
                "price":            price,
                "value":            value,
                "ownership_type":   own_el.text if own_el is not None else "D",
                "is_ceo_cfo":       _is_ceo_cfo(title),
            })
    except Exception:
        pass
    return txns

def get_insider_summary(ticker: str, days: int = 90) -> dict:
    """Get insider activity summary from DB."""
    cutoff = (datetime.now() - timedelta(days=days)).date().isoformat()
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT * FROM insider_transactions
            WHERE ticker=? AND filing_date >= ? ORDER BY filing_date DESC
        """, (ticker, cutoff)).fetchall()

    if not rows:
        return {"net_flow": 0, "buy_count": 0, "sell_count": 0,
                "ceo_cfo_buys": 0, "cluster_buy": False, "transactions": []}

    rows = [dict(r) for r in rows]
    buys  = [r for r in rows if r["transaction_code"] == "P"]
    sells = [r for r in rows if r["transaction_code"] == "S"]

    # Cluster buy: 3+ different insiders buying within 30 days
    recent_buyers = set()
    cutoff30 = (datetime.now() - timedelta(days=30)).date().isoformat()
    for r in buys:
        if r["filing_date"] >= cutoff30:
            recent_buyers.add(r["insider_name"])
    cluster_buy = len(recent_buyers) >= 3

    net_flow = sum(r["value"] for r in buys) - sum(r["value"] for r in sells)
    ceo_cfo_buys = sum(1 for r in buys if r["is_ceo_cfo"])

    return {
        "net_flow":    net_flow,
        "buy_count":   len(buys),
        "sell_count":  len(sells),
        "ceo_cfo_buys": ceo_cfo_buys,
        "cluster_buy": cluster_buy,
        "transactions": rows[:20],
    }

def get_filing_text(ticker: str, form_type: str = "10-K", max_chars: int = 80000) -> str:
    cik = get_cik(ticker)
    if not cik:
        return ""
    try:
        url = f"{EDGAR}/submissions/CIK{cik}.json"
        r   = requests.get(url, headers=HEADERS, timeout=15)
        sub = r.json()
        recent = sub.get("filings",{}).get("recent",{})
        forms  = recent.get("form",[])
        dates  = recent.get("filingDate",[])
        accs   = recent.get("accessionNumber",[])

        for form, date, acc in zip(forms, dates, accs):
            if form == form_type:
                acc_fmt = acc.replace("-","")
                cik_int = int(cik)
                idx_url = f"https://www.sec.gov/Archives/edgar/data/{cik_int}/{acc_fmt}/index.json"
                idx_r   = requests.get(idx_url, headers=HEADERS, timeout=10)
                if idx_r.status_code != 200:
                    break
                idx = idx_r.json()
                for item in idx.get("directory",{}).get("item",[]):
                    if item["name"].endswith(".htm") and form_type.replace("-","") in item["name"].upper():
                        doc_url = f"https://www.sec.gov/Archives/edgar/data/{cik_int}/{acc_fmt}/{item['name']}"
                        doc_r   = requests.get(doc_url, headers=HEADERS, timeout=20)
                        text    = re.sub(r"<[^>]+>"," ", doc_r.text)
                        text    = re.sub(r"\s+"," ", text).strip()
                        return text[:max_chars]
                break
        return ""
    except Exception:
        return ""
