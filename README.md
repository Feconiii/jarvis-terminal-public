# jarvis-terminal

A personal stock-research terminal for a swing trader. It scores the S&P 1500 every day on nine
factors, reads the market regime, checks your own calls against their stop and target levels, and
builds one self-contained HTML dashboard you open in a browser. Everything runs on free, keyless
data.

> **Not financial advice.** This is a hobby research tool shared as-is. Scores and alerts are
> screens, not recommendations; the project's own research notes in the code say most "improvements"
> it tested did not beat the plain momentum factor. Do your own research.

## What is (and isn't) in this repo

- **Included:** the code. That covers data fetching, factor scoring, the regime engine, the dashboard
  builder, the alert monitor, the Sentinel intraday watchdog and the tests.
- **Not included:** any data, database, portfolio, API keys or account details. The `cache/` and
  `output/` folders are created on your first run. Values tied to the original owner's setup (server
  address, Tailscale host, SSH key path, contact email, local paths) are placeholders such as
  `your-email@example.com`, `user@your-droplet`, `your-host.your-tailnet.ts.net` and
  `REPLACE_WITH_FULL_PATH`. Replace them before you use the parts that need them.

## What it does

- **Factor engine** (`factors/`, `run_scoring.py`): a 0–100 composite per stock from nine factors.
  The weights are in `config.yaml`: momentum .30, growth .20, estimate revisions .15, quality .15,
  value .05, institutional (13F "superinvestor" holdings) .05, short volume .05, news sentiment .04,
  insider buying .01. Factors without enough real data are dropped and their weight redistributed,
  instead of being filled with a neutral 50.
- **Data** (`data/`, `run_data.py`): prices from Yahoo Finance (`yfinance`), fundamentals and insider
  filings from SEC EDGAR, 13F holdings mapped to tickers through OpenFIGI, daily short volume from
  FINRA, macro series from FRED, and news-headline sentiment scored offline with VADER. Everything is
  stored in SQLite at `cache/jarvis.db`.
- **Regime engine** (`regime_engine.py`, `data/macro_data.py`): nine indicators (SPY trend, credit
  spreads, breadth, Fed liquidity, business cycle, sector rotation, semis leadership, VIX, yield
  curve). Together they give a 0–100 risk-on score and a band from AGGRESSIVE to RISK-OFF.
- **Market Brief** (`market_brief.py`): the tape, five market-internal divergences, all 11 sectors
  scored with a relative-rotation quadrant, and one suggested "move".
- **Calls and monitor** (`verdicts.py`, `monitor.py`): you record a call (BUY / HOLD / EXIT / SHORT /
  WATCH) with a stop and target. Each refresh checks closes against those levels and tracks each
  call's return against SPY.
- **Risk** (`risk_engine.py`, `blocs.py`): correlated blocs, the number of independent bets, beta and
  an SPY −10% stress test of your book.
- **Dashboard** (`build_dashboard.py` → `output/jarvis_dashboard.html`): one offline HTML file with
  11 tabs. `mobile_dashboard.py` makes a phone version of the same page.
- **Paper fund** (`fund.py`, rules in `FUND_RULES.md`): a simulated, rules-based portfolio tracked
  against SPY. Paper only; it never places orders.
- **Sentinel** (`sentinel/`, optional): a long-running intraday watchdog meant for a small Linux
  server. Example systemd units are in `sentinel/deploy/`. It sends phone pushes through ntfy.sh.
- **Backtests and research** (`backtest_*.py`, `research_*.py`): the studies behind the factor
  choices.

## Requirements

- Python **3.11 or newer** (3.12 recommended; Sentinel uses `tomllib`).
- About 1 GB of free disk space for the price database.
- Windows, macOS or Linux. The `.bat`/`.vbs` launchers are for Windows; `run_daily.sh` is for
  Linux/macOS.

## Setup

```bash
git clone https://github.com/Feconiii/jarvis-terminal-public.git
cd jarvis-terminal-public
python -m venv venv
# Windows: venv\Scripts\activate      macOS/Linux: source venv/bin/activate
pip install -r requirements.txt
python setup.py                        # checks your Python version and packages
```

- **No `.env` is needed** for the terminal. Copy `.env.example` to `.env` only if you want Sentinel's
  optional fallback price keys (Finnhub / Alpaca).
- **SEC contact:** SEC EDGAR and FINRA ask automated clients to identify themselves. Replace
  `your-email@example.com` with your own contact in `data/sec_fundamentals.py`,
  `data/short_finra.py` and `data/superinvestors.py`.
- **Phone alerts (optional):** run `python alerts.py setup`. It generates a private ntfy.sh topic
  in `cache/alerts.json`, which you then subscribe to in the ntfy app.

## Running it

```bash
python run_data.py            # fetch data (add --full for the weekly heavy steps: fundamentals, 13F, ...)
python run_scoring.py --no-ai # score the universe
python build_dashboard.py     # write output/jarvis_dashboard.html
```

Open `output/jarvis_dashboard.html` in a browser. On Windows, `Jarvis.vbs` opens it for you.
The first `run_data.py` downloads several years of daily prices for about 1,500 names, so it takes
much longer than later runs, which only fetch new data.

`run_daily.sh` (Linux/macOS) and `run_daily.bat` (Windows) run the whole refresh in order and log
to `logs/daily_run.log`. `schedule_jarvis.xml` is a Windows Task Scheduler template: replace
`REPLACE_WITH_FULL_PATH` with the folder's path before you import it.

Other useful commands:

```bash
python verdicts.py set NVDA BUY --conviction high --thesis "AI capex still early" --stop 150 --target 220
python verdicts.py list           # your open calls
python verdicts.py history        # closed calls and their outcomes
python data_health.py             # is every data feed fresh?
python monitor.py status          # current stop / target / buy-zone events
python terminal_web.py            # serve the dashboard on http://127.0.0.1:8787
python tests/test_jarvis.py       # smoke + invariant tests (some need a populated database)
```

**Your own holdings (optional):** the "My Book", Risk and earnings-exposure views read
`cache/portfolio.json`. Write it as
`{"stocks": [{"ticker": "AAPL", "shares": 10, "avg_cost": 150.0, "current_price": 190.0, "market_value": 1900.0}], "options": []}`.
Without it, those views stay empty and everything else works.

**Sentinel (optional, advanced):** run `python -m sentinel.main` on an always-on machine. Put your
own tickers in `sentinel/config.py` (`"book"`), or override the settings in `sentinel/sentinel.toml`.
Then adapt the units in `sentinel/deploy/` to your own server.

## Notes

- The code comments are deliberately candid. They explain why each piece exists, and many record
  tests that failed and were refused.
- The remote-access pieces (`terminal_api.py`, `book_courier.py`, `mirror_from_droplet.py`,
  `publish_terminal.py`) were built for one owner's server/laptop/phone setup. They need your own
  host, keys and placeholders filled in, and you can ignore them for local use.
