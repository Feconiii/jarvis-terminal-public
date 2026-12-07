"""Does the one-tab mechanism actually work on file:// in HIS Chrome?

The whole husk-detection design rests on one assumption I refuse to just assert: that localStorage
is shared across file:// documents in Chrome AND that the `storage` event crosses those tabs. If it
does not, the feature is a silent no-op — the exact failure class this project keeps auditing out.

The Chrome extension refuses file:// URLs, so this drives a throwaway Chrome over CDP instead
(temp profile, never touches his real one).
"""
import json
import subprocess
import tempfile
import sys
import time
import urllib.request
from pathlib import Path

import asyncio
import websockets

CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
PAGE = Path(__file__).resolve().parent / "output" / "jarvis_dashboard.html"
URL = PAGE.as_uri()
PORT = 9333
PROFILE = Path(tempfile.gettempdir()) / "jarvis_verify_tabs_profile"


def targets():
    with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/list", timeout=10) as r:
        return json.load(r)


def new_tab(url):
    # current Chrome requires PUT on /json/new (GET returns 405)
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}/json/new?{url}", method="PUT")
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.load(r)


async def ev(ws_url, expr):
    async with websockets.connect(ws_url, max_size=20_000_000) as ws:
        await ws.send(json.dumps({"id": 1, "method": "Runtime.enable"}))
        await ws.send(json.dumps({
            "id": 2, "method": "Runtime.evaluate",
            "params": {"expression": expr, "returnByValue": True, "awaitPromise": True}}))
        while True:
            m = json.loads(await ws.recv())
            if m.get("id") == 2:
                res = m.get("result", {}).get("result", {})
                if "value" in res:
                    return res["value"]
                return m.get("result")


def main():
    proc = subprocess.Popen(
        [CHROME, f"--remote-debugging-port={PORT}", f"--user-data-dir={PROFILE}",
         "--headless=new", "--no-first-run", "--no-default-browser-check",
         "--allow-file-access-from-files", "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(40):
            try:
                targets()
                break
            except Exception:
                time.sleep(0.5)
        else:
            print("FAIL: Chrome never exposed the debug port")
            return 1

        print("=== TAB A opens the dashboard ===")
        a = new_tab(URL)
        time.sleep(4)
        aws = a["webSocketDebuggerUrl"]

        ls = asyncio.run(ev(aws, "(()=>{try{localStorage.setItem('_probe','1');"
                                 "return localStorage.getItem('_probe')==='1';}catch(e){return 'ERR:'+e.name}})()"))
        print(f"  localStorage usable on file://      : {ls}")
        claim = asyncio.run(ev(aws, "localStorage.getItem('jarvis_tab_claim')"))
        print(f"  tab A wrote a claim                 : {bool(claim)}  {str(claim)[:90]}")
        aid = asyncio.run(ev(aws, "TABS.id"))
        print(f"  tab A id                            : {aid}")
        print(f"  tab A is husk (should be False)     : {asyncio.run(ev(aws, 'TABS.isHusk()'))}")

        # Self-close is only permitted while the tab has ONE history entry. If anything in the page
        # ever starts pushing state this silently reverts to a tab that will not close, so it is
        # asserted rather than assumed.
        hist = asyncio.run(ev(aws, "history.length"))
        print(f"  tab A history.length (must be 1)    : {hist}")

        print("\n=== TAB B opens the same file — tab A should now DELETE ITSELF ===")
        b = new_tab(URL)
        time.sleep(4)
        bws = b["webSocketDebuggerUrl"]
        print(f"  tab B id                            : {asyncio.run(ev(bws, 'TABS.id'))}")
        print(f"  tab B is husk (should be False)     : {asyncio.run(ev(bws, 'TABS.isHusk()'))}")

        a_id = a["id"]
        gone = not any(t["id"] == a_id for t in targets())
        print(f"  >> tab A is GONE from the tab list  : {gone}   <-- the whole point")
        # and it left no furniture behind on the page it replaced
        veil = asyncio.run(ev(bws, "!!document.getElementById('huskveil')"))
        print(f"  >> no husk panel anywhere           : {not veil}")

        print("\n=== the stale-build banner ===")
        # forge an old build date and re-run the banner; nothing else in the page is touched
        asyncio.run(ev(bws, "DATA.generated_at='2026-08-01 09:00';TABS.banner();"))
        vis = asyncio.run(ev(bws, "getComputedStyle(document.getElementById('freshbar')).display"))
        btxt = asyncio.run(ev(bws, "document.getElementById('freshbar').innerText"))
        print(f"  banner display with a 10-day-old build: {vis}")
        print(f"  banner text: {btxt[:150]}")
        fresh = asyncio.run(ev(bws, "DATA.generated_at='%s';TABS.banner();"
                                    "getComputedStyle(document.getElementById('freshbar')).display"
                               % time.strftime('%Y-%m-%d %H:%M')))
        print(f"  banner display when build is fresh    : {fresh}  (want none)")

        ok = (ls is True and bool(claim) and hist == 1 and gone is True and not veil
              and vis == "block" and fresh == "none")
        print("\n" + ("VERDICT: MECHANISM WORKS on file://" if ok else "VERDICT: SOMETHING FAILED"))
        return 0 if ok else 1
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()


if __name__ == "__main__":
    sys.exit(main())
