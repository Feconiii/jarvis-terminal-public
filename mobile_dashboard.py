"""
mobile_dashboard.py — the phone edition of the dashboard, built FROM the desktop file.

    python mobile_dashboard.py            # output/jarvis_dashboard.html → output/jarvis_dashboard_mobile.html

WHY (2026-09-06). The owner added the droplet-served dashboard to his iPhone home screen and found
it laid out for a laptop: an 11-item sidebar, 4-column KPI grids, wide tables, a centred modal.
The desktop page must not change (it is his primary UI and every scratch_verify_* test targets
it), so this script post-processes the built file instead: same DATA, same render functions,
same drill-downs — plus a stylesheet and a small script that turn it into a phone app:

  - viewport-fit=cover + Apple home-screen meta (standalone, translucent status bar, title, icon)
  - the sidebar becomes a bottom tab bar (Today · Book · Calls · Risk · More) with a sheet for
    the other seven tabs; the last tab is remembered
  - every card header is a tap-to-collapse (state remembered), so a tab is an outline he opens
  - tables scroll sideways with the ticker column pinned; KPIs go 2-up; grids go 1-up
  - the drill-down modal becomes a bottom sheet with a 44-pt close target and backdrop-tap close
  - 16 px inputs (no iOS zoom), 44-pt tap targets, no hover states, safe-area padding

terminal_web.py serves this file to phones at `/` (desktop browsers still get the desktop file;
`/m` and `/desktop` force either). Nothing here reads or writes data — it is text surgery on the
built page, and it refuses to write if any anchor it relies on is missing (a silent half-mobile
page would be worse than the desktop one).
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "output" / "jarvis_dashboard.html"
DST = ROOT / "output" / "jarvis_dashboard_mobile.html"

VIEWPORT_OLD = '<meta name="viewport" content="width=device-width, initial-scale=1"/>'
VIEWPORT_NEW = ('<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover"/>\n'
                '<meta name="apple-mobile-web-app-capable" content="yes"/>\n'
                '<meta name="mobile-web-app-capable" content="yes"/>\n'
                '<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent"/>\n'
                '<meta name="apple-mobile-web-app-title" content="Jarvis"/>\n'
                '<meta name="theme-color" content="#05080d"/>\n'
                '<meta name="theme-color" media="(prefers-color-scheme: light)" content="#05080d"/>\n'
                '<meta name="theme-color" media="(prefers-color-scheme: dark)" content="#05080d"/>\n'
                '<meta name="format-detection" content="telephone=no"/>\n'
                '<link rel="apple-touch-icon" href="/apple-touch-icon.png"/>\n'
                '<link rel="manifest" href="/manifest.webmanifest"/>')

CSS = r"""
/* ── phone edition (mobile_dashboard.py) ── */
/* Edge-to-edge black: with no background on <html>, iOS paints the overscroll ("rubber band")
   area white and Safari tints its own toolbars from the page edge — the white bars he saw scrolling. */
html{-webkit-text-size-adjust:100%;background:var(--bg);overscroll-behavior:none}
body{font-size:14px;background:var(--bg);overscroll-behavior-y:none;padding-bottom:calc(66px + env(safe-area-inset-bottom));-webkit-tap-highlight-color:transparent;touch-action:manipulation}
/* app furniture must not behave like web furniture: no long-press callout, no selecting the chrome */
.mtab,.msheet,.topbar,.card>h3,.mbtn{-webkit-touch-callout:none;-webkit-user-select:none;user-select:none}
/* the one-time "make this an app" strip (Safari only; gone once installed or dismissed) */
.a2hs{position:relative;margin:10px 12px 0;display:none;
  background:var(--panel2);border:1px solid var(--accent);border-radius:12px;padding:11px 26px 11px 12px;
  font-size:12.5px;line-height:1.5;color:var(--text)}
.a2hs b{color:var(--accent)}
.a2hs .x{position:absolute;top:4px;right:6px;color:var(--muted);font-size:16px;padding:4px 6px;cursor:pointer}
@media (display-mode:standalone){.a2hs{display:none!important}}
.app{display:block;min-height:auto}
.sidebar{display:none}
.main{padding:0}
.topbar{padding:calc(10px + env(safe-area-inset-top)) 14px 8px;gap:8px 10px;align-items:flex-start;flex-wrap:wrap}
.topbar>div:first-child{flex:1;min-width:0}
.topbar h1{font-size:16px;letter-spacing:1.2px}
.topbar .sub{font-size:11.5px;line-height:1.35;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.mtop-actions{display:flex;gap:6px;flex:0 0 auto}
.mbtn{min-width:40px;min-height:40px;display:flex;align-items:center;justify-content:center;border:1px solid var(--border);border-radius:9px;color:var(--muted);font-size:17px;background:var(--panel);cursor:pointer}
.mbtn:active{background:var(--panel2);color:var(--text)}
.badges{flex-basis:100%;flex-wrap:nowrap;overflow-x:auto;border:none;border-radius:0;gap:6px;scrollbar-width:none;padding-bottom:2px}
.badges::-webkit-scrollbar{display:none}
.badge{border:1px solid var(--border)!important;border-radius:999px;padding:5px 10px;white-space:nowrap;font-size:10.5px;flex:0 0 auto}
#freshbar{margin:10px 12px 0!important}
.section{padding:12px 12px 28px}
.kpis{grid-template-columns:repeat(2,1fr)}
.kpi{padding:11px 12px}.kpi .big{font-size:20px}.kpi .spark{right:8px;bottom:8px;transform:scale(.8);transform-origin:bottom right}
.grid2,.grid2b,.sentcols,.mgrid{grid-template-columns:1fr;gap:12px}
.riskhead{flex-direction:column}.rscore{width:auto}
.rverdict{display:block;line-height:1.6}
.rghero{flex-direction:column}.rghero .blk{border-right:none;border-bottom:1px solid var(--border)}.rghero .blk:last-child{border-bottom:none}
.rgright{width:auto}.rgsig{min-width:0}.rgmid{min-width:0}
.card{margin-bottom:12px}
.card h3{position:relative;padding:12px 40px 12px 14px;font-size:11.5px;min-height:44px;cursor:pointer;user-select:none;-webkit-user-select:none;flex-wrap:wrap;gap:3px 8px;line-height:1.3}
.card h3::after{content:'\25BE';position:absolute;right:13px;top:50%;margin-top:-9px;color:var(--muted);font-size:14px;line-height:18px;transition:transform .15s}
.card.collapsed h3::after{transform:rotate(-90deg)}
.card.collapsed>*:not(h3){display:none!important}
.card h3 .muted{flex-basis:100%;font-size:10px;line-height:1.35;white-space:normal}
.card>div{overflow-x:auto;-webkit-overflow-scrolling:touch}
#perf,#donut{padding:12px}
table{font-size:12.5px}
th{font-size:9.5px;padding:9px 8px}td{padding:10px 8px;font-size:12.5px}
th:first-child,td:first-child{position:sticky;left:0;z-index:1;padding-left:12px;background:var(--panel);box-shadow:1px 0 0 var(--border)}
th:first-child{background:#0c1119}
tbody tr:hover{background:transparent}tbody tr:active{background:var(--accent-soft)}
.tn:hover,.nart:hover,.actrow:hover{border-color:var(--border)}
.tnames{grid-template-columns:1fr 1fr}
.themecard h4{font-size:15px}.themecard p{font-size:12px}
.actrow{padding:12px 13px}.acthd .tkr{font-size:15px}.actmeta{font-size:12px}
/* long free-text cells (the calls' thesis column) stay one line on the phone — the drill-down has the full text */
td[style*="white-space:normal"]{white-space:nowrap!important;max-width:220px!important;overflow:hidden;text-overflow:ellipsis}
.actcash input{font-size:16px;width:112px;padding:6px 8px}
input,select,textarea,button{font-size:16px}
.chip{padding:6px 10px;font-size:10px}
.rgind .nm{width:96px;font-size:11px}
.metrics{grid-template-columns:repeat(3,1fr)}
.facrow .fn{width:66px}
svg{max-width:100%;height:auto}
.modal{padding:0;align-items:flex-end}
.modal-card{width:100vw;max-width:100vw;max-height:calc(100dvh - 34px);border-radius:16px 16px 0 0;padding-bottom:env(safe-area-inset-bottom)}
.mh{padding:12px 14px;align-items:center}
.mh .x{font-size:28px;min-width:44px;min-height:44px;display:flex;align-items:center;justify-content:center;padding:0;border-radius:10px;background:var(--panel2)}
.mb{padding:14px 14px 24px;overflow-x:hidden}
.mgrid>div{min-width:0}
.mb table{display:block;overflow-x:auto;-webkit-overflow-scrolling:touch}
.mb .desc,.mb .nart .nt,.mb .nart .ns{overflow-wrap:anywhere}
.mb .smart .row{gap:8px}
.askj{font-size:12px}
/* bottom tab bar */
.mtab{position:fixed;left:0;right:0;bottom:0;z-index:40;display:flex;background:rgba(7,11,17,.94);backdrop-filter:blur(12px);-webkit-backdrop-filter:blur(12px);border-top:1px solid var(--border);padding:6px 4px calc(6px + env(safe-area-inset-bottom))}
.mtab a{position:relative;flex:1;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:3px;min-height:48px;color:var(--muted);font-size:9.5px;text-transform:uppercase;letter-spacing:.5px;border-radius:9px;cursor:pointer}
.mtab a .ic{font-size:18px;line-height:1}
.mtab a.active{color:var(--accent);background:var(--accent-soft)}
.mtab a .cnt{position:absolute;top:3px;left:calc(50% + 6px);font-size:8.5px;font-family:var(--mono);background:var(--accent);color:#04070b;border-radius:8px;padding:0 5px;font-weight:700;line-height:14px}
/* the 'More' sheet */
.msheet{position:fixed;inset:0;z-index:45;background:rgba(3,6,10,.72);display:none;align-items:flex-end;backdrop-filter:blur(2px)}
.msheet.open{display:flex}
.msheet .sh{width:100%;background:var(--panel);border-top:1px solid var(--border);border-radius:16px 16px 0 0;padding:10px 10px calc(14px + env(safe-area-inset-bottom));max-height:82dvh;overflow:auto}
.msheet .grab{width:38px;height:4px;border-radius:2px;background:#2a3648;margin:0 auto 10px}
.msheet .sh a{display:flex;align-items:center;gap:12px;padding:12px 12px;min-height:48px;border-radius:9px;font-size:13.5px;color:var(--text);cursor:pointer}
.msheet .sh a.active{background:var(--accent-soft);color:var(--accent)}
.msheet .sh a .ic{width:22px;text-align:center;font-size:16px;color:var(--accent)}
.msheet .sh a .navcount{margin-left:auto}
.msheet .meta{font-size:10.5px;color:var(--muted);padding:6px 12px 10px;line-height:1.6;border-bottom:1px solid var(--border);margin-bottom:6px;text-transform:uppercase;letter-spacing:.4px}
.msheet .meta b{color:var(--accent);font-family:var(--mono);text-transform:none;letter-spacing:0}
.msheet .row2{display:flex;gap:8px;padding:6px 8px 0}
.msheet .row2 a{flex:1;justify-content:center;border:1px solid var(--border);font-size:12px;min-height:42px;padding:8px}
"""

JS = r"""
<script>
(function(){
  var $=function(s){return document.querySelector(s);};
  var PRIMARY=['dashboard','book','calls','risk'];
  var ICON={dashboard:'▦',brief:'✉',regime:'◎',book:'▣',risk:'⚠',build:'⚒',calls:'⚑',ideas:'▲',puts:'▼',themes:'⏳',earnings:'⏲'};
  var SHORT={dashboard:'Today',book:'Book',calls:'Calls',risk:'Risk',ideas:'Longs',puts:'Puts',earnings:'Events',brief:'Brief',regime:'Regime',build:'Build',themes:'Themes'};
  var links=[];
  document.querySelectorAll('#nav a').forEach(function(a){
    var c=a.cloneNode(true); c.querySelectorAll('.ic,.navcount').forEach(function(x){x.remove();});
    var cnt=a.querySelector('.navcount');
    links.push({sec:a.dataset.sec,label:c.textContent.trim(),count:cnt?cnt.textContent:'',color:cnt?cnt.style.color:''});
  });
  function byId(sec){return links.filter(function(l){return l.sec===sec;})[0];}
  // bottom tab bar
  var bar=document.createElement('nav'); bar.className='mtab'; bar.id='mtab';
  bar.innerHTML=PRIMARY.map(function(sec){var l=byId(sec)||{label:sec};
      return '<a data-sec="'+sec+'"><span class="ic">'+(ICON[sec]||'')+'</span>'+(SHORT[sec]||l.label)+(l.count?'<span class="cnt" data-cnt="'+sec+'">'+l.count+'</span>':'')+'</a>';}).join('')
    +'<a data-sec="__more"><span class="ic">☰</span>More</a>';
  document.body.appendChild(bar);
  // the More sheet — every tab, with counts, plus build info and the desktop escape hatch
  var sheet=document.createElement('div'); sheet.className='msheet'; sheet.id='msheet';
  sheet.innerHTML='<div class="sh"><div class="grab"></div><div class="meta">Jarvis Terminal · built <b>'+(DATA.generated_at||'')+'</b> · scored <b>'+(DATA.scored_date||'')+'</b><br>served live from the droplet</div>'
    +links.map(function(l){return '<a data-sec="'+l.sec+'"><span class="ic">'+(ICON[l.sec]||'')+'</span>'+l.label+(l.count?'<span class="navcount" style="color:'+l.color+'">'+l.count+'</span>':'')+'</a>';}).join('')
    +'<div class="row2"><a onclick="TABS.reload()">↻ Reload</a><a onclick="mExpandAll()">Expand all</a><a onclick="mCollapseAll()">Collapse all</a><a href="/desktop">Desktop view</a></div></div>';
  document.body.appendChild(sheet);
  sheet.addEventListener('click',function(e){ if(e.target===sheet) sheet.classList.remove('open'); });
  function setActive(sec){
    document.querySelectorAll('#mtab a').forEach(function(a){a.classList.toggle('active',a.dataset.sec===sec);});
    document.querySelectorAll('#msheet a[data-sec]').forEach(function(a){a.classList.toggle('active',a.dataset.sec===sec);});
    var more=document.querySelector('#mtab a[data-sec="__more"]'); if(more) more.classList.toggle('active',PRIMARY.indexOf(sec)<0);
  }
  var _nav=window.nav;
  window.nav=function(sec){ _nav(sec); setActive(sec); sheet.classList.remove('open'); window.scrollTo(0,0);
    try{localStorage.setItem('jm.tab',sec);}catch(e){} };
  document.querySelectorAll('#mtab a, #msheet a[data-sec]').forEach(function(a){
    a.addEventListener('click',function(){ if(a.dataset.sec==='__more'){sheet.classList.toggle('open');} else {window.nav(a.dataset.sec);} });
  });
  // topbar: reload + tabs buttons (the sidebar's footer is gone)
  var tb=document.querySelector('.topbar');
  if(tb){var act=document.createElement('div');act.className='mtop-actions';
    act.innerHTML='<div class="mbtn" title="Reload" onclick="TABS.reload()">↻</div><div class="mbtn" title="All tabs" onclick="document.getElementById(\'msheet\').classList.toggle(\'open\')">☰</div>';
    var badges=tb.querySelector('.badges'); tb.insertBefore(act,badges);}
  // collapsible cards — every .card with a header. State survives reloads.
  var KEY='jm.collapsed'; var closed={}; try{closed=JSON.parse(localStorage.getItem(KEY)||'{}')||{};}catch(e){}
  function cardKey(card,h3){var sec=card.closest('.section'); return (sec?sec.id:'')+'|'+h3.textContent.trim().slice(0,40);}
  function save(){try{localStorage.setItem(KEY,JSON.stringify(closed));}catch(e){}}
  function wire(){
    document.querySelectorAll('.card').forEach(function(card){
      var h3=card.querySelector(':scope > h3'); if(!h3||h3.dataset.mwired) return; h3.dataset.mwired='1';
      var k=cardKey(card,h3); if(closed[k]) card.classList.add('collapsed');
      h3.addEventListener('click',function(e){ if(e.target.closest('.chips,.chip,a,button,input,select')) return;
        card.classList.toggle('collapsed'); if(card.classList.contains('collapsed')) closed[k]=1; else delete closed[k]; save(); });
    });
  }
  window.mExpandAll=function(){document.querySelectorAll('.card.collapsed').forEach(function(c){c.classList.remove('collapsed');}); closed={}; save(); sheet.classList.remove('open');};
  window.mCollapseAll=function(){document.querySelectorAll('.section.active .card').forEach(function(c){var h=c.querySelector(':scope > h3'); if(!h) return; c.classList.add('collapsed'); closed[cardKey(c,h)]=1;}); save(); sheet.classList.remove('open');};
  wire(); new MutationObserver(function(){wire();}).observe(document.querySelector('.main')||document.body,{childList:true,subtree:true});
  // drill-down: tap the backdrop to close
  var modal=$('#modal'); if(modal) modal.addEventListener('click',function(e){ if(e.target===modal) closeModal(); });
  // the freshness banner's button says "from disk" (a laptop phrase); on the phone it is a reload from the droplet
  setInterval(function(){var b=document.querySelector('#freshbar button'); if(b&&/disk/.test(b.textContent)) b.textContent='Reload';},800);
  // remember the tab; deep links win (?tab=book · ?tk=NVDA opens a drill-down · ?more=1 opens the sheet)
  var q={}; try{location.search.replace(/^\?/,'').split('&').forEach(function(p){var kv=p.split('='); if(kv[0]) q[kv[0]]=decodeURIComponent(kv[1]||'');});}catch(e){}
  var last=null; try{last=localStorage.getItem('jm.tab');}catch(e){}
  var want=q.tab||last;
  if(want&&document.getElementById('sec-'+want)) window.nav(want); else setActive('dashboard');
  if(q.tk){try{openModal(q.tk.toUpperCase());}catch(e){}}
  if(q.more){sheet.classList.add('open');}
  // ── app behaviour, not web behaviour ─────────────────────────────────────────────
  // BACK (the iOS edge-swipe, the Android button) closes the drill-down or the More sheet
  // instead of leaving the terminal. Each open pushes exactly one history entry.
  function anyOpen(){var m=$('#modal'); return (m&&m.classList.contains('open'))||sheet.classList.contains('open');}
  function closeTop(){var m=$('#modal');
    if(m&&m.classList.contains('open')){try{closeModal();}catch(e){m.classList.remove('open');} return true;}
    if(sheet.classList.contains('open')){sheet.classList.remove('open'); return true;} return false;}
  var _pushed=false;
  function syncHistory(){
    if(anyOpen()&&!_pushed){_pushed=true; try{history.pushState({jm:1},'');}catch(e){}}
    else if(!anyOpen()&&_pushed){_pushed=false;}
  }
  window.addEventListener('popstate',function(){ _pushed=false; closeTop(); });
  new MutationObserver(syncHistory).observe(document.body,{attributes:true,subtree:true,attributeFilter:['class']});
  // A link off the terminal opens outside it, so the app never turns into a browser tab he is stuck in.
  document.addEventListener('click',function(e){var a=e.target.closest&&e.target.closest('a[href^="http"]');
    if(a&&a.host!==location.host){a.target='_blank'; a.rel='noopener';}},true);
  // In Safari (not installed): one dismissible line saying how to go full-screen. This is the only
  // cure for the white bars — they belong to the browser, not to the page.
  try{
    var installed=window.navigator.standalone===true||(window.matchMedia&&window.matchMedia('(display-mode: standalone)').matches);
    var hidden=localStorage.getItem('jm.a2hs')==='off';
    if(!installed&&!hidden){
      var ios=/iPhone|iPad|iPod/.test(navigator.userAgent);
      var tip=document.createElement('div'); tip.className='a2hs'; tip.style.display='block';
      // in the flow, at the very top: a nudge must never sit on top of YOUR MOVE TODAY
      tip.innerHTML='<span class="x">&#10005;</span><b>Make this the app.</b> '+(ios
        ? 'Tap <b>Share</b> (box with an arrow) &rarr; <b>Add to Home Screen</b>, then open Jarvis from that icon. The white Safari bars go away.'
        : 'Use the browser menu\'s <b>Install app</b> / <b>Add to Home screen</b>, then open Jarvis from that icon.');
      var tbar=document.querySelector('.topbar'); var host=(tbar&&tbar.parentNode)||document.querySelector('.main')||document.body;
      host.insertBefore(tip, tbar?tbar.nextSibling:host.firstChild);
      tip.querySelector('.x').addEventListener('click',function(){tip.remove(); try{localStorage.setItem('jm.a2hs','off');}catch(e){}});
    }
  }catch(e){}
})();
</script>
"""


def build(src: Path = SRC, dst: Path = DST) -> Path:
    html = src.read_text(encoding="utf-8")
    anchors = {"viewport": VIEWPORT_OLD, "style end": "</style></head>", "render call": "render();TABS.banner();\n</script>",
               "nav": 'id="nav"', "modal": 'id="modal"', "topbar": 'class="topbar"'}
    missing = [k for k, v in anchors.items() if v not in html]
    if missing:
        raise SystemExit(f"mobile_dashboard: desktop page anchors missing ({', '.join(missing)}) — not writing a half-mobile page")
    html = html.replace(VIEWPORT_OLD, VIEWPORT_NEW, 1)
    html = html.replace("<title>Jarvis Terminal</title>", "<title>Jarvis</title>", 1)
    html = html.replace("</style></head>", CSS + "</style></head>", 1)
    html = html.replace("render();TABS.banner();\n</script>", "render();TABS.banner();\n</script>" + JS, 1)
    dst.write_text(html, encoding="utf-8")
    return dst


def main() -> int:
    if not SRC.exists():
        print(f"mobile_dashboard: {SRC} missing — build the desktop dashboard first")
        return 1
    out = build()
    print(f"mobile_dashboard: {out} ({out.stat().st_size // 1024} KB) from {SRC.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
