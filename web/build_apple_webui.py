#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""
build_apple_webui.py - Generate zero-CDN Apple HIG Web UI for Wyze Bulb Cam (T41NQ Thingino GPL):
  - web/index.html   (Unified Apple HIG SPA: Live View, E26 Bulb Dimmer, IR, Siren, Fuss-Cam 3-Step UDCP v1, Wi-Fi, System, Debug)
  - web/setup.html   (Apple HIG Captive First-Boot Setup Wizard + WIFI: QR Import)
  - web/docs.html    (Apple HIG Interactive OpenAPI 3.0.3 Swagger Explorer)
  - web/openapi.json (OpenAPI 3.0.3 specification matching /api/* 1-to-1)

Design system matches C:\\cctv_lightblub\\open_ak3918_fw (Apple Human Interface Guidelines):
  - Shared light/dark semantic tokens (#F2F2F7/#000000 canvas, #FFFFFF/#1C1C1E cards,
    #007AFF/#0A84FF accent, #34C759/#30D158 switches, #D70015 WCAG AA danger)
  - Frosted-glass sticky header & 4-tab mobile bottom bar, grouped desktop Settings sidebar
  - Inset grouped lists with 1px hairlines, SF squircle icon tiles, >=44px touch targets,
    >=16px mobile touch inputs (no iOS zoom), prefers-reduced-motion, inset focus rings
  - 100% offline / zero external CDN URLs.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

WEB_OUT = Path(__file__).resolve().parent

UNIFIED_TZ_JS = (
    "const TZ = {\n"
    "  'UTC': 'UTC0', 'America/New_York': 'EST5EDT,M3.2.0,M11.1.0', 'America/Chicago': 'CST6CDT,M3.2.0,M11.1.0',\n"
    "  'America/Denver': 'MST7MDT,M3.2.0,M11.1.0', 'America/Phoenix': 'MST7', 'America/Los_Angeles': 'PST8PDT,M3.2.0,M11.1.0',\n"
    "  'America/Anchorage': 'AKST9AKDT,M3.2.0,M11.1.0', 'Pacific/Honolulu': 'HST10', 'America/Toronto': 'EST5EDT,M3.2.0,M11.1.0',\n"
    "  'America/Vancouver': 'PST8PDT,M3.2.0,M11.1.0', 'America/Halifax': 'AST4ADT,M3.2.0,M11.1.0',\n"
    "  'America/Mexico_City': 'CST6', 'America/Sao_Paulo': '<-03>3',\n"
    "  'Europe/London': 'GMT0BST,M3.5.0/1,M10.5.0', 'Europe/Dublin': 'IST-1GMT0,M10.5.0,M3.5.0/1',\n"
    "  'Europe/Paris': 'CET-1CEST,M3.5.0,M10.5.0/3', 'Europe/Berlin': 'CET-1CEST,M3.5.0,M10.5.0/3',\n"
    "  'Europe/Madrid': 'CET-1CEST,M3.5.0,M10.5.0/3', 'Europe/Rome': 'CET-1CEST,M3.5.0,M10.5.0/3',\n"
    "  'Europe/Amsterdam': 'CET-1CEST,M3.5.0,M10.5.0/3', 'Europe/Stockholm': 'CET-1CEST,M3.5.0,M10.5.0/3',\n"
    "  'Europe/Warsaw': 'CET-1CEST,M3.5.0,M10.5.0/3', 'Europe/Athens': 'EET-2EEST,M3.5.0/3,M10.5.0/4',\n"
    "  'Europe/Istanbul': '<+03>-3', 'Asia/Dubai': '<+04>-4', 'Asia/Kolkata': 'IST-5:30',\n"
    "  'Asia/Bangkok': '<+07>-7', 'Asia/Singapore': '<+08>-8', 'Asia/Hong_Kong': 'HKT-8', 'Asia/Shanghai': 'CST-8',\n"
    "  'Asia/Taipei': 'CST-8', 'Asia/Manila': 'PST-8', 'Asia/Seoul': 'KST-9', 'Asia/Tokyo': 'JST-9',\n"
    "  'Australia/Perth': 'AWST-8', 'Australia/Brisbane': 'AEST-10', 'Australia/Sydney': 'AEST-10AEDT,M10.1.0,M4.1.0/3',\n"
    "  'Australia/Melbourne': 'AEST-10AEDT,M10.1.0,M4.1.0/3', 'Pacific/Auckland': 'NZST-12NZDT,M9.5.0,M4.1.0/3'\n"
    "};"
)

FAVICON_DATA_URI = (
    "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='-3 -3 30 30'%3E"
    "%3Crect x='-3' y='-3' width='30' height='30' rx='7' fill='%23007AFF'/%3E"
    "%3Cg fill='none' stroke='%23fff' stroke-width='1.9' stroke-linecap='round' stroke-linejoin='round'%3E"
    "%3Cpath d='M9 18h6M10 21h4M12 3a6 6 0 0 0-3.5 10.9c.6.5 1 1.2 1 2.1h5c0-.9.4-1.6 1-2.1A6 6 0 0 0 12 3z'/%3E"
    "%3C/g%3E%3C/svg%3E"
)

APPLE_CSS = """
:root{
  color-scheme:light dark;
  --bg:#F2F2F7;--card:#FFFFFF;--fill:#E9E9EE;--text:#1C1C1E;--sub:#6E6E73;
  --sep:rgba(60,60,67,.18);--accent:#007AFF;--link:#0066CC;--tint:rgba(0,122,255,.12);
  --green:#34C759;--greentext:#1E7A35;--greentint:rgba(52,199,89,.14);
  --warn:#B25000;--onwarn:#FFFFFF;--warntint:rgba(178,80,0,.11);
  --red:#D70015;--redbtn:#D70015;--redtint:rgba(215,0,21,.11);
  --bar:rgba(248,248,250,.86);--side:#EBEBEF;--code:#F2F2F7;
  --segbg:#E3E3E8;--segsel:#FFFFFF;--sheet:rgba(250,250,252,.98);
  --scrim:rgba(0,0,0,.32);--tiledark:#3A3A3C;--ring:rgba(0,122,255,.55);
}
@media (prefers-color-scheme:dark){
  :root{
    --bg:#000000;--card:#1C1C1E;--fill:#2C2C2E;--text:#F5F5F7;--sub:#98989F;
    --sep:rgba(84,84,88,.55);--accent:#0A84FF;--link:#0A84FF;--tint:rgba(10,132,255,.18);
    --green:#30D158;--greentext:#30D158;--greentint:rgba(48,209,88,.18);
    --warn:#FF9F0A;--onwarn:#000000;--warntint:rgba(255,159,10,.15);
    --red:#FF453A;--redbtn:#D70015;--redtint:rgba(255,69,58,.16);
    --bar:rgba(22,22,24,.86);--side:#1C1C1E;--code:#111113;
    --segbg:#2C2C2E;--segsel:#636366;--sheet:rgba(44,44,46,.98);
    --scrim:rgba(0,0,0,.5);--tiledark:#48484A;--ring:rgba(10,132,255,.65);
  }
}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--text);font:16px/1.38 -apple-system,BlinkMacSystemFont,"SF Pro Text","Segoe UI",system-ui,sans-serif;-webkit-font-smoothing:antialiased}
h1,h2,h3,p,ul,ol{margin:0}
button,input,select,textarea{font:inherit;color:inherit}
a{color:var(--link)}
[hidden]{display:none!important}
:focus-visible{outline:3px solid var(--ring);outline-offset:2px}
code{font-family:ui-monospace,"SF Mono",Menlo,Consolas,monospace;font-size:.88em;padding:1px 5px;border-radius:5px;background:var(--fill);color:var(--text)}
.sr-only{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
.ic{width:20px;height:20px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round;flex:none}
.app{display:flex;min-height:100vh}
.sidebar{display:none}
.main{flex:1;min-width:0;padding-bottom:calc(82px + env(safe-area-inset-bottom))}
.topbar{position:sticky;top:0;z-index:20;display:flex;align-items:center;justify-content:space-between;gap:12px;min-height:54px;padding:8px 16px;background:var(--bar);-webkit-backdrop-filter:saturate(180%) blur(20px);backdrop-filter:saturate(180%) blur(20px);border-bottom:1px solid var(--sep)}
.topbrand{display:flex;align-items:center;gap:10px;min-width:0}
.pill{display:inline-flex;align-items:center;gap:6px;padding:4px 10px;border-radius:999px;font-size:12.5px;font-weight:600;background:var(--fill);color:var(--sub);white-space:nowrap}
.pill.ok{background:var(--greentint);color:var(--greentext)}
.pill.warn{background:var(--warntint);color:var(--warn)}
.pill.err{background:var(--redtint);color:var(--red)}
.dot{width:8px;height:8px;border-radius:50%;background:currentColor}
.wrap{max-width:760px;margin:0 auto;padding:16px 16px 28px;display:flex;flex-direction:column;gap:20px}
.large{font-size:30px;line-height:36px;font-weight:700;letter-spacing:-.02em}
.subhead{font-size:14px;color:var(--sub);margin-top:4px}
.hdr{font-size:12.5px;font-weight:600;color:var(--sub);text-transform:uppercase;letter-spacing:.035em;padding:0 16px 7px}
.foot{font-size:13px;line-height:1.4;color:var(--sub);padding:7px 16px 0}
.group{background:var(--card);border-radius:12px;overflow:hidden}
.cell{position:relative;display:flex;align-items:center;gap:12px;min-height:46px;padding:10px 16px}
.cell.col{flex-direction:column;align-items:stretch;gap:8px}
.cell+.cell::before,.rowbtn+.cell::before,.cell+.rowbtn::before,.rowbtn+.rowbtn::before{content:"";position:absolute;top:0;right:0;left:16px;border-top:1px solid var(--sep)}
.icons>.cell+.cell::before,.icons>.rowbtn+.rowbtn::before,.icons>.cell+.rowbtn::before,.icons>.rowbtn+.cell::before{left:58px}
.rowbtn{position:relative;display:flex;align-items:center;gap:12px;width:100%;min-height:48px;padding:10px 16px;border:0;background:transparent;text-align:left;cursor:pointer;transition:background .12s;text-decoration:none;color:var(--text)}
.rowbtn:hover{background:rgba(127,127,127,.08)}
.rowbtn:active{background:rgba(127,127,127,.14)}
.rowbtn.red{color:var(--red)}
.grow{flex:1;min-width:0}
.lbl{font-size:16px;line-height:22px;font-weight:400}
.desc{font-size:13px;line-height:18px;color:var(--sub);margin-top:1px}
.val{font-size:15px;color:var(--sub);text-align:right;font-variant-numeric:tabular-nums}
.tile{width:30px;height:30px;border-radius:7px;display:flex;align-items:center;justify-content:center;color:#FFFFFF;flex:none}
.tile .ic{width:17px;height:17px}
.field{flex:1;min-width:0;border:0;background:transparent;font-size:16px;line-height:22px;color:var(--text);text-align:right;padding:4px 0}
.field.left{text-align:left}
.field::placeholder{color:var(--sub);opacity:1}
.field:focus{color:var(--link);outline:none}
.field:focus-visible{outline:3px solid var(--ring);outline-offset:-1px;border-radius:6px}
select.field{appearance:none;-webkit-appearance:none;cursor:pointer;text-align-last:right;margin-left:auto;max-width:64%}
textarea.codein{width:100%;min-height:110px;padding:10px 12px;border:1px solid var(--sep);border-radius:10px;background:var(--code);font:12.5px/1.45 ui-monospace,"SF Mono",Menlo,Consolas,monospace;color:var(--text);resize:vertical}
.sw{position:relative;width:51px;height:31px;border-radius:16px;border:0;padding:0;background:var(--fill);flex:none;cursor:pointer;transition:background .2s}
.sw::after{content:"";position:absolute;top:2px;left:2px;width:27px;height:27px;border-radius:50%;background:#FFFFFF;box-shadow:0 3px 8px rgba(0,0,0,.15),0 1px 1px rgba(0,0,0,.16);transition:left .2s}
.sw.on{background:var(--green)}
.sw.on::after{left:22px}
.seg{display:inline-flex;background:var(--segbg);padding:2px;border-radius:9px;gap:2px}
.seg button{border:0;background:transparent;color:var(--text);padding:6px 12px;min-height:34px;border-radius:7px;font-size:13.5px;font-weight:600;cursor:pointer;transition:background .15s}
@media (pointer:coarse){.seg button{min-height:44px}}
.seg button[aria-pressed="true"]{background:var(--segsel);box-shadow:0 1px 3px rgba(0,0,0,.14)}
.btn{display:inline-flex;align-items:center;justify-content:center;gap:7px;width:100%;min-height:48px;margin-top:10px;border:0;border-radius:12px;background:var(--accent);color:#FFFFFF;font-size:16px;font-weight:600;cursor:pointer;text-decoration:none;transition:filter .15s,transform .08s,opacity .15s}
.btn:not(:disabled):hover{filter:brightness(1.06)}
.btn:not(:disabled):active{transform:scale(.985)}
.btn:disabled{opacity:.48;cursor:default}
.btn.sm{width:auto;min-height:38px;margin-top:0;padding:0 14px;font-size:14px;border-radius:10px}
.btn.sec{background:var(--fill);color:var(--text)}
.btn.danger{background:var(--redbtn);color:#FFFFFF}
.btn.plain{background:transparent;color:var(--red);min-height:44px;margin-top:4px}
.btnrow{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.stage{position:relative;width:100%;aspect-ratio:16/9;max-height:520px;background:#0A0A0C;border-radius:14px;overflow:hidden;display:flex;align-items:center;justify-content:center}
.stage img,.stage video{width:100%;height:100%;object-fit:contain;display:block;background:#000}
.stage svg.aioverlay{position:absolute;left:0;top:0;width:100%;height:100%;pointer-events:none;z-index:2;overflow:visible}
.livebadge{position:absolute;top:10px;left:10px;z-index:3;display:inline-flex;align-items:center;gap:6px;padding:4px 10px;border-radius:999px;font-size:12px;font-weight:600;color:#FFFFFF;background:rgba(28,28,30,.72);-webkit-backdrop-filter:blur(12px);backdrop-filter:blur(12px);pointer-events:none}
.aibadge{position:absolute;top:10px;right:10px;z-index:3;display:inline-flex;align-items:center;gap:6px;padding:4px 10px;border-radius:999px;font-size:12px;font-weight:600;color:#FFFFFF;background:rgba(28,28,30,.72);-webkit-backdrop-filter:blur(12px);backdrop-filter:blur(12px);pointer-events:none;font-variant-numeric:tabular-nums}
.aibadge .dot{color:#30D158}
.aibadge.det .dot{color:#FF9F0A}
.btn.sm.sec[aria-pressed="true"]{background:var(--tint);color:var(--link)}
.livebadge.live .dot{color:#30D158}
.livebadge.warn .dot{color:#FF9F0A}
.livebadge.err .dot{color:#FF453A}
.stagebar{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px;padding:12px 14px;border-top:1px solid var(--sep)}
.rangewrap{display:flex;align-items:center;gap:12px;width:100%}
.rangewrap input[type=range]{flex:1;accent-color:var(--accent);min-height:36px}
.banner{display:flex;gap:10px;align-items:flex-start;padding:12px 14px;border-radius:12px;background:var(--warntint);color:var(--warn);font-size:14.5px;line-height:20px;font-weight:500}
.banner.good{background:var(--greentint);color:var(--greentext)}
.banner.err{background:var(--redtint);color:var(--red)}
.codebox{padding:10px 12px;border-radius:10px;background:var(--code);font:12px/1.5 ui-monospace,"SF Mono",Menlo,Consolas,monospace;color:var(--text);white-space:pre-wrap;overflow-wrap:anywhere;max-height:240px;overflow:auto;font-variant-numeric:tabular-nums}
.tagbadge{display:inline-flex;align-items:center;padding:3px 8px;border-radius:6px;font-size:11.5px;font-weight:600;background:var(--tint);color:var(--link)}
.tagbadge.good{background:var(--greentint);color:var(--greentext)}
.tagbadge.warn{background:var(--warntint);color:var(--warn)}
.chips{display:flex;flex-wrap:wrap;gap:6px}
.steps{list-style:none;padding:0}
.step{position:relative;display:flex;gap:12px;padding:12px 16px;font-size:14.5px;line-height:20px}
.step+.step::before{content:"";position:absolute;top:0;right:0;left:54px;border-top:1px solid var(--sep)}
.stepn{width:26px;height:26px;border-radius:50%;background:var(--tint);color:var(--link);display:flex;align-items:center;justify-content:center;font-size:13px;font-weight:700;flex:none}
.toast{position:fixed;left:50%;bottom:calc(84px + env(safe-area-inset-bottom));transform:translateX(-50%) translateY(16px);opacity:0;pointer-events:none;background:#1C1C1E;color:#FFFFFF;padding:10px 16px;border-radius:999px;font-size:14px;font-weight:600;box-shadow:0 8px 24px rgba(0,0,0,.28);z-index:50;transition:opacity .2s,transform .2s}
.toast.show{opacity:1;transform:translateX(-50%) translateY(0)}
.tabbar{position:fixed;left:0;right:0;bottom:0;z-index:25;display:grid;grid-template-columns:repeat(4,minmax(0,1fr));padding:6px 6px calc(6px + env(safe-area-inset-bottom));background:var(--bar);-webkit-backdrop-filter:saturate(180%) blur(20px);backdrop-filter:saturate(180%) blur(20px);border-top:1px solid var(--sep)}
.tab{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:3px;min-height:48px;color:var(--sub);text-decoration:none;font-size:11px;font-weight:600;border-radius:10px}
.tab.active{color:var(--accent)}
.tab .ic{width:22px;height:22px}
@media (pointer:coarse){input,select,textarea{font-size:16px!important}.btn.sm{min-height:44px}}
@media (prefers-reduced-motion:reduce){.sw,.sw::after,.btn,.rowbtn,.toast{transition:none}}
@media (min-width:900px){
  .tabbar{display:none}
  .main{padding-bottom:36px}
  .sidebar{display:flex;flex-direction:column;width:264px;flex:none;background:var(--side);border-right:1px solid var(--sep);padding:18px 12px;gap:14px;position:sticky;top:0;height:100vh;overflow-y:auto}
  .sidehead{display:flex;align-items:center;gap:10px;padding:4px 8px}
  .navsec{font-size:11px;font-weight:600;color:var(--sub);text-transform:uppercase;letter-spacing:.05em;padding:12px 10px 4px}
  .navsec:first-child{padding-top:2px}
  .nav{display:flex;align-items:center;gap:10px;min-height:40px;padding:0 10px;border-radius:9px;color:var(--text);text-decoration:none;font-size:14.5px;font-weight:500;transition:background .12s}
  .nav:hover{background:rgba(127,127,127,.1)}
  .nav.active{background:var(--accent);color:#FFFFFF}
  .nav.active .tile{background:rgba(255,255,255,.22)!important}
  .toast{bottom:24px}
}
"""

SVG_SPRITE = """
<svg width="0" height="0" style="position:absolute" aria-hidden="true">
  <symbol id="i-bulb" viewBox="0 0 24 24"><path d="M9 18h6M10 21h4M12 3a6 6 0 0 0-3.5 10.9c.6.5 1 1.2 1 2.1h5c0-.9.4-1.6 1-2.1A6 6 0 0 0 12 3z"/></symbol>
  <symbol id="i-video" viewBox="0 0 24 24"><rect x="2.5" y="6.5" width="13" height="11" rx="2.5"/><path d="M15.5 10.5l5-3v9l-5-3z"/></symbol>
  <symbol id="i-sliders" viewBox="0 0 24 24"><path d="M4 7h16M4 17h16M9 4v6M15 14v6"/></symbol>
  <symbol id="i-cloud" viewBox="0 0 24 24"><path d="M6.5 18.5h11a4 4 0 0 0 .8-7.9A5.5 5.5 0 0 0 7.7 9 3.8 3.8 0 0 0 6.5 18.5z"/></symbol>
  <symbol id="i-wifi" viewBox="0 0 24 24"><path d="M2.5 9a14 14 0 0 1 19 0M6 12.8a9 9 0 0 1 12 0M9.5 16.5a4 4 0 0 1 5 0"/><circle cx="12" cy="19.5" r="1" fill="currentColor"/></symbol>
  <symbol id="i-net" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c2.5 2.7 3.8 5.7 3.8 9s-1.3 6.3-3.8 9c-2.5-2.7-3.8-5.7-3.8-9S9.5 5.7 12 3z"/></symbol>
  <symbol id="i-clock" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3.5 2"/></symbol>
  <symbol id="i-lock" viewBox="0 0 24 24"><rect x="5" y="10.5" width="14" height="10" rx="2.5"/><path d="M8 10.5V8a4 4 0 0 1 8 0v2.5"/></symbol>
  <symbol id="i-term" viewBox="0 0 24 24"><rect x="3" y="4.5" width="18" height="15" rx="2.5"/><path d="M7.5 10l3 2.5-3 2.5M12.5 15h4"/></symbol>
  <symbol id="i-chip" viewBox="0 0 24 24"><rect x="6.5" y="6.5" width="11" height="11" rx="2"/><path d="M9 3v3.5M15 3v3.5M9 17.5V21M15 17.5V21M3 9h3.5M3 15h3.5M17.5 9H21M17.5 15H21"/></symbol>
  <symbol id="i-pulse" viewBox="0 0 24 24"><path d="M3 12h4l2.5-6 4 12 2.5-6H21"/></symbol>
  <symbol id="i-book" viewBox="0 0 24 24"><path d="M4.5 5.5A2.5 2.5 0 0 1 7 3h12.5v17H7a2.5 2.5 0 0 0-2.5 2.5z"/><path d="M7 17.5h12.5"/></symbol>
  <symbol id="i-bell" viewBox="0 0 24 24"><path d="M6 16.5h12l-1.5-2.5V10a4.5 4.5 0 0 0-9 0v4zM10 19a2 2 0 0 0 4 0"/></symbol>
  <symbol id="i-moon" viewBox="0 0 24 24"><path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z"/></symbol>
  <symbol id="i-alert" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 7.5V13M12 16.4v.2"/></symbol>
  <symbol id="i-check" viewBox="0 0 24 24"><path d="M5 12.5l4.5 4.5L19 7.5"/></symbol>
  <symbol id="i-next" viewBox="0 0 24 24"><path d="M9 5l7 7-7 7"/></symbol>
  <symbol id="i-eye" viewBox="0 0 24 24"><path d="M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12z"/><circle cx="12" cy="12" r="3"/></symbol>
  <symbol id="i-down" viewBox="0 0 24 24"><path d="M6 9l6 6 6-6"/></symbol>
  <symbol id="i-mic" viewBox="0 0 24 24"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5.5 11a6.5 6.5 0 0 0 13 0M12 17.5V21M9 21h6"/></symbol>
</svg>
"""


def build_index_html() -> str:
    tpl = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="color-scheme" content="light dark">
<title>Wyze Bulb Cam · Thingino GPL</title>
<link rel="icon" href="__FAVICON__">
<style>__APPLE_CSS__</style>
</head>
<body>
__SVG_SPRITE__
<div class="app">
  <aside class="sidebar" aria-label="Settings Navigation">
    <div class="sidehead">
      <span class="tile" style="width:36px;height:36px;border-radius:9px;background:#007AFF"><svg class="ic" aria-hidden="true"><use href="#i-bulb"/></svg></span>
      <div class="grow">
        <p id="side_name" style="font-size:15px;font-weight:700">Wyze Bulb Cam</p>
        <p id="side_sub" style="font-size:12px;color:var(--sub)">T41NQ · Thingino GPL</p>
      </div>
    </div>
    <nav aria-label="Sections" style="display:flex;flex-direction:column;gap:2px">
      <p class="navsec">Camera &amp; Lighting</p>
      <a class="nav" href="#live" data-route="live"><span class="tile" style="background:#007AFF"><svg class="ic" aria-hidden="true"><use href="#i-video"/></svg></span>Live View &amp; Bulb</a>
      <a class="nav" href="#camera" data-route="camera"><span class="tile" style="background:#FF9500"><svg class="ic" aria-hidden="true"><use href="#i-bulb"/></svg></span>Camera &amp; Lighting</a>
      <p class="navsec">Connectivity</p>
      <a class="nav" href="#fusscam" data-route="fusscam"><span class="tile" style="background:#0A84FF"><svg class="ic" aria-hidden="true"><use href="#i-cloud"/></svg></span>Fuss-Cam Cloud</a>
      <a class="nav" href="#wifi" data-route="wifi"><span class="tile" style="background:#007AFF"><svg class="ic" aria-hidden="true"><use href="#i-wifi"/></svg></span>Wi-Fi</a>
      <a class="nav" href="#ip" data-route="ip"><span class="tile" style="background:#34C759"><svg class="ic" aria-hidden="true"><use href="#i-net"/></svg></span>IP Address</a>
      <p class="navsec">Security &amp; System</p>
      <a class="nav" href="#time" data-route="time"><span class="tile" style="background:#636366"><svg class="ic" aria-hidden="true"><use href="#i-clock"/></svg></span>Time</a>
      <a class="nav" href="#password" data-route="password"><span class="tile" style="background:#636366"><svg class="ic" aria-hidden="true"><use href="#i-lock"/></svg></span>Password</a>
      <a class="nav" href="#ssh" data-route="ssh"><span class="tile" style="background:#3A3A3C"><svg class="ic" aria-hidden="true"><use href="#i-term"/></svg></span>Remote Access</a>
      <a class="nav" href="#system" data-route="system"><span class="tile" style="background:#5856D6"><svg class="ic" aria-hidden="true"><use href="#i-chip"/></svg></span>System</a>
      <a class="nav" href="#debug" data-route="debug"><span class="tile" style="background:#C04F0A"><svg class="ic" aria-hidden="true"><use href="#i-pulse"/></svg></span>Debug</a>
      <a class="nav" href="/docs"><span class="tile" style="background:#30B0C7"><svg class="ic" aria-hidden="true"><use href="#i-book"/></svg></span>API Docs</a>
    </nav>
  </aside>

  <main class="main">
    <header class="topbar">
      <div class="topbrand">
        <span class="tile" style="background:#007AFF"><svg class="ic" aria-hidden="true"><use href="#i-bulb"/></svg></span>
        <div class="grow">
          <p id="top_title" style="font-size:16px;font-weight:700;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">Live View &amp; Bulb</p>
        </div>
      </div>
      <div class="btnrow">
        <span id="status_pill" class="pill ok"><span class="dot"></span><span id="status_txt">Air-Gapped LAN</span></span>
      </div>
    </header>

    <div class="wrap">
      <div id="auth_banner" class="banner err" role="alert" hidden style="margin-bottom:14px">
        <svg class="ic" aria-hidden="true"><use href="#i-lock"/></svg>
        <div class="grow">
          <strong>Sign-in required:</strong> Your session needs HTTP Basic Auth credentials.
        </div>
        <button class="btn sm" type="button" id="btn_auth_reload">Sign In</button>
      </div>
      <!-- LIVE VIEW & E26 BULB -->
      <section id="p_live" data-page="live">
        <div>
          <h1 class="large" id="cam_name">Wyze Bulb Cam</h1>
          <p class="subhead" id="cam_meta">Ingenic T41NQ · GC3003A · ATBM6062S · Zero Vendor Cloud</p>
        </div>

        <div class="group" style="margin-top:14px">
          <div class="stage" id="live_stage">
            <span id="live_badge" class="livebadge warn"><span class="dot"></span><span id="live_badge_txt">Connecting H.264…</span></span>
            <span id="ai_stage_badge" class="aibadge" hidden><span class="dot"></span><span id="ai_stage_badge_txt">AI Live</span></span>
            <video id="live_video" autoplay muted playsinline></video>
            <img id="live_img" hidden alt="Live camera preview">
            <svg id="ai_overlay" class="aioverlay" viewBox="0 0 1600 900" preserveAspectRatio="xMidYMid meet" aria-hidden="true"></svg>
          </div>
          <div class="stagebar">
            <div class="seg" role="group" aria-label="Stream quality">
              <button id="msd" type="button" aria-pressed="true">H.264 360p</button>
              <button id="mhd" type="button" aria-pressed="false">H.264 1080p HD</button>
            </div>
            <div class="btnrow">
              <button class="btn sm sec" id="bai_box" type="button" aria-pressed="true" title="Show live AI bounding-box overlay on video">AI Box</button>
              <button class="btn sm sec" id="btalk" type="button" aria-pressed="false" title="Two-way speaking (browser mic to camera speaker)"><svg class="ic" style="width:16px;height:16px" aria-hidden="true"><use href="#i-mic"/></svg><span id="btalk_txt">Talk</span></button>
              <button class="btn sm sec" id="bmute" type="button" aria-pressed="true">Unmute</button>
              <button class="btn sm sec" id="brefresh" type="button">Reconnect</button>
              <a class="btn sm sec" id="bsnap" href="/api/snapshot.jpg?stream=sd" download="wyze-bulbcam.jpg">Snapshot</a>
            </div>
          </div>
          <div id="talk_https_banner" class="banner" role="alert" hidden style="margin:0 14px 12px">
            <svg class="ic" aria-hidden="true"><use href="#i-alert"/></svg>
            <div class="grow">
              <strong>Microphone access requires HTTPS:</strong> Open this dashboard over HTTPS so your browser allows two-way speaking.
              <div class="btnrow" style="margin-top:8px"><a id="talk_https_link" class="btn sm" href="#">Switch to HTTPS</a></div>
            </div>
          </div>
        </div>

        <section style="margin-top:18px">
          <h2 class="hdr">E26 White Floodlight Bulb</h2>
          <div class="group icons">
            <div class="cell">
              <span class="tile" style="background:#FF9500"><svg class="ic" aria-hidden="true"><use href="#i-bulb"/></svg></span>
              <div class="grow">
                <p class="lbl">Floodlight Power</p>
                <p class="desc" id="bulb_desc">PWM Channel 7 (PB16 / GPIO 48)</p>
              </div>
              <button class="sw on" id="sw_bulb" type="button" role="switch" aria-checked="true" aria-label="Floodlight power"></button>
            </div>
            <div class="cell col">
              <div style="display:flex;justify-content:space-between;align-items:center">
                <label class="lbl" for="bulb_bright">Brightness</label>
                <span class="val" id="bulb_bright_val">100%</span>
              </div>
              <div class="rangewrap">
                <input id="bulb_bright" type="range" min="1" max="100" value="100">
              </div>
              <div class="btnrow">
                <button class="btn sm sec" type="button" data-bright="25">25%</button>
                <button class="btn sm sec" type="button" data-bright="50">50%</button>
                <button class="btn sm sec" type="button" data-bright="75">75%</button>
                <button class="btn sm sec" type="button" data-bright="100">100%</button>
              </div>
            </div>
          </div>
        </section>

        <section style="margin-top:18px">
          <h2 class="hdr">Night Vision &amp; Deterrent</h2>
          <div class="group icons">
            <div class="cell">
              <span class="tile" style="background:#5856D6"><svg class="ic" aria-hidden="true"><use href="#i-moon"/></svg></span>
              <div class="grow">
                <p class="lbl">IR Night Mode</p>
                <p class="desc">850 nm IR LED (GPIO 81) + IR-Cut</p>
              </div>
              <div class="seg" id="seg_ir" role="group" aria-label="IR Night Mode">
                <button type="button" data-ir="auto" aria-pressed="true">Auto</button>
                <button type="button" data-ir="on" aria-pressed="false">On</button>
                <button type="button" data-ir="off" aria-pressed="false">Off</button>
              </div>
            </div>
            <div class="cell">
              <span class="tile" style="background:#34C759"><svg class="ic" aria-hidden="true"><use href="#i-bulb"/></svg></span>
              <div class="grow">
                <p class="lbl">Status LED</p>
                <p class="desc">Front Indicator (GPIO 38 / 39)</p>
              </div>
              <div class="seg" id="seg_led" role="group" aria-label="Status LED">
                <button type="button" data-led="auto" aria-pressed="true">Auto</button>
                <button type="button" data-led="on" aria-pressed="false">On</button>
                <button type="button" data-led="off" aria-pressed="false">Off</button>
              </div>
            </div>
            <div class="cell">
              <span class="tile" style="background:#FF3B30"><svg class="ic" aria-hidden="true"><use href="#i-bell"/></svg></span>
              <div class="grow">
                <p class="lbl">Deterrent Siren</p>
                <p class="desc">Speaker PA (GPIO 63) · auto-stops after 15 s</p>
              </div>
              <button class="btn sm danger" id="btn_siren" type="button">Sound Siren</button>
            </div>
          </div>
        </section>

        <section style="margin-top:18px">
          <h2 class="hdr">AI Detection (Ingenic T41 NNA)</h2>
          <div class="group icons">
            <div class="cell">
              <span class="tile" style="background:#AF52DE"><svg class="ic" aria-hidden="true"><use href="#i-eye"/></svg></span>
              <div class="grow">
                <p class="lbl">On-Device AI Detection</p>
                <p class="desc" id="ai_hw_desc">Probing T41 NNA (384 KB ORAM · 8 MB nmem)…</p>
              </div>
              <button class="sw" id="sw_ai_en" type="button" role="switch" aria-checked="false" aria-label="Enable on-device T41 NNA AI detection"></button>
            </div>
            <div class="cell col">
              <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
                <span id="ai_pill" class="pill">Idle</span>
                <div class="btnrow">
                  <button class="btn sm sec" id="btn_ai_detect" type="button">Detect Now</button>
                </div>
              </div>
              <div id="ai_chips" class="btnrow" style="min-height:24px"><span class="desc">No detections yet</span></div>
            </div>
            <div class="cell">
              <div class="grow">
                <p class="lbl">Floodlight on Person</p>
                <p class="desc">Turn on E26 white LED when T41 NNA detects a person</p>
              </div>
              <button class="sw" id="sw_ai_flood" type="button" role="switch" aria-checked="false" aria-label="Auto floodlight on person"></button>
            </div>
            <div class="cell">
              <label class="lbl" for="ai_thresh">Confidence Threshold</label>
              <select id="ai_thresh" class="field">
                <option value="0.25">25% (Sensitive)</option>
                <option value="0.35">35%</option>
                <option value="0.45" selected>45% (Balanced)</option>
                <option value="0.60">60% (Strict)</option>
                <option value="0.75">75% (Very Strict)</option>
              </select>
            </div>
            <div class="cell">
              <label class="lbl" for="ai_interval">Background Scan Interval</label>
              <select id="ai_interval" class="field">
                <option value="0">Real-Time (~3 FPS always)</option>
                <option value="1">Every 1 s</option>
                <option value="2">Every 2 s</option>
                <option value="3" selected>Every 3 s (auto ~3 FPS live)</option>
                <option value="4">Every 4 s</option>
                <option value="8">Every 8 s</option>
                <option value="15">Every 15 s</option>
              </select>
            </div>
            <div class="cell">
              <div class="grow">
                <p class="lbl">Save Event Snapshots</p>
                <p class="desc" id="ai_ev_store_desc">Stores detection snapshots on microSD (or RAM ring)</p>
              </div>
              <button class="sw on" id="sw_ai_snap" type="button" role="switch" aria-checked="true" aria-label="Save AI event snapshots"></button>
            </div>
            <div class="cell">
              <div class="grow">
                <p class="lbl">Record 10 s SD Clips</p>
                <p class="desc">Automatically records a 10 s MP4 clip to microSD on detection</p>
              </div>
              <button class="sw" id="sw_ai_clip" type="button" role="switch" aria-checked="false" aria-label="Record SD event clips"></button>
            </div>
            <div class="cell">
              <label class="lbl" for="ai_cooldown">Alert Cooldown</label>
              <select id="ai_cooldown" class="field">
                <option value="15">15 s</option>
                <option value="30" selected>30 s</option>
                <option value="60">60 s</option>
                <option value="120">120 s</option>
              </select>
            </div>
            <div class="cell col">
              <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
                <label class="lbl" for="ai_webhook">Alert Webhook URL (Optional)</label>
                <span class="desc">Air-gapped when blank</span>
              </div>
              <div class="btnrow" style="width:100%">
                <input id="ai_webhook" class="field" type="url" maxlength="256" placeholder="http://192.168.1.10:8123/api/webhook/cam" style="text-align:left;flex:1;min-width:160px">
                <button class="btn sm sec" id="btn_ai_wh_save" type="button">Save</button>
                <button class="btn sm sec" id="btn_ai_wh_test" type="button">Test</button>
              </div>
            </div>
            <div class="cell col" id="ai_events_row">
              <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
                <span class="lbl">Recent AI Events</span>
                <div class="btnrow">
                  <button class="btn sm sec" id="btn_ai_ev_ref" type="button">Refresh</button>
                  <button class="btn sm sec" id="btn_ai_ev_clear" type="button">Clear</button>
                </div>
              </div>
              <div id="ai_events_box" style="display:flex;gap:8px;overflow-x:auto;padding:4px 0;min-height:28px"><span class="desc">No saved events yet</span></div>
            </div>
            <div class="cell col" id="ai_model_row">
              <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
                <span class="lbl">Mars Model (.mars)</span>
                <span class="desc" id="ai_model_txt">Checking /etc/models/tinydet.mars…</span>
              </div>
              <div class="btnrow">
                <input id="ai_model_file" type="file" accept=".mars" aria-label="Select Mars neural network model file" style="font-size:13px;max-width:220px">
                <button class="btn sm sec" id="btn_ai_model_up" type="button">Upload Model</button>
              </div>
            </div>
          </div>
          <p class="foot">Runs 100% locally on the T41NQ Neural Network Accelerator (Mars open-source runtime, zero vendor cloud). Detects person, vehicle, cat, and dog.</p>
        </section>
      </section>

      <!-- MOBILE SETTINGS INDEX -->
      <section id="p_settings" data-page="settings" hidden>
        <h1 class="large">Settings</h1>
        <div class="group icons" style="margin-top:14px">
          <a class="rowbtn" href="#camera"><span class="tile" style="background:#FF9500"><svg class="ic"><use href="#i-bulb"/></svg></span><span class="grow lbl">Camera &amp; Lighting</span><svg class="ic" style="color:var(--sub)"><use href="#i-next"/></svg></a>
          <a class="rowbtn" href="#fusscam"><span class="tile" style="background:#0A84FF"><svg class="ic"><use href="#i-cloud"/></svg></span><span class="grow lbl">Fuss-Cam Cloud (UDCP v1)</span><svg class="ic" style="color:var(--sub)"><use href="#i-next"/></svg></a>
          <a class="rowbtn" href="#wifi"><span class="tile" style="background:#007AFF"><svg class="ic"><use href="#i-wifi"/></svg></span><span class="grow lbl">Wi-Fi</span><svg class="ic" style="color:var(--sub)"><use href="#i-next"/></svg></a>
          <a class="rowbtn" href="#ip"><span class="tile" style="background:#34C759"><svg class="ic"><use href="#i-net"/></svg></span><span class="grow lbl">IP Address &amp; DNS</span><svg class="ic" style="color:var(--sub)"><use href="#i-next"/></svg></a>
          <a class="rowbtn" href="#time"><span class="tile" style="background:#636366"><svg class="ic"><use href="#i-clock"/></svg></span><span class="grow lbl">Time Zone</span><svg class="ic" style="color:var(--sub)"><use href="#i-next"/></svg></a>
          <a class="rowbtn" href="#password"><span class="tile" style="background:#636366"><svg class="ic"><use href="#i-lock"/></svg></span><span class="grow lbl">Admin Password</span><svg class="ic" style="color:var(--sub)"><use href="#i-next"/></svg></a>
          <a class="rowbtn" href="#ssh"><span class="tile" style="background:#3A3A3C"><svg class="ic"><use href="#i-term"/></svg></span><span class="grow lbl">Remote Access (SSH)</span><svg class="ic" style="color:var(--sub)"><use href="#i-next"/></svg></a>
          <a class="rowbtn" href="/docs"><span class="tile" style="background:#30B0C7"><svg class="ic"><use href="#i-book"/></svg></span><span class="grow lbl">OpenAPI 3.0.3 Docs</span><svg class="ic" style="color:var(--sub)"><use href="#i-next"/></svg></a>
        </div>
      </section>

      <!-- CAMERA & LIGHTING -->
      <section id="p_camera" data-page="camera" hidden>
        <h1 class="large">Camera &amp; Lighting</h1>
        <p class="subhead">GC3003A video, E26 bulb driver, RTSP server, and ONVIF configuration.</p>

        <section style="margin-top:16px">
          <h2 class="hdr">Identity &amp; Video</h2>
          <div class="group">
            <div class="cell"><label class="lbl" for="cfg_name">Camera Name</label><input id="cfg_name" class="field" maxlength="32" placeholder="wyze-bulbcam"></div>
            <div class="cell"><div class="grow"><p class="lbl">Video Watermark (OSD)</p><p class="desc">Hardware burned-in label &amp; timestamp on HD/SD video</p></div><button class="sw on" id="cfg_osd_en" type="button" role="switch" aria-checked="true" aria-label="Video Watermark (OSD)"></button></div>
            <div class="cell"><label class="lbl" for="cfg_osd">Video OSD Label</label><input id="cfg_osd" class="field" maxlength="32" placeholder="Porch Bulb Cam"></div>
            <div class="cell"><div class="grow"><p class="lbl">Horizontal Flip</p></div><button class="sw" id="cfg_hflip" type="button" role="switch" aria-checked="false" aria-label="Horizontal Flip"></button></div>
            <div class="cell"><div class="grow"><p class="lbl">Vertical Flip</p></div><button class="sw" id="cfg_vflip" type="button" role="switch" aria-checked="false" aria-label="Vertical Flip"></button></div>
          </div>
        </section>

        <section style="margin-top:16px">
          <h2 class="hdr">Stream Quality &amp; OpenIMP ISP</h2>
          <div class="group">
            <div class="cell">
              <label class="lbl" for="sc_codec">Video Codec</label>
              <select id="sc_codec" class="field">
                <option value="H264" selected>H.264 (Universal Browser MSE)</option>
                <option value="H265">H.265 / HEVC (Higher Efficiency)</option>
              </select>
              <svg class="ic" style="width:14px;height:14px;color:var(--sub)"><use href="#i-down"/></svg>
            </div>
            <div class="cell">
              <label class="lbl" for="sc_res">Main Stream Resolution</label>
              <select id="sc_res" class="field">
                <option value="1080p" selected>1080p Full HD (1920×1080)</option>
                <option value="720p">720p HD (1280×720)</option>
                <option value="3mp">3MP Native GC3003A (2304×1296)</option>
              </select>
              <svg class="ic" style="width:14px;height:14px;color:var(--sub)"><use href="#i-down"/></svg>
            </div>
            <div class="cell">
              <label class="lbl" for="sc_bitrate">Main Bitrate</label>
              <select id="sc_bitrate" class="field">
                <option value="1024">1.0 Mbps</option>
                <option value="1536">1.5 Mbps</option>
                <option value="2048">2.0 Mbps</option>
                <option value="2560" selected>2.5 Mbps (Balanced)</option>
                <option value="3072">3.0 Mbps</option>
                <option value="4096">4.0 Mbps (Max)</option>
              </select>
              <svg class="ic" style="width:14px;height:14px;color:var(--sub)"><use href="#i-down"/></svg>
            </div>
            <div class="cell">
              <label class="lbl" for="sc_fps">Frame Rate</label>
              <select id="sc_fps" class="field">
                <option value="10">10 fps</option>
                <option value="15" selected>15 fps (Recommended)</option>
                <option value="20">20 fps</option>
                <option value="25">25 fps</option>
              </select>
              <svg class="ic" style="width:14px;height:14px;color:var(--sub)"><use href="#i-down"/></svg>
            </div>
            <div class="cell col">
              <div style="display:flex;justify-content:space-between;width:100%"><label class="lbl" for="iq_bri">Brightness</label><span class="val" id="iq_bri_v">128</span></div>
              <input id="iq_bri" type="range" min="0" max="255" value="128">
            </div>
            <div class="cell col">
              <div style="display:flex;justify-content:space-between;width:100%"><label class="lbl" for="iq_con">Contrast</label><span class="val" id="iq_con_v">128</span></div>
              <input id="iq_con" type="range" min="0" max="255" value="128">
            </div>
            <div class="cell col">
              <div style="display:flex;justify-content:space-between;width:100%"><label class="lbl" for="iq_sat">Saturation</label><span class="val" id="iq_sat_v">128</span></div>
              <input id="iq_sat" type="range" min="0" max="255" value="128">
            </div>
            <div class="cell col">
              <div style="display:flex;justify-content:space-between;width:100%"><label class="lbl" for="iq_shp">Sharpness</label><span class="val" id="iq_shp_v">128</span></div>
              <input id="iq_shp" type="range" min="0" max="255" value="128">
            </div>
          </div>
          <p class="foot">Powered by open-source <code>open-tx-isp</code> (GPLv3) and <code>openimp</code> (MIT). ISP image sliders apply live; codec/resolution changes briefly restart the encoder.</p>
          <button class="btn" id="btn_save_stream" type="button">Apply Stream &amp; ISP</button>
        </section>

        <section style="margin-top:16px">
          <h2 class="hdr">Bulb Driver Hardware Backend</h2>
          <div class="group">
            <div class="cell">
              <label class="lbl" for="cfg_backend">Lighting Backend</label>
              <select id="cfg_backend" class="field">
                <option value="pwm">T41 Hardware PWM (Stock)</option>
                <option value="gpio">Direct GPIO Switch</option>
                <option value="ttyS2">UART2 (/dev/ttyS2)</option>
              </select>
              <svg class="ic" style="width:14px;height:14px;color:var(--sub)"><use href="#i-down"/></svg>
            </div>
            <div class="cell"><label class="lbl" for="cfg_pwm_ch">PWM Channel (0–7)</label><input id="cfg_pwm_ch" class="field" type="number" min="0" max="7" value="7"></div>
            <div class="cell"><label class="lbl" for="cfg_en_gpio">Enable GPIO Pin</label><input id="cfg_en_gpio" class="field" type="number" min="-1" max="127" value="-1"></div>
          </div>
          <p class="foot">Stock Wyze Bulb Cam uses T41 PWM7 (PB16 / GPIO 48, no separate enable GPIO: <code>-1</code>). Changes persist to <code>/etc/thingino.json</code>.</p>
          <button class="btn" id="btn_save_cam" type="button">Save Camera &amp; Lighting</button>
        </section>

        <section style="margin-top:16px">
          <div style="display:flex;justify-content:space-between;align-items:center;padding:0 16px 7px">
            <h2 class="hdr" style="padding:0">Local RTSP &amp; ONVIF Streams</h2>
            <button class="btn sm sec" id="btn_copy_urls" type="button">Copy URLs</button>
          </div>
          <div class="group">
            <div class="cell col">
              <p class="lbl">Direct Local URLs (Zero Cloud)</p>
              <div class="codebox" id="rtsp_urls">rtsp://&lt;camera-ip&gt;:554/ch0  (1920x1080)&#10;rtsp://&lt;camera-ip&gt;:554/ch1  (640x360)&#10;http://&lt;camera-ip&gt;/onvif/device_service  (open / no auth)</div>
            </div>
          </div>
        </section>

        <section style="margin-top:16px">
          <h2 class="hdr">RTSP Server</h2>
          <div class="group">
            <div class="cell"><div class="grow"><p class="lbl">Require RTSP Authentication</p><p class="desc">Protect RTSP streams with username and password</p></div><button class="sw" id="sw_rtsp_auth" type="button" role="switch" aria-checked="false" aria-label="Require RTSP authentication"></button></div>
            <div class="cell">
              <label class="lbl" for="cfg_rtsp_mode">Auth Mode</label>
              <select id="cfg_rtsp_mode" class="field">
                <option value="both" selected>Digest + Basic (Max Compat)</option>
                <option value="digest">Digest Only</option>
                <option value="basic">Basic Only</option>
              </select>
              <svg class="ic" style="width:14px;height:14px;color:var(--sub)"><use href="#i-down"/></svg>
            </div>
            <div class="cell"><label class="lbl" for="cfg_rtsp_user">RTSP Username</label><input id="cfg_rtsp_user" class="field" maxlength="32" value="admin" placeholder="admin" autocapitalize="off" spellcheck="false"></div>
            <div class="cell"><label class="lbl" for="cfg_rtsp_pass">RTSP Password</label><input id="cfg_rtsp_pass" class="field" type="password" maxlength="64" autocomplete="new-password" placeholder="Set password when enabling auth"></div>
            <div class="cell"><label class="lbl" for="cfg_rtsp_port">RTSP Port</label><input id="cfg_rtsp_port" class="field" type="number" min="1" max="65535" value="554"></div>
            <div class="cell"><label class="lbl" for="cfg_rtsp_ch0">Main Stream Path</label><input id="cfg_rtsp_ch0" class="field" maxlength="32" value="ch0" placeholder="ch0" autocapitalize="off" spellcheck="false"></div>
            <div class="cell"><label class="lbl" for="cfg_rtsp_ch1">Sub Stream Path</label><input id="cfg_rtsp_ch1" class="field" maxlength="32" value="ch1" placeholder="ch1" autocapitalize="off" spellcheck="false"></div>
          </div>
          <p class="foot">Open on local LAN until an Admin or RTSP password is set (no hardcoded default password). Saving restarts Prudynt (~2 s) and updates ONVIF stream URIs.</p>
          <button class="btn" id="btn_save_rtsp" type="button">Save RTSP Settings</button>
        </section>

        <section style="margin-top:16px">
          <h2 class="hdr">ONVIF Server</h2>
          <div class="group">
            <div class="cell"><div class="grow"><p class="lbl">Enable ONVIF</p><p class="desc">SOAP endpoint at <code>/onvif/device_service</code> (HTTP :80)</p></div><button class="sw on" id="sw_onvif_en" type="button" role="switch" aria-checked="true" aria-label="Enable ONVIF server"></button></div>
            <div class="cell"><div class="grow"><p class="lbl">WS-Discovery (UDP 3702)</p><p class="desc">Auto-discovery for NVRs (Fuss NVR, Frigate, Blue Iris, Home Assistant, Synology)</p></div><button class="sw on" id="sw_onvif_disc" type="button" role="switch" aria-checked="true" aria-label="Enable ONVIF WS-Discovery"></button></div>
            <div class="cell"><div class="grow"><p class="lbl">ONVIF Events &amp; Notify</p><p class="desc">WS-BaseNotification motion and alarm event service</p></div><button class="sw on" id="sw_onvif_ev" type="button" role="switch" aria-checked="true" aria-label="Enable ONVIF events"></button></div>
            <div class="cell"><div class="grow"><p class="lbl">ONVIF Media2 (H.265)</p><p class="desc">Expose ONVIF Media2 profile service for HEVC / H.265 NVRs</p></div><button class="sw" id="sw_onvif_m2" type="button" role="switch" aria-checked="false" aria-label="Enable ONVIF Media2"></button></div>
            <div class="cell"><div class="grow"><p class="lbl">Require ONVIF Authentication</p><p class="desc">Accepts WS-Security PasswordDigest, PasswordText, and HTTP Basic</p></div><button class="sw" id="sw_onvif_auth" type="button" role="switch" aria-checked="false" aria-label="Require ONVIF authentication"></button></div>
            <div class="cell"><div class="grow"><p class="lbl">Use RTSP Credentials</p><p class="desc">Turn off to configure a separate ONVIF-only username and password</p></div><button class="sw on" id="sw_onvif_sync" type="button" role="switch" aria-checked="true" aria-label="Use RTSP credentials for ONVIF"></button></div>
            <div class="cell" id="onvif_cred_u_row" hidden><label class="lbl" for="cfg_onvif_user">ONVIF Username</label><input id="cfg_onvif_user" class="field" maxlength="32" placeholder="onvif" autocapitalize="off" spellcheck="false"></div>
            <div class="cell" id="onvif_cred_p_row" hidden><label class="lbl" for="cfg_onvif_pass">ONVIF Password</label><input id="cfg_onvif_pass" class="field" type="password" maxlength="64" autocomplete="new-password" placeholder="Leave blank to keep current"></div>
          </div>
          <p class="foot">When <strong>Use RTSP Credentials</strong> is on, ONVIF automatically shares your configured RTSP username and password.</p>
          <button class="btn" id="btn_save_onvif" type="button">Save ONVIF Settings</button>
        </section>
      </section>

      <!-- FUSS-CAM CLOUD (UDCP v1) -->
      <section id="p_fusscam" data-page="fusscam" hidden>
        <h1 class="large">Fuss-Cam Cloud</h1>
        <p class="subhead">Unified Device Control Protocol v1 (<code>udcp/1</code>) · Air-gapped by default (<code>enabled=0</code>).</p>

        <div class="banner" id="fc_pw_banner" role="alert" style="margin-top:14px">
          <svg class="ic" aria-hidden="true"><use href="#i-alert"/></svg>
          <div><strong>Admin password required first:</strong> <code>/api/fusscam</code> stays locked (HTTP 403) until you set an admin password in <a href="#password">Security → Password</a>.</div>
        </div>

        <section style="margin-top:16px">
          <h2 class="hdr">3-Step Zero-PII Cloud Onboarding</h2>
          <div class="group">
            <ol class="steps">
              <li class="step"><span class="stepn">1</span><div><strong>Set Admin Password</strong> in <a href="#password">Password</a> so LAN devices cannot hijack cloud pairing.</div></li>
              <li class="step"><span class="stepn">2</span><div><strong>Enable &amp; Pair</strong> below to generate a 5-minute 8-character Pairing Code (supports <code>https://fuss-cam.us</code> or any self-hosted relay).</div></li>
              <li class="step"><span class="stepn">3</span><div><strong>Claim in Fuss-Cam App</strong> — E26 Floodlight, IR Night, Siren, Status LED, and Live Video appear automatically via <code>UDCP v1</code>.</div></li>
            </ol>
          </div>
        </section>

        <section style="margin-top:16px">
          <h2 class="hdr">Cloud Relay Configuration</h2>
          <div class="group">
            <div class="cell"><div class="grow"><p class="lbl">Enable Fuss-Cam Cloud</p><p class="desc" id="fc_state_txt">Disabled (LAN-only air-gap)</p></div><button class="sw" id="fc_en" type="button" role="switch" aria-checked="false" aria-label="Enable Fuss-Cam Cloud"></button></div>
            <div class="cell"><label class="lbl" for="fc_server">Relay Server URL</label><input id="fc_server" class="field" maxlength="148" value="https://fuss-cam.us" placeholder="https://fuss-cam.us"></div>
            <div class="cell"><label class="lbl" for="fc_label">Device Label</label><input id="fc_label" class="field" maxlength="32" value="Wyze Bulb Cam"></div>
            <div class="cell">
              <label class="lbl" for="fc_stream">Relay Stream</label>
              <select id="fc_stream" class="field"><option value="sd">Sub 640×360 (Recommended)</option><option value="hd">Main 1080p HD</option></select>
              <svg class="ic" style="width:14px;height:14px;color:var(--sub)"><use href="#i-down"/></svg>
            </div>
          </div>
          <div class="btnrow" style="margin-top:10px">
            <button class="btn sm" id="btn_fc_save" type="button">Save Settings</button>
            <button class="btn sm sec" id="btn_fc_pair" type="button">Pair Camera</button>
            <button class="btn sm danger" id="btn_fc_unpair" type="button">Unpair</button>
          </div>
          <div id="fc_pair_box" class="banner good" hidden style="margin-top:12px">
            <svg class="ic"><use href="#i-check"/></svg>
            <div><strong>Pairing Code:</strong> <code id="fc_pair_code">—</code><div id="fc_claim_url" style="font-size:12.5px;margin-top:3px"></div></div>
          </div>
        </section>

        <section style="margin-top:16px">
          <h2 class="hdr">Custom Self-Hosted Root CA (Optional)</h2>
          <div class="group">
            <div class="cell col">
              <label class="lbl" for="fc_ca_pem">PEM Certificate</label>
              <textarea id="fc_ca_pem" class="codein" placeholder="-----BEGIN CERTIFICATE-----&#10;...&#10;-----END CERTIFICATE-----"></textarea>
              <div class="btnrow">
                <button class="btn sm sec" id="btn_fc_ca_save" type="button">Upload Custom CA</button>
                <button class="btn sm plain" id="btn_fc_ca_clear" type="button">Remove CA</button>
              </div>
            </div>
          </div>
        </section>

        <section style="margin-top:16px">
          <h2 class="hdr">UDCP v1 Capabilities</h2>
          <div class="group"><div class="cell"><div class="chips" id="fc_caps_chips">
            <span class="tagbadge good">proto: udcp/1</span>
            <span class="tagbadge">class: lightbulb</span>
            <span class="tagbadge">platform: wyze-bulbcam-t41nq</span>
            <span class="tagbadge">floodlight</span>
            <span class="tagbadge">ir_mode</span>
            <span class="tagbadge">front_led</span>
            <span class="tagbadge">siren</span>
            <span class="tagbadge">talk</span>
          </div></div></div>
        </section>
      </section>

      <!-- WI-FI -->
      <section id="p_wifi" data-page="wifi" hidden>
        <h1 class="large">Wi-Fi</h1>
        <p class="subhead">AltoBeam ATBM6062S 2.4 GHz Wi-Fi 6 · Setup AP stays active until Wi-Fi is configured.</p>
        <section style="margin-top:14px">
          <div style="display:flex;justify-content:space-between;align-items:center;padding:0 16px 7px">
            <h2 class="hdr" style="padding:0">Connection Status</h2>
            <button class="btn sm sec" id="btn_wifi_refresh" type="button">Refresh</button>
          </div>
          <div class="group">
            <div class="cell">
              <div class="grow">
                <p class="lbl" id="wifi_conn_ssid">Checking Wi-Fi…</p>
                <p class="desc" id="wifi_conn_desc">Querying ATBM6062S link state</p>
              </div>
              <span id="wifi_status_pill" class="pill">Checking…</span>
            </div>
            <div class="cell"><p class="lbl grow">Mode</p><p class="val" id="wifi_mode_val">—</p></div>
            <div class="cell"><p class="lbl grow">IPv4 Address</p><p class="val" id="wifi_ip_val">—</p></div>
            <div class="cell"><p class="lbl grow">Signal Strength</p><p class="val" id="wifi_rssi_val">—</p></div>
          </div>
        </section>
        <section style="margin-top:16px">
          <div style="display:flex;justify-content:space-between;align-items:center;padding:0 16px 7px">
            <h2 class="hdr" style="padding:0">Nearby 2.4 GHz Networks</h2>
            <button class="btn sm sec" id="btn_wifi_scan" type="button">Scan</button>
          </div>
          <div class="group" id="wifi_list"><div class="cell"><p class="desc">Tap Scan to discover nearby 2.4 GHz networks.</p></div></div>
          <p class="foot" id="wifi_scan_hint">In Setup AP mode, the camera serves the pre-AP 2.4 GHz scan cache so your connection is not dropped.</p>
        </section>
        <section style="margin-top:16px">
          <h2 class="hdr">Join Network</h2>
          <div class="group">
            <div class="cell"><label class="lbl" for="w_ssid">SSID</label><input id="w_ssid" class="field" maxlength="32" placeholder="2.4 GHz network name" autocapitalize="off" spellcheck="false"></div>
            <div class="cell"><label class="lbl" for="w_pass">Password</label><input id="w_pass" class="field" type="password" maxlength="64" placeholder="8–63 chars (blank for open)"></div>
          </div>
          <div id="wifi_apply_banner" class="banner" role="status" hidden style="margin-top:10px"></div>
          <button class="btn" id="btn_wifi_save" type="button">Save &amp; Connect Wi-Fi</button>
          <p class="foot">Leave Password blank for an open network. WPA2/WPA3 passphrases must be 8–63 characters (or 64 hex digits).</p>
        </section>
      </section>

      <!-- IP & DNS -->
      <section id="p_ip" data-page="ip" hidden>
        <h1 class="large">IP Address &amp; DNS</h1>
        <p class="subhead">Uses your router DHCP DNS by default — zero hardcoded Google or OpenDNS bypass.</p>
        <div class="group" style="margin-top:14px">
          <div class="cell"><div class="grow"><p class="lbl">Use DHCP (Automatic)</p></div><button class="sw on" id="ip_dhcp" type="button" role="switch" aria-checked="true" aria-label="Use DHCP (Automatic)"></button></div>
          <div class="cell"><label class="lbl" for="ip_addr">Static IPv4</label><input id="ip_addr" class="field" placeholder="192.168.1.50" inputmode="decimal"></div>
          <div class="cell"><label class="lbl" for="ip_mask">Netmask</label><input id="ip_mask" class="field" value="255.255.255.0" inputmode="decimal"></div>
          <div class="cell"><label class="lbl" for="ip_gw">Router Gateway</label><input id="ip_gw" class="field" placeholder="192.168.1.1" inputmode="decimal"></div>
          <div class="cell"><label class="lbl" for="ip_dns">Local DNS Server</label><input id="ip_dns" class="field" placeholder="Router / Pi-hole IP" inputmode="decimal"></div>
        </div>
        <button class="btn" id="btn_ip_save" type="button">Save Network Settings</button>
      </section>

      <!-- TIME -->
      <section id="p_time" data-page="time" hidden>
        <h1 class="large">Time Zone</h1>
        <div class="group" style="margin-top:14px">
          <div class="cell"><p class="lbl grow">Camera Clock (UTC)</p><p class="val" id="time_now_val">—</p></div>
          <div class="cell"><label class="lbl" for="tz_sel">Time Zone</label><select id="tz_sel" class="field"></select><svg class="ic" style="width:14px;height:14px;color:var(--sub)"><use href="#i-down"/></svg></div>
          <div class="cell"><label class="lbl" for="ntp_srv">NTP Server</label><input id="ntp_srv" class="field" value="pool.ntp.org"></div>
        </div>
        <button class="btn" id="btn_time_save" type="button">Save Time &amp; Sync NTP</button>
      </section>

      <!-- PASSWORD -->
      <section id="p_password" data-page="password" hidden>
        <h1 class="large">Admin Password</h1>
        <p class="subhead">Protects the Web UI, REST API, Dropbear SSH, Fuss-Cam Cloud, and optionally syncs RTSP &amp; ONVIF.</p>
        <div class="group" style="margin-top:14px">
          <div class="cell">
            <div class="grow">
              <p class="lbl">Protection Status</p>
              <p class="desc" id="auth_note">Open on local LAN — set a password to require login</p>
            </div>
            <span id="auth_pill" class="pill">Open</span>
          </div>
          <div class="cell"><label class="lbl" for="pw_user">Admin Username</label><input id="pw_user" class="field" maxlength="32" value="admin" placeholder="admin" autocapitalize="off" spellcheck="false"></div>
          <div class="cell"><label class="lbl" for="pw_new">New Password</label><input id="pw_new" class="field" type="password" minlength="8" maxlength="64" autocomplete="new-password" placeholder="Minimum 8 characters"></div>
          <div class="cell"><label class="lbl" for="pw_cfm">Confirm Password</label><input id="pw_cfm" class="field" type="password" minlength="8" maxlength="64" autocomplete="new-password" placeholder="Repeat password"></div>
          <div class="cell"><div class="grow"><p class="lbl">Sync to RTSP &amp; ONVIF</p><p class="desc">Also updates RTSP, ONVIF, and streamer HTTP credentials to match</p></div><button class="sw on" id="sw_pw_sync" type="button" role="switch" aria-checked="true" aria-label="Sync credentials to RTSP and ONVIF"></button></div>
        </div>
        <button class="btn" id="btn_pw_save" type="button">Set Password</button>
        <button class="btn plain" id="btn_pw_clear" type="button" hidden>Remove Password</button>
        <p class="foot">Applies to Web UI, REST API, Dropbear SSH (<code>root</code>), Fuss-Cam Cloud, and (when synced) RTSP &amp; ONVIF. Need separate RTSP or ONVIF credentials? Configure them in <a href="#camera">Camera &amp; Lighting</a>.</p>
      </section>

      <!-- SSH -->
      <section id="p_ssh" data-page="ssh" hidden>
        <h1 class="large">Remote Access (SSH)</h1>
        <p class="subhead">Dropbear SSH · Disabled at boot by default; auto-enabled when you set an Admin Password or toggle below.</p>
        <div class="group" style="margin-top:14px">
          <div class="cell"><div class="grow"><p class="lbl">Enable Dropbear SSH</p><p class="desc" id="ssh_desc">TCP port 22 on local LAN · CLI: ssh-ctl status|on|off</p></div><button class="sw" id="ssh_en" type="button" role="switch" aria-checked="false" aria-label="Enable Dropbear SSH"></button></div>
          <div class="cell col">
            <label class="lbl" for="ssh_keys">Authorized Public Keys (Ed25519)</label>
            <textarea id="ssh_keys" class="codein" placeholder="ssh-ed25519 AAAA... user@host"></textarea>
          </div>
        </div>
        <button class="btn" id="btn_ssh_save" type="button">Save SSH Settings</button>

        <section style="margin-top:20px">
          <h2 class="hdr">Serial Console Login (UART &amp; USB)</h2>
          <div class="group">
            <div class="cell">
              <div class="grow">
                <p class="lbl">Require Login on Serial Console</p>
                <p class="desc" id="console_auth_desc">Off by default — direct passwordless root shell on UART (/dev/ttyS1) and USB (/dev/ttyGS0)</p>
              </div>
              <button class="sw" id="console_auth_sw" type="button" role="switch" aria-checked="false" aria-label="Require login on serial console"></button>
            </div>
          </div>
          <p class="foot">Turn on manually when deploying in production to require root password on UART and USB serial consoles. CLI: <code>console-auth status | on | off</code>.</p>
        </section>
      </section>

      <!-- SYSTEM -->
      <section id="p_system" data-page="system" hidden>
        <h1 class="large">System</h1>
        <div class="group" style="margin-top:14px">
          <div class="cell"><p class="lbl grow">Firmware</p><p class="val" id="sys_fw">wyze-bulbcam-thingino v1.0</p></div>
          <div class="cell"><p class="lbl grow">SoC / Sensor / Wi-Fi</p><p class="val">T41NQ · GC3003A · ATBM6062S</p></div>
          <div class="cell"><p class="lbl grow">License &amp; Privacy</p><p class="val">100% Open GPL/MIT · Zero Vendor Cloud</p></div>
          <div class="cell"><p class="lbl grow">Uptime</p><p class="val" id="sys_up">—</p></div>
          <div class="cell"><p class="lbl grow">OTA Status</p><p class="val" id="sys_ota">Healthy</p></div>
        </div>
        <section style="margin-top:18px">
          <h2 class="hdr">App &amp; Firmware Update (Keep Bootloader)</h2>
          <div class="group">
            <div class="cell">
              <div class="grow">
                <p class="lbl">Bootloader-Safe Flasher</p>
                <p class="desc">Flashes <code>kernel</code> + <code>rootfs</code> (or standalone <code>rootfs.squashfs</code> / <code>uImage</code>) and <strong>never touches U-Boot (<code>mtd0</code>) or env (<code>mtd1</code>)</strong>.</p>
              </div>
              <span class="pill ok">Bootloader Safe</span>
            </div>
            <div class="cell col">
              <label class="lbl" for="ota_file">Upload Firmware Image (<code>.bin</code>, <code>rootfs.squashfs</code>, or <code>uImage</code>)</label>
              <div class="btnrow" style="width:100%">
                <input id="ota_file" type="file" style="flex:1;min-width:180px">
                <button class="btn sm" id="btn_ota_upload" type="button">Upload &amp; Verify</button>
              </div>
              <div id="ota_prog_wrap" hidden style="width:100%">
                <div style="height:8px;border-radius:99px;background:var(--fill);overflow:hidden"><div id="ota_prog_bar" style="height:100%;width:0%;background:var(--accent);transition:width .15s"></div></div>
                <p class="desc" id="ota_prog_txt" style="margin-top:4px">Uploading…</p>
              </div>
              <div id="ota_staged_box" class="banner good" hidden>
                <svg class="ic"><use href="#i-check"/></svg>
                <div id="ota_staged_txt"></div>
              </div>
            </div>
            <div class="cell">
              <div class="grow">
                <p class="lbl">Keep Settings &amp; Wi-Fi (Preserve <code>data</code>)</p>
                <p class="desc">ON = flashes <code>kernel</code> &amp; <code>rootfs</code> only. OFF = also resets <code>data</code> partition (bootloader still untouched).</p>
              </div>
              <button class="sw on" id="ota_keep_data" type="button" role="switch" aria-checked="true" aria-label="Keep configuration data"></button>
            </div>
            <div class="cell col">
              <p class="desc">Type <code>FLASH</code> to update application firmware (bootloader stays protected).</p>
              <div class="btnrow">
                <input id="ota_flash_cfm" class="field left" aria-label="Type FLASH to confirm OTA update" style="border:1px solid var(--sep);border-radius:8px;padding:8px 10px" placeholder="Type FLASH">
                <button class="btn sm danger" id="btn_ota_flash" type="button">Flash Update (Keep Bootloader)</button>
              </div>
              <pre class="codebox" id="ota_log" hidden></pre>
            </div>
          </div>
          <p class="foot">No SD card? Upload directly above, use the <strong>USB RAM Drive (20 MiB)</strong> below, or push over USB COM via <code>python tools/usb_send.py COM66 release/rootfs.squashfs --flash-app</code>.</p>
        </section>

        <section style="margin-top:18px">
          <h2 class="hdr">USB Port &amp; MicroSD / RAM Storage</h2>
          <div class="group">
            <div class="cell">
              <div class="grow">
                <p class="lbl">USB Composite Port</p>
                <p class="desc" id="usb_detail">Console (/dev/ttyGS0) + Removable SD / RAM Drive</p>
              </div>
              <span id="usb_state_pill" class="pill">Checking…</span>
            </div>
            <div class="cell col">
              <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
                <p class="lbl">SD USB Storage Mode</p>
                <div class="seg" id="seg_usb_mode" role="group" aria-label="USB SD Storage Mode">
                  <button type="button" data-usb-mode="off" aria-pressed="false">Off</button>
                  <button type="button" data-usb-mode="manual" aria-pressed="true">Manual</button>
                  <button type="button" data-usb-mode="auto_rw" aria-pressed="false">Auto RW</button>
                  <button type="button" data-usb-mode="auto_ro" aria-pressed="false">Auto RO</button>
                </div>
              </div>
              <p class="desc"><b>Off</b>: Linux only · <b>Manual</b>: mount in Linux, export on demand · <b>Auto RW</b>: auto-export USB drive read-write on insert · <b>Auto RO</b>: auto-export read-only while Linux stays mounted.</p>
            </div>
            <div class="cell col">
              <p class="lbl">Instant SD / USB RAM Drive Control</p>
              <div class="btnrow">
                <button class="btn sm sec" id="btn_usb_exp_rw" type="button">Export SD (RW)</button>
                <button class="btn sm sec" id="btn_usb_exp_ro" type="button">Export SD (RO)</button>
                <button class="btn sm sec" id="btn_usb_ramdisk" type="button">USB RAM Drive (No SD)</button>
                <button class="btn sm" id="btn_usb_mount" type="button">Disconnect USB &amp; Mount</button>
                <button class="btn sm plain" id="btn_usb_ramdisk_off" type="button">Free RAM Drive</button>
                <button class="btn sm sec" id="btn_usb_refresh" type="button">Refresh</button>
              </div>
            </div>
            <div class="cell col">
              <p class="lbl">Flash from MicroSD or USB RAM Drive (Keep Bootloader)</p>
              <p class="desc">Disconnects USB storage, mounts SD / RAM drive, verifies header, and flashes <code>kernel</code> + <code>rootfs</code> (<strong>bootloader untouched</strong>). Type <code>FLASH</code> to confirm.</p>
              <div class="btnrow" style="width:100%">
                <select id="usb_flash_img" class="field left" aria-label="Select firmware image on microSD or USB RAM drive" style="border:1px solid var(--sep);border-radius:8px;padding:8px 10px;max-width:none;text-align-last:left">
                  <option value="auto">Auto-detect firmware on SD / RAM drive</option>
                </select>
              </div>
              <div class="btnrow">
                <input id="usb_flash_cfm" class="field left" aria-label="Type FLASH to confirm USB or microSD flash" style="border:1px solid var(--sep);border-radius:8px;padding:8px 10px" placeholder="Type FLASH">
                <button class="btn sm danger" id="btn_usb_flash" type="button">Mount &amp; Flash (Keep Bootloader)</button>
              </div>
            </div>
          </div>
          <p class="foot">CLI tool on UART / USB COM console: <code>usb-sdcard status | mode &lt;off|manual|auto_rw|auto_ro&gt; | export [rw|ro] | ramdisk [20] | mount | flash [image]</code>.</p>
        </section>

        <section style="margin-top:18px">
          <h2 class="hdr">Device Actions</h2>
          <div class="group">
            <div class="cell">
              <div class="grow"><p class="lbl">First-Boot Setup Wizard</p><p class="desc">Open captive Wi-Fi &amp; password onboarding page</p></div>
              <a class="btn sm sec" href="/setup.html">Open Setup</a>
            </div>
            <div class="cell">
              <div class="grow"><p class="lbl">Reboot Camera</p><p class="desc">Cleanly restarts Linux and all daemons</p></div>
              <button class="btn sm sec" id="btn_reboot" type="button">Reboot</button>
            </div>
            <div class="cell col">
              <p class="lbl" style="color:var(--red)">Factory Reset</p>
              <p class="desc">Stops Fuss-Cam Cloud, wipes credentials &amp; config, and returns to Setup Mode. Type <code>RESET</code> to confirm.</p>
              <div class="btnrow">
                <input id="reset_confirm" class="field left" aria-label="Type RESET to confirm factory reset" style="border:1px solid var(--sep);border-radius:8px;padding:8px 10px" placeholder="Type RESET">
                <button class="btn sm danger" id="btn_factory_reset" type="button">Factory Reset</button>
              </div>
            </div>
          </div>
        </section>
      </section>

      <!-- DEBUG -->
      <section id="p_debug" data-page="debug" hidden>
        <h1 class="large">Debug &amp; Hardware Probe</h1>
        <p class="subhead">Read-only T41NQ GPIO/PWM telemetry, live events, and interactive API explorer.</p>
        <div class="btnrow" style="margin-top:12px">
          <button class="btn sm" id="btn_probe" type="button">Refresh Hardware Probe</button>
          <a class="btn sm sec" href="/docs">Open Interactive API Docs</a>
          <a class="btn sm sec" href="/openapi.json" target="_blank" rel="noopener noreferrer">openapi.json</a>
        </div>
        <section style="margin-top:14px">
          <h2 class="hdr">Hardware Pin &amp; Driver Probe</h2>
          <div class="group"><div class="cell col"><pre class="codebox" id="dbg_probe">Loading…</pre></div></div>
        </section>
        <section style="margin-top:14px">
          <h2 class="hdr">System Diagnostics &amp; Events</h2>
          <div class="group"><div class="cell col"><pre class="codebox" id="dbg_info">Loading…</pre></div></div>
        </section>
      </section>
    </div>
  </main>
</div>

<nav class="tabbar" aria-label="Primary Tabs">
  <a class="tab" href="#live" data-route="live"><svg class="ic" aria-hidden="true"><use href="#i-video"/></svg>Live</a>
  <a class="tab" href="#settings" data-route="settings"><svg class="ic" aria-hidden="true"><use href="#i-sliders"/></svg>Settings</a>
  <a class="tab" href="#system" data-route="system"><svg class="ic" aria-hidden="true"><use href="#i-chip"/></svg>System</a>
  <a class="tab" href="#debug" data-route="debug"><svg class="ic" aria-hidden="true"><use href="#i-term"/></svg>Debug</a>
</nav>
<div class="toast" id="toast" role="status" aria-live="polite"></div>

<script>
(function(){
  "use strict";
  __UNIFIED_TZ_JS__
  const $ = (id) => document.getElementById(id);
  const BASE = (function(){
    const p = location.pathname || "/";
    const m = p.match(/^(\/proxy\/[^\/]+)/);
    return m ? m[1] : "";
  })();
  function appUrl(path){
    const s = String(path || "/");
    if(/^https?:\/\//i.test(s) || (BASE && s.startsWith(BASE + "/"))) return s;
    return BASE + (s.startsWith("/") ? s : ("/" + s));
  }
  if(BASE){
    document.querySelectorAll('a[href^="/"]').forEach((a) => {
      const h = a.getAttribute("href");
      if(h && !h.startsWith(BASE + "/")) a.setAttribute("href", appUrl(h));
    });
  }
  const TITLES = {
    live:"Live View & Bulb", settings:"Settings", camera:"Camera & Lighting",
    fusscam:"Fuss-Cam Cloud", wifi:"Wi-Fi", ip:"IP Address & DNS",
    time:"Time Zone", password:"Admin Password", ssh:"Remote Access",
    system:"System", debug:"Debug & Probe"
  };
  let toastTimer = null;
  let sMode = "sd";
  let sirenOn = false;
  let sirenTimer = null;
  let authLocked = false;
  let cameraIp = "";
  let streamResLabel = "1080p HD";
  let sshKeysDirty = false;
  let otaPollTimer = null;
  let wifiPollTimer = null;

  function toast(msg){
    const el = $("toast");
    el.textContent = msg;
    el.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove("show"), 2600);
  }

  function handle401(){
    if(authLocked) return;
    authLocked = true;
    stopTalk(true);
    stopLiveStream();
    stopAiLivePoll();
    if(otaPollTimer){ clearInterval(otaPollTimer); otaPollTimer = null; }
    if(wifiPollTimer){ clearInterval(wifiPollTimer); wifiPollTimer = null; }
    const b = $("auth_banner");
    if(b) b.hidden = false;
    toast("Sign-in required — click Sign In to reload");
  }
  if($("btn_auth_reload")) $("btn_auth_reload").onclick = () => location.reload();

  async function waitUhttpdAndReload(){
    await new Promise((r) => setTimeout(r, 1500));
    for(let i = 0; i < 10; i++){
      await new Promise((r) => setTimeout(r, 500));
      try {
        await fetch(appUrl("/api/status"), { cache: "no-store" });
        break;
      } catch(_) {}
    }
    location.reload();
  }

  async function apiGet(path){
    try {
      const r = await fetch(appUrl(path), { headers: { "Accept": "application/json" }, cache: "no-store" });
      if(r.status === 401) handle401();
      let data = {};
      try { data = await r.json(); } catch(_) {}
      return { ok: r.ok, status: r.status, data };
    } catch(_) {
      return { ok: false, status: 0, networkError: true, data: { error: "network_error", msg: "Connection lost (camera may be switching networks)" } };
    }
  }

  async function apiPost(path, params){
    const body = new URLSearchParams(params || {}).toString();
    try {
      const r = await fetch(appUrl(path), {
        method: "POST",
        headers: {
          "Content-Type": "application/x-www-form-urlencoded",
          "X-CCTV-Request": "1",
          "X-API-Key": "cctv-csrf-1",
          "Accept": "application/json"
        },
        body
      });
      if(r.status === 401) handle401();
      let data = {};
      try { data = await r.json(); } catch(_) {}
      return { ok: r.ok, status: r.status, data };
    } catch(_) {
      return { ok: false, status: 0, networkError: true, data: { error: "network_error", msg: "Connection lost (camera may be switching networks)" } };
    }
  }

  function validWifiInput(ssid, pass){
    if(!ssid || !ssid.trim()) return "Enter a 2.4 GHz Wi-Fi SSID";
    if(ssid.length > 32) return "SSID must be 1–32 characters";
    if(/["\\\r\n]/.test(ssid)) return "SSID cannot contain quotes or backslashes";
    if(pass.length > 0){
      if(/[\r\n]/.test(pass)) return "Password cannot contain line breaks";
      const isHex64 = /^[0-9a-fA-F]{64}$/.test(pass);
      if(!isHex64 && (pass.length < 8 || pass.length > 63)){
        return "WPA2/WPA3 password must be 8–63 characters (or leave blank for an open network)";
      }
    }
    return "";
  }

  function validIpv4(v){
    if(!/^\d{1,3}(\.\d{1,3}){3}$/.test(v)) return false;
    return v.split(".").every((o) => Number(o) >= 0 && Number(o) <= 255);
  }

  function syncIpFields(){
    const isDhcp = $("ip_dhcp").getAttribute("aria-checked") === "true";
    ["ip_addr", "ip_mask", "ip_gw", "ip_dns"].forEach((id) => {
      const el = $(id);
      if(el){ el.disabled = isDhcp; el.style.opacity = isDhcp ? ".45" : "1"; }
    });
  }

  function setSwitch(el, on){
    if(!el) return;
    el.classList.toggle("on", !!on);
    el.setAttribute("aria-checked", on ? "true" : "false");
  }

  function setSeg(containerId, attr, val){
    const box = $(containerId);
    if(!box) return;
    box.querySelectorAll("button").forEach((b) => {
      b.setAttribute("aria-pressed", b.getAttribute(attr) === val ? "true" : "false");
    });
  }

  let curPage = "live";
  function route(){
    let h = (location.hash || "#live").replace(/^#/, "");
    if(!TITLES[h]) h = "live";
    curPage = h;
    document.querySelectorAll("[data-page]").forEach((p) => {
      p.hidden = p.getAttribute("data-page") !== h;
    });
    document.querySelectorAll(".nav[data-route], .tab[data-route]").forEach((a) => {
      const r = a.getAttribute("data-route");
      const active = (r === h) || (r === "settings" && ["camera","fusscam","wifi","ip","time","password","ssh"].includes(h));
      a.classList.toggle("active", active);
      if(active) a.setAttribute("aria-current", "page");
      else a.removeAttribute("aria-current");
    });
    $("top_title").textContent = TITLES[h] || "Wyze Bulb Cam";
    if(h !== "system" && otaPollTimer){ clearInterval(otaPollTimer); otaPollTimer = null; }
    if(h !== "wifi" && wifiPollTimer){ clearInterval(wifiPollTimer); wifiPollTimer = null; }
    if(h === "wifi") refreshWifi();
    if(h === "camera" || h === "ip"){
      refreshConfig();
      if(h === "camera"){ refreshStreamConfig(); refreshRtsp(); refreshOnvif(); }
    }
    if(h === "password") refreshAuth();
    if(h === "time") refreshTime();
    if(h === "debug") refreshDebug();
    if(h === "fusscam") refreshFusscam();
    if(h === "system") refreshUsbStorage();
    if(h === "ssh"){ refreshSsh(); refreshConsoleAuth(); }
    if(h === "live"){ startLiveStream(); startAiLivePoll(); }
    else { stopTalk(); stopLiveStream(); stopAiLivePoll(); }
  }

  // Hardware H.264 live video preview via MSE fMP4 (/api/stream.mp4?stream=sd|hd),
  // with decoupled socket reader + SourceBuffer pump, ManagedMediaSource (iOS Safari)
  // support, live-edge catch-up, and automatic MJPEG fallback for non-MSE browsers.
  const MSE = window.ManagedMediaSource || window.MediaSource || null;
  let liveSession = 0;
  let liveAbort = null;
  let liveMs = null;
  let liveSb = null;
  let liveObjUrl = "";
  let livePumpWake = null;
  let liveRetryTimer = null;
  let liveWaitTimer = null;
  let liveEdgeMedia = null;
  let liveEdgeWall = null;
  const KEEP_BEHIND_S = 10.0;
  const MAX_AHEAD_S = 3.5;
  const MAX_DRIFT_S = 12.0;
  const MAX_BUFFERED_S = 24.0;
  const MIN_TRIM_CHUNK_S = 3.0;

  function setLiveBadge(kind, text){
    const b = $("live_badge");
    const t = $("live_badge_txt");
    if(b) b.className = "livebadge" + (kind ? (" " + kind) : "");
    if(t) t.textContent = text;
  }

  function hex2(n){ return (n & 0xff).toString(16).padStart(2, "0"); }

  function concatU8(a, b){
    if(!a.length) return b;
    if(!b.length) return a;
    const out = new Uint8Array(a.length + b.length);
    out.set(a, 0);
    out.set(b, a.length);
    return out;
  }

  function boxAt(u8, off){
    if(off + 8 > u8.length) return null;
    let size = ((u8[off] << 24) | (u8[off + 1] << 16) | (u8[off + 2] << 8) | u8[off + 3]) >>> 0;
    const type = String.fromCharCode(u8[off + 4], u8[off + 5], u8[off + 6], u8[off + 7]);
    if(size === 1){
      if(off + 16 > u8.length) return null;
      const hi = ((u8[off + 8] << 24) | (u8[off + 9] << 16) | (u8[off + 10] << 8) | u8[off + 11]) >>> 0;
      const lo = ((u8[off + 12] << 24) | (u8[off + 13] << 16) | (u8[off + 14] << 8) | u8[off + 15]) >>> 0;
      size = hi * 4294967296 + lo;
      if(size < 16) return { invalid: true };
      if(off + size > u8.length) return null;
      return { type, size };
    }
    if(size < 8) return { invalid: true };
    if(off + size > u8.length) return null;
    return { type, size };
  }

  function codecFromInit(u8){
    let vcodec = "avc1.42e01f";
    let codecLabel = "H.264";
    let hasAudio = false;
    for(let i = 0; i + 8 < u8.length; i++){
      if(u8[i] === 0x61 && u8[i + 1] === 0x76 && u8[i + 2] === 0x63 && u8[i + 3] === 0x43){
        vcodec = "avc1." + hex2(u8[i + 5]) + hex2(u8[i + 6]) + hex2(u8[i + 7]);
        codecLabel = "H.264";
      } else if(u8[i] === 0x68 && u8[i + 1] === 0x76 && u8[i + 2] === 0x63 && u8[i + 3] === 0x43){
        codecLabel = "H.265";
        if(i + 17 < u8.length){
          const profByte = u8[i + 5];
          const profIdc = profByte & 0x1f;
          const tier = (profByte & 0x20) ? "H" : "L";
          const level = u8[i + 16];
          vcodec = "hvc1." + (profIdc || 1) + ".6." + tier + (level || 93) + ".B0";
        } else {
          vcodec = "hvc1.1.6.L93.B0";
        }
      } else if(u8[i] === 0x6d && u8[i + 1] === 0x70 && u8[i + 2] === 0x34 && u8[i + 3] === 0x61){
        hasAudio = true;
      }
    }
    return {
      vcodec,
      codecLabel,
      hasAudio,
      mime: hasAudio ? ('video/mp4; codecs="' + vcodec + ', mp4a.40.2"') : ('video/mp4; codecs="' + vcodec + '"')
    };
  }

  function waitSbIdle(sb){
    if(!sb || !sb.updating) return Promise.resolve();
    return new Promise((resolve) => {
      let done = false;
      const fin = () => {
        if(done) return;
        done = true;
        clearTimeout(tm);
        sb.removeEventListener("updateend", fin);
        sb.removeEventListener("error", fin);
        resolve();
      };
      const tm = setTimeout(fin, 4000);
      sb.addEventListener("updateend", fin, { once: true });
      sb.addEventListener("error", fin, { once: true });
    });
  }

  function stopLiveStream(){
    liveSession++;
    liveEdgeMedia = null;
    liveEdgeWall = null;
    if(liveRetryTimer){ clearTimeout(liveRetryTimer); liveRetryTimer = null; }
    if(liveWaitTimer){ clearTimeout(liveWaitTimer); liveWaitTimer = null; }
    if(livePumpWake){ const w = livePumpWake; livePumpWake = null; w(); }
    if(liveAbort){ try { liveAbort.abort(); } catch(_) {} liveAbort = null; }
    if(liveMs){
      try { if(liveMs.readyState === "open") liveMs.endOfStream(); } catch(_) {}
      liveMs = null;
    }
    liveSb = null;
    const vid = $("live_video");
    if(vid){
      if(liveObjUrl){ try { URL.revokeObjectURL(liveObjUrl); } catch(_) {} liveObjUrl = ""; }
      vid.removeAttribute("src");
      try { vid.load(); } catch(_) {}
    }
    const img = $("live_img");
    if(img){
      img.onerror = null;
      img.src = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7";
      img.hidden = true;
    }
  }

  function startMjpegFallback(mode, sess){
    if(sess !== liveSession || authLocked) return;
    const vid = $("live_video");
    const img = $("live_img");
    if(vid) vid.hidden = true;
    if(!img) return;
    img.hidden = false;
    setLiveBadge("live", "MJPEG · " + (mode === "hd" ? "720p" : "360p"));
    img.onerror = () => {
      if(sess !== liveSession || authLocked) return;
      setLiveBadge("warn", "Reconnecting…");
      liveRetryTimer = setTimeout(() => { if(sess === liveSession) startLiveStream(); }, 2000);
    };
    img.src = appUrl("/api/stream.mjpg?stream=" + encodeURIComponent(mode) + "&t=" + Date.now());
  }

  function scheduleLiveReconnect(sess, msg){
    if(sess !== liveSession || authLocked) return;
    const liveSec = $("p_live");
    if(!liveSec || liveSec.hidden || document.visibilityState === "hidden") return;
    setLiveBadge("warn", msg || "Reconnecting…");
    if(liveRetryTimer) clearTimeout(liveRetryTimer);
    liveRetryTimer = setTimeout(() => { if(sess === liveSession) startLiveStream(); }, 1500);
  }

  function startLiveStream(){
    stopLiveStream();
    if(authLocked) return;
    const liveSec = $("p_live");
    if(!liveSec || liveSec.hidden || document.visibilityState === "hidden") return;
    const mode = sMode;
    const dl = $("bsnap");
    if(dl) dl.href = appUrl("/api/snapshot.jpg?stream=" + encodeURIComponent(mode));
    const sess = liveSession;
    const vid = $("live_video");
    const img = $("live_img");
    if(!vid) return;
    if(!MSE){
      startMjpegFallback(mode, sess);
      return;
    }
    if(img) img.hidden = true;
    vid.hidden = false;
    vid.playsInline = true;
    if(window.ManagedMediaSource) vid.disableRemotePlayback = true;
    setLiveBadge("warn", "Connecting " + (mode === "hd" ? streamResLabel : "360p") + "…");

    const ms = new MSE();
    liveMs = ms;
    const openPromise = new Promise((resolve, reject) => {
      if(ms.readyState === "open"){ resolve(); return; }
      const tm = setTimeout(() => reject(new Error("sourceopen_timeout")), 5000);
      ms.addEventListener("sourceopen", () => { clearTimeout(tm); resolve(); }, { once: true });
    });
    liveObjUrl = URL.createObjectURL(ms);
    vid.src = liveObjUrl;
    vid.play().catch(() => {});

    runFmp4Session(mode, sess, ms, openPromise);
  }

  async function runFmp4Session(mode, sess, ms, openPromise){
    const vid = $("live_video");
    const abort = new AbortController();
    liveAbort = abort;
    const queue = [];
    let queuedBytes = 0;
    let closed = false;
    const MAX_QUEUED = 4 * 1024 * 1024;

    const wake = () => {
      if(livePumpWake){ const w = livePumpWake; livePumpWake = null; w(); }
    };
    const enqueue = (seg) => {
      queue.push(seg);
      queuedBytes += seg.length;
      while(queuedBytes > MAX_QUEUED && queue.length > 1) queuedBytes -= queue.shift().length;
      wake();
    };

    const trimAndChase = async () => {
      const sb = liveSb;
      if(sess !== liveSession || !sb || !liveMs || liveMs.readyState !== "open") return;
      while(sb.updating){ await waitSbIdle(sb); if(sess !== liveSession) return; }
      const nRanges = sb.buffered.length;
      if(nRanges === 0) return;
      const bStart = sb.buffered.start(0);
      const bEnd = sb.buffered.end(nRanges - 1);
      // If MSE has split buffered ranges and playhead fell into a gap, step over it cleanly
      if(nRanges > 1){
        let inRange = false;
        for(let i = 0; i < nRanges; i++){
          if(vid.currentTime >= sb.buffered.start(i) - 0.05 && vid.currentTime <= sb.buffered.end(i) + 0.05){
            inRange = true;
            break;
          }
        }
        if(!inRange){
          for(let i = 0; i < nRanges; i++){
            if(sb.buffered.start(i) > vid.currentTime){
              try { vid.currentTime = sb.buffered.start(i) + 0.05; } catch(_) {}
              break;
            }
          }
        }
      }
      if(bEnd - vid.currentTime > MAX_AHEAD_S || vid.currentTime < bStart - 0.1){
        try { vid.currentTime = Math.max(bStart, bEnd - 0.5); } catch(_) {}
      }
      if(vid.paused) vid.play().catch(() => {});
      const now = performance.now();
      if(liveEdgeMedia === null || bEnd > liveEdgeMedia + (now - liveEdgeWall) / 1000){
        liveEdgeMedia = bEnd;
        liveEdgeWall = now;
      } else if(liveEdgeMedia + (now - liveEdgeWall) / 1000 - bEnd > MAX_DRIFT_S){
        startLiveStream();
        return;
      }
      // Keep >= KEEP_BEHIND_S behind playhead and batch removals (MIN_TRIM_CHUNK_S)
      // so sb.remove() never prunes inside the active 1-2s GOP or runs every audio packet.
      const keep = Math.max(vid.currentTime - KEEP_BEHIND_S, bEnd - MAX_BUFFERED_S);
      if(keep > bStart + MIN_TRIM_CHUNK_S){
        try { sb.remove(bStart, keep); await waitSbIdle(sb); } catch(_) {}
      }
    };

    const pump = async () => {
      try {
        while(sess === liveSession){
          if(!queue.length){
            if(closed) return;
            await new Promise((r) => { livePumpWake = r; });
            continue;
          }
          const seg = queue.shift();
          queuedBytes -= seg.length;
          const sb = liveSb;
          if(sess !== liveSession || !sb || !liveMs || liveMs.readyState !== "open"){
            if(sess === liveSession && !closed){
              try { abort.abort(); } catch(_) {}
              scheduleLiveReconnect(sess, "Stream reset…");
            }
            return;
          }
          while(sb.updating){ await waitSbIdle(sb); if(sess !== liveSession) return; }
          try {
            sb.appendBuffer(seg);
            await waitSbIdle(sb);
          } catch(err){
            if(err && err.name === "QuotaExceededError"){
              // Aggressive trim on low-quota iOS Safari / mobile MSE
              if(sb.buffered.length > 0){
                const bS = sb.buffered.start(0);
                const bE = sb.buffered.end(sb.buffered.length - 1);
                const cut = Math.max(bS + 0.5, bE - 1.5);
                if(cut > bS){
                  try { sb.remove(bS, cut); await waitSbIdle(sb); } catch(_) {}
                }
              }
              try {
                sb.appendBuffer(seg);
                await waitSbIdle(sb);
                continue;
              } catch(_) {}
            }
            try { abort.abort(); } catch(_) {}
            scheduleLiveReconnect(sess, "Stream reset…");
            return;
          }
          if(sess !== liveSession) return;
          await trimAndChase();
        }
      } catch(_) {
        if(sess === liveSession){
          try { abort.abort(); } catch(_) {}
          scheduleLiveReconnect(sess, "Stream reset…");
        }
      }
    };

    let resp;
    try {
      resp = await fetch(appUrl("/api/stream.mp4?stream=" + encodeURIComponent(mode)), {
        signal: abort.signal,
        cache: "no-store"
      });
    } catch(_) {
      scheduleLiveReconnect(sess, "Reconnecting…");
      return;
    }
    if(sess !== liveSession) return;
    if(resp.status === 401){
      handle401();
      return;
    }
    if(!resp.ok || !resp.body){
      scheduleLiveReconnect(sess, "Stream offline (" + resp.status + ")");
      return;
    }

    const reader = resp.body.getReader();
    let buf = new Uint8Array(0);
    let initDone = false;
    const MAX_BUF_BYTES = 4 * 1024 * 1024;

    const drainMediaBoxes = () => {
      let off = 0;
      while(true){
        const b = boxAt(buf, off);
        if(!b) break;
        if(b.invalid) throw new Error("invalid_mp4_box");
        if(b.type === "moof"){
          const mdat = boxAt(buf, off + b.size);
          if(!mdat) break;
          if(mdat.invalid) throw new Error("invalid_mdat_box");
          if(mdat.type !== "mdat") break;
          const end = off + b.size + mdat.size;
          enqueue(buf.subarray(off, end).slice());
          off = end;
        } else {
          off += b.size;
        }
      }
      if(off > 0) buf = buf.slice(off);
      if(buf.length > MAX_BUF_BYTES) throw new Error("mp4_buf_overflow");
    };

    try {
      while(!initDone){
        const { done, value } = await reader.read();
        if(sess !== liveSession) return;
        if(done){
          scheduleLiveReconnect(sess, "Waiting for stream…");
          return;
        }
        buf = concatU8(buf, value);
        if(buf.length > MAX_BUF_BYTES) throw new Error("init_buf_overflow");
        let off = 0, sawFtyp = false, moovEnd = -1;
        while(true){
          const b = boxAt(buf, off);
          if(!b) break;
          if(b.invalid) throw new Error("invalid_init_box");
          if(b.type === "ftyp") sawFtyp = true;
          else if(b.type === "moov" && sawFtyp){ moovEnd = off + b.size; break; }
          off += b.size;
        }
        if(moovEnd > 0){
          await openPromise;
          if(sess !== liveSession || ms.readyState !== "open") return;
          const info = codecFromInit(buf.subarray(0, moovEnd));
          if(!MSE.isTypeSupported(info.mime)){
            try { abort.abort(); } catch(_) {}
            startMjpegFallback(mode, sess);
            return;
          }
          try {
            liveSb = ms.addSourceBuffer(info.mime);
            liveSb.mode = "segments";
          } catch(_) {
            try { abort.abort(); } catch(_) {}
            startMjpegFallback(mode, sess);
            return;
          }
          enqueue(buf.subarray(0, moovEnd).slice());
          buf = buf.slice(moovEnd);
          drainMediaBoxes();
          initDone = true;
          setLiveBadge("live", info.codecLabel + " · " + (mode === "hd" ? streamResLabel : "360p"));
          pump().catch(() => { try { abort.abort(); } catch(_) {} scheduleLiveReconnect(sess, "Reconnecting…"); });
        }
      }

      while(true){
        const { done, value } = await reader.read();
        if(sess !== liveSession) return;
        if(done) break;
        buf = concatU8(buf, value);
        drainMediaBoxes();
      }
      closed = true;
      wake();
      scheduleLiveReconnect(sess, "Stream ended, reconnecting…");
    } catch(_) {
      if(sess === liveSession) scheduleLiveReconnect(sess, "Reconnecting…");
    }
  }

  // Gentle waiting-stall recovery without tearing down the MSE session
  const lvEl = $("live_video");
  if(lvEl){
    lvEl.addEventListener("waiting", () => {
      if(liveWaitTimer) clearTimeout(liveWaitTimer);
      const s0 = liveSession;
      liveWaitTimer = setTimeout(() => {
        if(s0 !== liveSession || !liveSb || liveSb.buffered.length === 0) return;
        const bStart = liveSb.buffered.start(0);
        const bEnd = liveSb.buffered.end(liveSb.buffered.length - 1);
        if(bEnd - lvEl.currentTime > 0.35){
          try { lvEl.currentTime = Math.max(bStart, bEnd - 0.35); } catch(_) {}
          lvEl.play().catch(() => {});
        }
      }, 2500);
    });
    const clrWait = () => { if(liveWaitTimer){ clearTimeout(liveWaitTimer); liveWaitTimer = null; } };
    lvEl.addEventListener("playing", clrWait);
    lvEl.addEventListener("timeupdate", clrWait);
  }

  // Two-Way Speaking (browser mic -> 16 kHz mono Int16LE PCM -> POST /api/talk -> speaker PA GPIO 63)
  let talkActive = false;
  let talkStarting = false;
  let talkSession = 0;
  let talkAbort = null;
  let talkStream = null;
  let talkCtx = null;
  let talkSrc = null;
  let talkProc = null;
  let talkMuteGain = null;
  let talkPrevMuted = true;
  let talkPcmBuf = [];
  let talkQueue = [];
  let talkSending = false;
  let talkFirstChunk = true;

  function setTalkBtn(active){
    const btn = $("btalk");
    const txt = $("btalk_txt");
    if(!btn) return;
    btn.className = active ? "btn sm danger" : "btn sm sec";
    btn.setAttribute("aria-pressed", active ? "true" : "false");
    if(txt) txt.textContent = active ? "Stop Talk" : "Talk";
  }

  function resampleTo16kInt16(f32, inRate){
    const outRate = 16000;
    const ratio = inRate / outRate;
    const outLen = Math.max(1, Math.floor(f32.length / ratio));
    const out = new Int16Array(outLen);
    for(let i = 0; i < outLen; i++){
      const pos = i * ratio;
      const i0 = Math.floor(pos);
      const i1 = Math.min(i0 + 1, f32.length - 1);
      const frac = pos - i0;
      const v = Math.max(-1, Math.min(1, f32[i0] * (1 - frac) + f32[i1] * frac));
      out[i] = v < 0 ? Math.round(v * 32768) : Math.round(v * 32767);
    }
    return out;
  }

  async function pumpTalkQueue(){
    if(talkSending) return;
    talkSending = true;
    const mySess = talkSession;
    try {
      while(talkActive && mySess === talkSession && talkQueue.length){
        const chunk = talkQueue.shift();
        const app = talkFirstChunk ? "0" : "1";
        talkFirstChunk = false;
        const r = await fetch(appUrl("/api/talk?rate=16000&append=" + app), {
          method: "POST",
          signal: talkAbort ? talkAbort.signal : undefined,
          headers: {
            "Content-Type": "application/octet-stream",
            "X-CCTV-Request": "1",
            "X-API-Key": "cctv-csrf-1"
          },
          body: chunk
        });
        if(r.status === 401){ handle401(); return; }
        if(!r.ok && talkActive && mySess === talkSession){
          toast("Speaker busy (" + r.status + ")");
        }
      }
    } catch(_) {
    } finally {
      talkSending = false;
      if(talkActive && mySess === talkSession && talkQueue.length) pumpTalkQueue();
    }
  }

  function stopTalk(silent){
    const wasActive = talkActive;
    talkSession++;
    talkStarting = false;
    talkActive = false;
    talkPcmBuf = [];
    talkQueue = [];
    if(talkAbort){ try { talkAbort.abort(); } catch(_) {} talkAbort = null; }
    if(talkProc){ try { talkProc.disconnect(); } catch(_) {} talkProc.onaudioprocess = null; talkProc = null; }
    if(talkSrc){ try { talkSrc.disconnect(); } catch(_) {} talkSrc = null; }
    if(talkMuteGain){ try { talkMuteGain.disconnect(); } catch(_) {} talkMuteGain = null; }
    if(talkCtx){ try { talkCtx.close(); } catch(_) {} talkCtx = null; }
    if(talkStream){
      try { talkStream.getTracks().forEach((t) => t.stop()); } catch(_) {}
      talkStream = null;
    }
    setTalkBtn(false);
    if(wasActive){
      const vid = $("live_video");
      if(vid){
        vid.muted = talkPrevMuted;
        $("bmute").textContent = vid.muted ? "Unmute" : "Mute";
        $("bmute").setAttribute("aria-pressed", vid.muted ? "true" : "false");
      }
      fetch(appUrl("/api/talk?action=stop"), {
        method: "POST",
        headers: { "X-CCTV-Request": "1", "X-API-Key": "cctv-csrf-1" },
        keepalive: true
      }).catch(() => {});
      if(!silent) toast("Two-way talk stopped");
    }
  }

  async function startTalk(){
    if(talkActive || talkStarting){ stopTalk(); return; }
    const httpsBanner = $("talk_https_banner");
    const httpsLink = $("talk_https_link");
    if(!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia){
      if(httpsBanner && httpsLink){
        httpsLink.href = "https://" + location.hostname + (location.port && location.port !== "80" ? (":" + location.port) : "") + (location.pathname || "/") + "#live";
        httpsBanner.hidden = false;
      }
      toast("Microphone requires HTTPS — switch to HTTPS to talk");
      return;
    }
    if(httpsBanner) httpsBanner.hidden = true;
    talkStarting = true;
    const mySess = ++talkSession;
    const st = await apiGet("/api/talk");
    if(mySess !== talkSession){ talkStarting = false; return; }
    if(!st.ok || !st.data || !st.data.ready){
      talkStarting = false;
      toast("Camera speaker not ready yet");
      return;
    }
    let stream = null;
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
        video: false
      });
    } catch(err){
      talkStarting = false;
      toast("Mic permission denied");
      return;
    }
    if(mySess !== talkSession){
      try { stream.getTracks().forEach((t) => t.stop()); } catch(_) {}
      talkStarting = false;
      return;
    }
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if(!AudioCtx){
      try { stream.getTracks().forEach((t) => t.stop()); } catch(_) {}
      talkStarting = false;
      toast("Web Audio API not supported in this browser");
      return;
    }
    talkStream = stream;
    try {
      try { talkCtx = new AudioCtx({ sampleRate: 16000 }); } catch(_) { talkCtx = new AudioCtx(); }
      if(talkCtx.state === "suspended") await talkCtx.resume().catch(() => {});
      if(mySess !== talkSession){ stopTalk(true); return; }
      const vid = $("live_video");
      talkPrevMuted = vid ? vid.muted : true;
      if(vid){
        vid.muted = true;
        $("bmute").textContent = "Unmute";
        $("bmute").setAttribute("aria-pressed", "true");
      }
      talkAbort = new AbortController();
      talkStarting = false;
      talkActive = true;
      talkFirstChunk = true;
      talkPcmBuf = [];
      talkQueue = [];
      setTalkBtn(true);

      talkSrc = talkCtx.createMediaStreamSource(talkStream);
      talkProc = talkCtx.createScriptProcessor(4096, 1, 1);
      talkMuteGain = talkCtx.createGain();
      talkMuteGain.gain.value = 0;
      const CHUNK_SAMPLES = 4000; // 250 ms @ 16 kHz = 8000 bytes
      talkProc.onaudioprocess = (ev) => {
        if(!talkActive || mySess !== talkSession) return;
        const inBuf = ev.inputBuffer.getChannelData(0);
        const s16 = resampleTo16kInt16(inBuf, talkCtx.sampleRate || 48000);
        for(let i = 0; i < s16.length; i++) talkPcmBuf.push(s16[i]);
        while(talkPcmBuf.length >= CHUNK_SAMPLES){
          const slice = new Int16Array(talkPcmBuf.splice(0, CHUNK_SAMPLES));
          const u8 = new Uint8Array(slice.buffer);
          if(talkQueue.length >= 2) talkQueue.shift();
          talkQueue.push(u8);
          pumpTalkQueue();
        }
      };
      talkSrc.connect(talkProc);
      talkProc.connect(talkMuteGain);
      talkMuteGain.connect(talkCtx.destination);
      toast("Two-way talk active — speak now");
    } catch(_) {
      stopTalk(true);
      toast("Audio initialization failed");
    }
  }

  document.addEventListener("visibilitychange", () => {
    if(document.visibilityState === "visible"){
      if(curPage === "live" && !authLocked){ startLiveStream(); startAiLivePoll(); }
    } else {
      stopTalk(true); stopLiveStream(); stopAiLivePoll();
    }
  });
  window.addEventListener("pagehide", () => {
    stopTalk(true); stopLiveStream(); stopAiLivePoll();
    if(otaPollTimer){ clearInterval(otaPollTimer); otaPollTimer = null; }
    if(wifiPollTimer){ clearInterval(wifiPollTimer); wifiPollTimer = null; }
    if(sirenTimer){ clearTimeout(sirenTimer); sirenTimer = null; }
  });

  function applyHwState(hw){
    if(!hw) return;
    setSwitch($("sw_bulb"), !!hw.floodlight);
    const br = Number(hw.brightness || 100);
    $("bulb_bright").value = String(br);
    $("bulb_bright_val").textContent = br + "%";
    if(hw.backend) $("cfg_backend").value = hw.backend;
    if(hw.pwm_channel !== undefined) $("cfg_pwm_ch").value = String(hw.pwm_channel);
    if(hw.enable_gpio !== undefined) $("cfg_en_gpio").value = String(hw.enable_gpio);
    const _ch = hw.pwm_channel ?? 7;
    const _pg = hw.pwm_gpio ?? 48;
    const _eg = hw.enable_gpio ?? -1;
    $("bulb_desc").textContent = "Backend: " + (hw.backend || "pwm").toUpperCase() + " · PWM ch " + _ch + " (GPIO " + _pg + ")" + (_eg >= 0 ? " · En GPIO " + _eg : "");
    if(hw.ir_mode) setSeg("seg_ir", "data-ir", hw.ir_mode);
    if(hw.front_led) setSeg("seg_led", "data-led", hw.front_led);
    sirenOn = !!hw.siren;
    $("btn_siren").textContent = sirenOn ? "Stop Siren" : "Sound Siren";
  }

  async function refreshStatus(){
    const [st, hw, ota] = await Promise.all([apiGet("/api/status"), apiGet("/api/hw"), apiGet("/api/ota/status")]);
    if(st.ok && st.data){
      const d = st.data;
      const name = d.name || "Wyze Bulb Cam";
      $("cam_name").textContent = name;
      $("side_name").textContent = name;
      $("cfg_name").value = name;
      if(d.osd_label !== undefined) $("cfg_osd").value = d.osd_label;
      if(d.osd_enabled !== undefined) setSwitch($("cfg_osd_en"), !!d.osd_enabled);
      setSwitch($("cfg_hflip"), !!d.hflip);
      setSwitch($("cfg_vflip"), !!d.vflip);
      if(d.firmware) $("sys_fw").textContent = d.firmware;
      if(d.uptime_sec !== undefined) $("sys_up").textContent = Math.floor(d.uptime_sec / 60) + " min";
      const pwSet = !!d.admin_password_set;
      $("fc_pw_banner").hidden = pwSet;
      const pill = $("status_pill");
      const txt = $("status_txt");
      pill.className = "pill ok";
      txt.textContent = d.fusslink_enabled ? "Fuss-Cam Cloud" : "Air-Gapped LAN";
      if(d.ip) cameraIp = d.ip;
      const host = cameraIp || location.hostname || "camera-ip";
      rtspState = Object.assign({}, rtspState, {
        username: d.rtsp_user || rtspState.username,
        port: Number(d.rtsp_port || rtspState.port || 554),
        auth_required: !!d.rtsp_auth_required,
        ch0_path: d.rtsp_ch0 || rtspState.ch0_path || "ch0",
        ch1_path: d.rtsp_ch1 || rtspState.ch1_path || "ch1"
      });
      onvifState.enabled = d.onvif_enabled !== false;
      renderStreamUrls(host);
      applyAuthState({ auth_enabled: !!d.auth_enabled, username: d.admin_user || "admin" });
    }
    if(hw.ok) applyHwState(hw.data);
    if(ota.ok && ota.data) applyOtaState(ota.data);
    refreshAi();
    refreshAiEvents();
    refreshUsbStorage();
    refreshConsoleAuth();
    refreshStreamConfig();
  }

  let aiEnabledState = false;
  let aiOverlayVisible = true;
  let aiManualHoldUntil = 0;
  let aiLastDets = [];
  let aiLastSeq = -1;
  let aiLastEventsRefreshMs = 0;
  let aiLiveTimer = null;
  let aiLiveAbort = null;
  let aiLiveSession = 0;
  let aiVbW = 1600;
  let aiVbH = 900;

  try {
    const savedOv = localStorage.getItem("wyze_ai_overlay");
    if(savedOv === "0") aiOverlayVisible = false;
  } catch(_) {}

  function syncAiBoxButton(){
    const b = $("bai_box");
    if(b) b.setAttribute("aria-pressed", aiOverlayVisible ? "true" : "false");
  }
  syncAiBoxButton();

  function syncAiOverlayRect(){
    const svg = $("ai_overlay");
    const st = $("live_stage");
    if(!svg || !st) return;
    const sw = st.clientWidth || 0;
    const sh = st.clientHeight || 0;
    if(sw <= 0 || sh <= 0) return;
    const vid = $("live_video");
    const img = $("live_img");
    let natW = 16, natH = 9;
    if(vid && !vid.hidden && vid.videoWidth > 0 && vid.videoHeight > 0){
      natW = vid.videoWidth; natH = vid.videoHeight;
    } else if(img && !img.hidden && img.naturalWidth > 0 && img.naturalHeight > 0){
      natW = img.naturalWidth; natH = img.naturalHeight;
    }
    const mediaAr = natW / natH;
    const stageAr = sw / sh;
    let rw = sw, rh = sh, ox = 0, oy = 0;
    if(stageAr > mediaAr){
      rh = sh; rw = sh * mediaAr; ox = (sw - rw) / 2;
    } else {
      rw = sw; rh = sw / mediaAr; oy = (sh - rh) / 2;
    }
    svg.style.left = ox.toFixed(1) + "px";
    svg.style.top = oy.toFixed(1) + "px";
    svg.style.width = rw.toFixed(1) + "px";
    svg.style.height = rh.toFixed(1) + "px";
    aiVbW = 1600;
    aiVbH = Math.max(400, Math.round(1600 / mediaAr));
    svg.setAttribute("viewBox", "0 0 " + aiVbW + " " + aiVbH);
  }

  (function bindAiOverlayResize(){
    const st = $("live_stage");
    const vid = $("live_video");
    const img = $("live_img");
    if(vid){
      vid.addEventListener("loadedmetadata", () => { syncAiOverlayRect(); renderAiOverlay(aiLastDets); });
      vid.addEventListener("resize", () => { syncAiOverlayRect(); renderAiOverlay(aiLastDets); });
    }
    if(img){
      img.addEventListener("load", () => { syncAiOverlayRect(); renderAiOverlay(aiLastDets); });
    }
    if(typeof ResizeObserver === "function" && st){
      new ResizeObserver(() => { syncAiOverlayRect(); renderAiOverlay(aiLastDets); }).observe(st);
    } else {
      window.addEventListener("resize", () => { syncAiOverlayRect(); renderAiOverlay(aiLastDets); });
    }
  })();

  function renderAiOverlay(dets){
    const svg = $("ai_overlay");
    if(!svg) return;
    if(dets !== undefined) aiLastDets = Array.isArray(dets) ? dets : [];
    svg.textContent = "";
    if(!aiOverlayVisible || !aiLastDets.length) return;
    syncAiOverlayRect();
    const ns = "http://www.w3.org/2000/svg";
    const colors = Object.assign(Object.create(null), { person: "#30D158", vehicle: "#0A84FF", cat: "#FF9F0A", dog: "#BF5AF2" });
    const fills = Object.assign(Object.create(null), {
      person: "rgba(48,209,88,0.12)",
      vehicle: "rgba(10,132,255,0.12)",
      cat: "rgba(255,159,10,0.12)",
      dog: "rgba(191,90,242,0.12)"
    });
    const textCols = Object.assign(Object.create(null), { person: "#000000", vehicle: "#FFFFFF", cat: "#000000", dog: "#FFFFFF" });
    aiLastDets.slice(0, 12).forEach((d) => {
      const b = d.box;
      if(!Array.isArray(b) || b.length < 4) return;
      const rx1 = Math.max(0, Math.min(1, Number(b[0]) || 0)) * aiVbW;
      const ry1 = Math.max(0, Math.min(1, Number(b[1]) || 0)) * aiVbH;
      const rx2 = Math.max(0, Math.min(1, Number(b[2]) || 0)) * aiVbW;
      const ry2 = Math.max(0, Math.min(1, Number(b[3]) || 0)) * aiVbH;
      const x1 = Math.min(rx1, rx2);
      const y1 = Math.min(ry1, ry2);
      const x2 = Math.max(rx1, rx2);
      const y2 = Math.max(ry1, ry2);
      const w = Math.max(12, x2 - x1);
      const h = Math.max(12, y2 - y1);
      const cls = String(d.class || "");
      const col = colors[cls] || "#30D158";
      const rect = document.createElementNS(ns, "rect");
      rect.setAttribute("x", x1.toFixed(1));
      rect.setAttribute("y", y1.toFixed(1));
      rect.setAttribute("width", w.toFixed(1));
      rect.setAttribute("height", h.toFixed(1));
      rect.setAttribute("fill", fills[cls] || "rgba(48,209,88,0.12)");
      rect.setAttribute("stroke", col);
      rect.setAttribute("stroke-width", "4");
      rect.setAttribute("rx", "12");
      svg.appendChild(rect);

      const lbl = (cls || "obj") + " " + Math.round((Number(d.conf) || 0) * 100) + "%";
      const pillW = Math.max(118, lbl.length * 14 + 20);
      const pillH = 32;
      const lx = Math.max(4, Math.min(aiVbW - pillW - 4, x1));
      const ly = (y1 >= pillH + 6) ? (y1 - pillH - 4) : Math.min(aiVbH - pillH - 4, y1 + 6);
      const bg = document.createElementNS(ns, "rect");
      bg.setAttribute("x", lx.toFixed(1));
      bg.setAttribute("y", ly.toFixed(1));
      bg.setAttribute("width", String(pillW));
      bg.setAttribute("height", String(pillH));
      bg.setAttribute("rx", "8");
      bg.setAttribute("fill", col);
      svg.appendChild(bg);

      const txt = document.createElementNS(ns, "text");
      txt.setAttribute("x", (lx + 10).toFixed(1));
      txt.setAttribute("y", (ly + 23).toFixed(1));
      txt.setAttribute("fill", textCols[cls] || "#000000");
      txt.setAttribute("font-size", "22");
      txt.setAttribute("font-weight", "700");
      txt.setAttribute("font-family", "-apple-system,BlinkMacSystemFont,system-ui,sans-serif");
      txt.textContent = lbl;
      svg.appendChild(txt);
    });
  }

  function updateAiStageBadge(running, last){
    const badge = $("ai_stage_badge");
    const txt = $("ai_stage_badge_txt");
    if(!badge || !txt) return;
    const holdActive = Date.now() < aiManualHoldUntil;
    if(!aiOverlayVisible || (!aiEnabledState && !holdActive)){
      badge.hidden = true;
      return;
    }
    badge.hidden = false;
    const dets = (last && Array.isArray(last.detections)) ? last.detections : [];
    const ms = (last && Number(last.inference_ms) > 0) ? Math.round(Number(last.inference_ms)) : 0;
    badge.className = "aibadge" + (dets.length ? " det" : "");
    if(!running && !holdActive){
      txt.textContent = "AI Starting…";
    } else if(dets.length){
      txt.textContent = "AI · " + dets.length + " obj" + (ms ? (" · " + ms + " ms") : "");
    } else {
      txt.textContent = ms ? ("AI · " + ms + " ms") : "AI Live";
    }
  }

  function renderAiDetections(last, forceShow){
    const chips = $("ai_chips");
    if(!chips) return;
    chips.textContent = "";
    const dets = (last && Array.isArray(last.detections)) ? last.detections : [];
    const show = !!forceShow || aiEnabledState || (Date.now() < aiManualHoldUntil);
    renderAiOverlay(show ? dets : []);
    if(!dets.length){
      const sp = document.createElement("span");
      sp.className = "desc";
      sp.textContent = (last && Number(last.inference_ms) > 0) ? ("Clear (" + Math.round(last.inference_ms) + " ms)") : "No detections yet";
      chips.appendChild(sp);
      return;
    }
    dets.slice(0, 8).forEach((d) => {
      const b = document.createElement("span");
      b.className = "tagbadge" + (d.class === "person" ? " good" : "");
      b.textContent = (d.class || "object") + " " + Math.round((Number(d.conf) || 0) * 100) + "%";
      chips.appendChild(b);
    });
  }

  function stopAiLivePoll(){
    aiLiveSession++;
    aiLastSeq = -1;
    if(aiLiveTimer){ clearTimeout(aiLiveTimer); aiLiveTimer = null; }
    if(aiLiveAbort){ try { aiLiveAbort.abort(); } catch(_) {} aiLiveAbort = null; }
  }

  function startAiLivePoll(){
    if(authLocked || curPage !== "live" || document.hidden) return;
    if(!aiOverlayVisible || (!aiEnabledState && Date.now() >= aiManualHoldUntil)){
      stopAiLivePoll();
      return;
    }
    stopAiLivePoll();
    const sess = aiLiveSession;
    const tick = async () => {
      if(authLocked || sess !== aiLiveSession || curPage !== "live" || document.hidden) return;
      if(!aiOverlayVisible || (!aiEnabledState && Date.now() >= aiManualHoldUntil)) return;
      const ac = new AbortController();
      aiLiveAbort = ac;
      let delayMs = 250;
      try {
        const resp = await fetch(appUrl("/api/ai/live"), {
          signal: ac.signal,
          cache: "no-store",
          headers: { "Accept": "application/json" }
        });
        if(sess !== aiLiveSession) return;
        if(resp.status === 401){ handle401(); return; }
        if(resp.ok){
          const d = await resp.json();
          if(sess !== aiLiveSession) return;
          aiEnabledState = !!d.enabled;
          const last = d.last || null;
          const nowHold = Date.now() < aiManualHoldUntil;
          const srvTs = Number(d.server_ts || 0);
          const lastTs = last ? Number(last.ts || 0) : 0;
          const ttlSec = Math.max(6, (Number(d.interval_sec) || 3) * 2 + 2);
          const stale = (srvTs > 0 && lastTs > 0 && (srvTs - lastTs) > ttlSec);
          const seq = last ? Number(last.seq || 0) : 0;

          if(!aiEnabledState && !nowHold){
            renderAiOverlay([]);
            updateAiStageBadge(false, null);
            return;
          } else if(stale && !nowHold){
            renderAiDetections({ inference_ms: last ? last.inference_ms : 0, detections: [] });
            updateAiStageBadge(!!d.running, { inference_ms: last ? last.inference_ms : 0, detections: [] });
          } else {
            if(seq !== aiLastSeq){
              aiLastSeq = seq;
              renderAiDetections(last, nowHold);
              const pill = $("ai_pill");
              if(pill && d.running && last && Number(last.inference_ms) > 0){
                pill.className = "pill ok";
                pill.textContent = "Active · " + Math.round(last.inference_ms) + " ms";
              }
              if(last && Number(last.count || 0) > 0 && (Date.now() - aiLastEventsRefreshMs) > 10000){
                aiLastEventsRefreshMs = Date.now();
                refreshAiEvents();
              }
            }
            updateAiStageBadge(!!d.running, last);
          }
        }
      } catch(_) {
        if(sess !== aiLiveSession) return;
        delayMs = 1000;
      } finally {
        if(aiLiveAbort === ac) aiLiveAbort = null;
      }
      if(!authLocked && sess === aiLiveSession && curPage === "live" && !document.hidden && aiOverlayVisible && (aiEnabledState || Date.now() < aiManualHoldUntil)){
        aiLiveTimer = setTimeout(tick, delayMs);
      }
    };
    tick();
  }

  function applyAiState(d){
    if(!d) return;
    aiEnabledState = !!d.enabled;
    setSwitch($("sw_ai_en"), !!d.enabled);
    setSwitch($("sw_ai_flood"), !!d.floodlight_on_person);
    if($("sw_ai_snap")) setSwitch($("sw_ai_snap"), d.save_snapshot !== false);
    if($("sw_ai_clip")) setSwitch($("sw_ai_clip"), !!d.save_clip);
    if(d.cooldown_sec !== undefined && $("ai_cooldown")){
      const cd = String(d.cooldown_sec);
      if(Array.from($("ai_cooldown").options).some((o) => o.value === cd)) $("ai_cooldown").value = cd;
    }
    if(d.webhook_url !== undefined && $("ai_webhook") && document.activeElement !== $("ai_webhook")){
      $("ai_webhook").value = d.webhook_url || "";
    }
    if($("ai_ev_store_desc")){
      const st = d.event_storage === "sd" ? "microSD (/mnt/mmcblk0p1/ai-events)" : "RAM ring (/tmp/ai-events, max 20)";
      $("ai_ev_store_desc").textContent = "Storage: " + st + " · " + (d.event_count || 0) + " saved";
    }
    if(d.threshold !== undefined){
      const th = Number(d.threshold).toFixed(2);
      const sel = $("ai_thresh");
      if(sel && Array.from(sel.options).some((o) => o.value === th)) sel.value = th;
    }
    if(d.interval_sec !== undefined){
      const iv = String(d.interval_sec);
      const sel = $("ai_interval");
      if(sel && Array.from(sel.options).some((o) => o.value === iv)) sel.value = iv;
    }
    const hwEl = $("ai_hw_desc");
    if(hwEl){
      if(d.nna_ready){
        hwEl.textContent = "T41 NNA " + (d.nna_version || "0x41") + " · " + (d.oram_kb || 384) + " KB ORAM · " + (d.nmem_mb || 8) + " MB nmem (Dual-Core MXUv3)";
      } else {
        hwEl.textContent = "T41 NNA hardware not detected (/dev/soc-nna)";
      }
    }
    const mEl = $("ai_model_txt");
    if(mEl){
      mEl.textContent = d.model_installed ? ((d.model_name || "tinydet.mars") + " (" + (d.model_size_kb || 0) + " KB)") : "Not installed — upload tinydet.mars";
    }
    const pill = $("ai_pill");
    if(pill){
      const ms = d.last && Number(d.last.inference_ms) > 0 ? (" · " + Math.round(d.last.inference_ms) + " ms") : "";
      if(!d.nna_ready){
        pill.className = "pill err"; pill.textContent = "NNA Offline";
      } else if(!d.model_installed){
        pill.className = "pill warn"; pill.textContent = "Model Missing";
      } else if(d.running){
        pill.className = "pill ok"; pill.textContent = "Active" + ms;
      } else if(d.enabled){
        pill.className = "pill warn"; pill.textContent = "Starting…";
      } else {
        pill.className = "pill"; pill.textContent = "Standby (NNA Ready)" + ms;
      }
    }
    if(d.last && d.last.seq !== undefined) aiLastSeq = Number(d.last.seq || 0);
    renderAiDetections(d.last, Date.now() < aiManualHoldUntil);
    updateAiStageBadge(!!d.running, d.last);
    if(curPage === "live" && !document.hidden && aiOverlayVisible && d.enabled && d.model_installed && !aiLiveTimer && !aiLiveAbort){
      startAiLivePoll();
    } else if(!d.enabled && Date.now() >= aiManualHoldUntil){
      stopAiLivePoll();
    }
  }

  async function refreshAi(){
    const r = await apiGet("/api/ai");
    if(r.ok && r.data) applyAiState(r.data);
  }

  function renderAiEvents(d){
    const box = $("ai_events_box");
    if(!box) return;
    const evs = (d && Array.isArray(d.events)) ? d.events : [];
    box.textContent = "";
    if(!evs.length){
      const sp = document.createElement("span");
      sp.className = "desc";
      sp.textContent = "No saved events yet";
      box.appendChild(sp);
      return;
    }
    evs.slice(0, 12).forEach((ev) => {
      const card = document.createElement("a");
      card.href = appUrl("/api/ai/event.jpg?id=" + encodeURIComponent(ev.id || ""));
      card.target = "_blank";
      card.rel = "noopener noreferrer";
      card.style.cssText = "flex:0 0 120px;display:flex;flex-direction:column;gap:4px;text-decoration:none;color:inherit;background:var(--bg);border-radius:10px;padding:6px;border:1px solid var(--sep)";
      if(ev.has_snapshot){
        const img = document.createElement("img");
        img.src = appUrl("/api/ai/event.jpg?id=" + encodeURIComponent(ev.id || ""));
        img.alt = ev.class || "event";
        img.loading = "lazy";
        img.style.cssText = "width:108px;height:61px;object-fit:cover;border-radius:6px;background:#000";
        card.appendChild(img);
      }
      const lbl = document.createElement("span");
      lbl.style.cssText = "font-size:12px;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis";
      lbl.textContent = (ev.class || ev.event || "object") + " " + Math.round((Number(ev.conf) || 0) * 100) + "%";
      const tm = document.createElement("span");
      tm.className = "desc";
      tm.style.fontSize = "11px";
      tm.textContent = (ev.iso || "").replace("T", " ").replace("Z", "").slice(5, 19);
      card.appendChild(lbl);
      card.appendChild(tm);
      box.appendChild(card);
    });
  }

  async function refreshAiEvents(){
    const r = await apiGet("/api/ai/events");
    if(r.ok && r.data) renderAiEvents(r.data);
  }

  let rtspState = { username: "admin", port: 554, auth_required: false, auth_mode: "both", password_set: false, ch0_path: "ch0", ch1_path: "ch1" };
  let onvifState = { enabled: true, discovery: true, events: true, media2: false, auth_required: false, sync_rtsp: true, username: "admin", password_set: false, custom_password_set: false };

  function renderStreamUrls(hostOpt){
    const host = hostOpt || cameraIp || location.hostname || "camera-ip";
    const port = Number(rtspState.port || 554);
    const c0 = rtspState.ch0_path || "ch0";
    const c1 = rtspState.ch1_path || "ch1";
    const cred = rtspState.auth_required ? ((rtspState.username || "admin") + ":<password>@") : "";
    const onvifLine = onvifState.enabled
      ? ("http://" + host + "/onvif/device_service" + (onvifState.auth_required ? ("  (user: " + (onvifState.username || rtspState.username || "admin") + ")") : "  (open / no auth)"))
      : "ONVIF disabled";
    const el = $("rtsp_urls");
    if(el){
      el.textContent = "rtsp://" + cred + host + ":" + port + "/" + c0 + "  (Main)\n"
        + "rtsp://" + cred + host + ":" + port + "/" + c1 + "  (Sub)\n"
        + onvifLine;
    }
  }

  function applyAuthState(a){
    if(!a) return;
    const en = !!a.auth_enabled;
    const u = a.username || "admin";
    if($("pw_user") && document.activeElement !== $("pw_user")) $("pw_user").value = u;
    if($("auth_pill")){
      $("auth_pill").className = en ? "pill ok" : "pill";
      $("auth_pill").textContent = en ? "Protected" : "Open";
    }
    if($("auth_note")){
      $("auth_note").textContent = en
        ? ("HTTP Basic Auth active for \"" + u + "\" · SSH & Fuss-Cam unlocked")
        : "Open on local LAN — set a password to require login";
    }
    if($("btn_pw_clear")) $("btn_pw_clear").hidden = !en;
    if(a.sync_rtsp_onvif !== undefined && $("sw_pw_sync")) setSwitch($("sw_pw_sync"), !!a.sync_rtsp_onvif);
  }

  async function refreshAuth(){
    const r = await apiGet("/api/password");
    if(r.ok && r.data) applyAuthState(r.data);
  }

  function applyRtspState(d){
    if(!d) return;
    rtspState = Object.assign({}, rtspState, d);
    setSwitch($("sw_rtsp_auth"), !!d.auth_required);
    if(d.auth_mode && $("cfg_rtsp_mode")) $("cfg_rtsp_mode").value = d.auth_mode;
    if(d.username !== undefined && $("cfg_rtsp_user")) $("cfg_rtsp_user").value = d.username;
    if(d.port !== undefined && $("cfg_rtsp_port")) $("cfg_rtsp_port").value = String(d.port);
    if(d.ch0_path !== undefined && $("cfg_rtsp_ch0")) $("cfg_rtsp_ch0").value = d.ch0_path;
    if(d.ch1_path !== undefined && $("cfg_rtsp_ch1")) $("cfg_rtsp_ch1").value = d.ch1_path;
    renderStreamUrls();
  }

  async function refreshRtsp(){
    const r = await apiGet("/api/rtsp");
    if(r.ok && r.data) applyRtspState(r.data);
  }

  function syncOnvifCredRows(){
    const sync = $("sw_onvif_sync") && $("sw_onvif_sync").getAttribute("aria-checked") === "true";
    if($("onvif_cred_u_row")) $("onvif_cred_u_row").hidden = sync;
    if($("onvif_cred_p_row")) $("onvif_cred_p_row").hidden = sync;
  }

  function applyOnvifState(d){
    if(!d) return;
    onvifState = Object.assign({}, onvifState, d);
    setSwitch($("sw_onvif_en"), d.enabled !== false);
    setSwitch($("sw_onvif_disc"), d.discovery !== false);
    setSwitch($("sw_onvif_ev"), d.events !== false);
    setSwitch($("sw_onvif_m2"), !!d.media2);
    setSwitch($("sw_onvif_auth"), !!d.auth_required);
    setSwitch($("sw_onvif_sync"), d.sync_rtsp !== false);
    if($("cfg_onvif_user")) $("cfg_onvif_user").value = d.custom_username || (d.sync_rtsp === false ? (d.username || "") : "");
    syncOnvifCredRows();
    renderStreamUrls();
  }

  async function refreshOnvif(){
    const r = await apiGet("/api/onvif");
    if(r.ok && r.data) applyOnvifState(r.data);
  }

  async function refreshStreamConfig(){
    const r = await apiGet("/api/stream/config");
    if(r.ok && r.data){
      const d = r.data;
      if(d.codec && $("sc_codec")) $("sc_codec").value = d.codec;
      if(d.resolution && $("sc_res")){
        $("sc_res").value = d.resolution;
        streamResLabel = d.resolution === "3mp" ? "3MP HD" : (d.resolution === "720p" ? "720p HD" : "1080p HD");
        if($("mhd")) $("mhd").textContent = streamResLabel;
      }
      if(d.bitrate !== undefined && $("sc_bitrate")) $("sc_bitrate").value = String(d.bitrate);
      if(d.fps !== undefined && $("sc_fps")) $("sc_fps").value = String(d.fps);
      [["brightness","iq_bri"],["contrast","iq_con"],["saturation","iq_sat"],["sharpness","iq_shp"]].forEach(([k,id]) => {
        if(d[k] !== undefined && $(id)){ $(id).value = String(d[k]); $(id + "_v").textContent = String(d[k]); }
      });
    }
  }

  function applyOtaState(o){
    if(!o) return;
    if(o.status) $("sys_ota").textContent = o.status;
    if(o.flashing === false && otaPollTimer){
      clearInterval(otaPollTimer);
      otaPollTimer = null;
    }
    const box = $("ota_staged_box");
    const txt = $("ota_staged_txt");
    const isStaged = !!o.staged || !!(o.file && o.type);
    if(isStaged){
      const mb = (Number(o.staged_size || o.size || 0) / 1048576).toFixed(2);
      const partsArr = Array.isArray(o.staged_partitions) ? o.staged_partitions : (Array.isArray(o.partitions) ? o.partitions : []);
      const parts = partsArr.join(" + ");
      const sha = String(o.staged_sha256 || o.sha256 || "");
      const imgType = String(o.staged_type || o.type || "image");
      txt.textContent = "";
      const st = document.createElement("strong");
      st.textContent = o.staged ? "Ready to flash (bootloader untouched): " : "Verified & Ready (bootloader untouched): ";
      txt.appendChild(st);
      txt.appendChild(document.createTextNode(imgType + " · " + mb + " MiB · Partitions: "));
      const pc = document.createElement("code");
      pc.textContent = parts;
      txt.appendChild(pc);
      if(sha){
        const sd = document.createElement("div");
        sd.style.cssText = "font-size:12px;margin-top:2px";
        sd.appendChild(document.createTextNode("SHA-256: "));
        const sc = document.createElement("code");
        sc.textContent = sha.slice(0, 24) + "…";
        sd.appendChild(sc);
        txt.appendChild(sd);
      }
      box.hidden = false;
    } else if(box){
      box.hidden = true;
    }
    if(o.log){
      $("ota_log").hidden = false;
      $("ota_log").textContent = o.log;
    }
  }

  function setWifiBanner(kind, text){
    const el = $("wifi_apply_banner");
    if(!el) return;
    if(!text){ el.hidden = true; el.textContent = ""; return; }
    el.className = "banner" + (kind === "good" ? " good" : (kind === "err" ? " err" : ""));
    el.textContent = text;
    el.hidden = false;
  }

  function applyWifiState(w){
    if(!w) return;
    const pill = $("wifi_status_pill");
    const ssidEl = $("wifi_conn_ssid");
    const descEl = $("wifi_conn_desc");
    const mode = w.mode || "unconfigured";
    const ip = w.ip || "";
    const curSsid = w.connected_ssid || w.ssid || w.saved_ssid || "";
    const rssi = Number(w.rssi || 0);
    const errTxt = w.last_error || w.apply_message || "";
    const isConn = !!w.connected || (mode === "client" && w.wpa_state === "COMPLETED");
    if(isConn){
      pill.className = "pill ok";
      pill.textContent = "Connected";
      ssidEl.textContent = curSsid || "Wi-Fi Connected";
      descEl.textContent = "Associated (2.4 GHz STA)" + (w.wpa_state ? (" · " + w.wpa_state) : "");
    } else if(w.apply_state === "connecting" || w.apply_state === "applying"){
      pill.className = "pill warn";
      pill.textContent = "Connecting…";
      ssidEl.textContent = curSsid || "Connecting…";
      descEl.textContent = errTxt || "Applying Wi-Fi settings…";
    } else if(w.portal_mode || mode === "portal"){
      pill.className = "pill warn";
      pill.textContent = "Setup AP";
      ssidEl.textContent = "THINGINO Setup AP";
      descEl.textContent = "Active until Wi-Fi is configured · Portal IP " + (ip || "172.16.0.1");
    } else if(w.apply_state === "failed" || w.apply_state === "no_ip"){
      pill.className = "pill err";
      pill.textContent = w.apply_state === "no_ip" ? "No IP" : "Failed";
      ssidEl.textContent = curSsid || "Connection Failed";
      descEl.textContent = errTxt || "Check SSID and password, then retry";
    } else if(w.configured || curSsid){
      pill.className = "pill warn";
      pill.textContent = w.wpa_state || "Connecting";
      ssidEl.textContent = curSsid || "Configured";
      descEl.textContent = "Waiting for router association / DHCP lease";
    } else {
      pill.className = "pill";
      pill.textContent = "Not Configured";
      ssidEl.textContent = "No Wi-Fi Network Saved";
      descEl.textContent = "Scan or type a 2.4 GHz SSID below";
    }
    $("wifi_mode_val").textContent = mode === "portal" ? "Setup AP (Captive)" : (mode === "client" ? "2.4 GHz Client (STA)" : mode);
    $("wifi_ip_val").textContent = ip || "—";
    $("wifi_rssi_val").textContent = rssi < 0 ? (rssi + " dBm") : "—";
    if(curSsid && !$("w_ssid").value && mode !== "portal") $("w_ssid").value = curSsid;
  }

  async function refreshWifi(){
    const r = await apiGet("/api/wifi");
    if(r.ok && r.data) applyWifiState(r.data);
    return r;
  }

  async function refreshConfig(){
    const r = await apiGet("/api/config");
    if(r.ok && r.data){
      const d = r.data;
      if(d.name !== undefined) $("cfg_name").value = d.name;
      if(d.osd_label !== undefined) $("cfg_osd").value = d.osd_label;
      if(d.osd_enabled !== undefined) setSwitch($("cfg_osd_en"), !!d.osd_enabled);
      setSwitch($("cfg_hflip"), !!d.hflip);
      setSwitch($("cfg_vflip"), !!d.vflip);
      if(d.bulb_backend) $("cfg_backend").value = d.bulb_backend;
      if(d.pwm_channel !== undefined) $("cfg_pwm_ch").value = String(d.pwm_channel);
      if(d.enable_gpio !== undefined) $("cfg_en_gpio").value = String(d.enable_gpio);
      setSwitch($("ip_dhcp"), d.dhcp !== false);
      if(d.ip !== undefined) $("ip_addr").value = d.ip;
      if(d.mask !== undefined) $("ip_mask").value = d.mask || "255.255.255.0";
      if(d.gw !== undefined) $("ip_gw").value = d.gw;
      if(d.dns !== undefined) $("ip_dns").value = d.dns;
      syncIpFields();
    }
  }

  async function refreshTime(){
    const r = await apiGet("/api/time");
    if(r.ok && r.data){
      const d = r.data;
      if(d.tz_name && TZ[d.tz_name]) $("tz_sel").value = d.tz_name;
      if(d.ntp) $("ntp_srv").value = d.ntp;
      const ut = d.utc_time || d.utc_now;
      if(ut) $("time_now_val").textContent = ut;
    }
  }

  async function refreshSsh(){
    const r = await apiGet("/api/ssh");
    if(r.ok && r.data){
      const d = r.data;
      setSwitch($("ssh_en"), !!d.enabled);
      const cnt = Number(d.key_count ?? d.authorized_keys_count ?? 0);
      $("ssh_desc").textContent = (d.enabled ? (d.running ? "Running" : "Enabled") : "Disabled")
        + " · TCP :22 · " + cnt + (cnt === 1 ? " authorized key" : " authorized keys")
        + " · CLI: ssh-ctl status|on|off";
    }
  }

  function applyConsoleAuth(c){
    if(!c) return;
    const req = !!c.require_login;
    setSwitch($("console_auth_sw"), req);
    $("console_auth_desc").textContent = req
      ? "Enabled — root login & password required on UART (/dev/ttyS1) and USB (/dev/ttyGS0)"
      : "Off — direct passwordless root shell on UART (/dev/ttyS1) and USB (/dev/ttyGS0)";
  }

  async function refreshConsoleAuth(){
    const r = await apiGet("/api/console");
    if(r.ok && r.data) applyConsoleAuth(r.data);
  }

  function applyUsbState(u){
    if(!u) return;
    if(u.mode) setSeg("seg_usb_mode", "data-usb-mode", u.mode);
    const pill = $("usb_state_pill");
    const det = $("usb_detail");
    const ttyStr = u.tty_ready ? "COM Ready (/dev/ttyGS0)" : "COM Offline";
    if(u.usb_exported){
      const isRam = (u.lun_file || "").indexOf("ramdisk") >= 0;
      pill.className = u.usb_ro ? "pill ok" : "pill warn";
      pill.textContent = isRam ? "USB RAM Drive" : (u.usb_ro ? "USB Drive (RO)" : "USB Drive (RW)");
      det.textContent = ttyStr + (isRam ? " · Virtual RAM drive exported to PC (no SD card)" : (" · SD exported to PC" + (u.sd_mounted ? " + mounted in Linux" : " (unmounted in Linux)")));
    } else if(u.ramdisk_mounted){
      pill.className = "pill ok";
      pill.textContent = "RAM Drive Mounted";
      det.textContent = ttyStr + " · USB RAM drive mounted at " + (u.ramdisk_mount_point || "/mnt/usb-ramdisk");
    } else if(u.sd_mounted){
      pill.className = "pill ok";
      pill.textContent = "SD Mounted";
      det.textContent = ttyStr + " · MicroSD mounted at " + (u.mount_point || "/mnt/mmcblk0p1");
    } else if(u.sd_present){
      pill.className = "pill";
      pill.textContent = "SD Inserted";
      det.textContent = ttyStr + " · MicroSD detected (not mounted)";
    } else {
      pill.className = "pill";
      pill.textContent = "No SD Card";
      det.textContent = ttyStr + " · Insert microSD card to mount or share";
    }
    const sel = $("usb_flash_img");
    if(sel){
      const prev = sel.value || "auto";
      sel.textContent = "";
      const o0 = document.createElement("option");
      o0.value = "auto";
      o0.textContent = "Auto-detect firmware on SD / RAM drive";
      sel.appendChild(o0);
      const imgs = Array.isArray(u.images) ? u.images : [];
      imgs.forEach((im) => {
        const o = document.createElement("option");
        o.value = im.name;
        const mb = (Number(im.size || 0) / 1048576).toFixed(2);
        const tag = im.source === "ramdisk" ? " [RAM]" : (im.source === "sd" ? " [SD]" : "");
        o.textContent = im.name + tag + " (" + mb + " MiB)";
        sel.appendChild(o);
      });
      if(Array.from(sel.options).some((o) => o.value === prev)) sel.value = prev;
    }
  }

  async function refreshUsbStorage(){
    const r = await apiGet("/api/usb/storage");
    if(r.ok && r.data) applyUsbState(r.data);
  }

  async function refreshFusscam(){
    const r = await apiGet("/api/fusscam");
    if(r.status === 403){
      $("fc_pw_banner").hidden = false;
      $("fc_state_txt").textContent = "Locked until Admin Password is set";
      return;
    }
    $("fc_pw_banner").hidden = true;
    if(r.ok && r.data){
      setSwitch($("fc_en"), !!r.data.enabled);
      if(r.data.server) $("fc_server").value = r.data.server;
      if(r.data.label) $("fc_label").value = r.data.label;
      if(r.data.stream) $("fc_stream").value = r.data.stream;
      $("fc_state_txt").textContent = r.data.enabled ? ("Enabled · " + (r.data.state || "online")) : "Disabled (LAN-only air-gap)";
      if(r.data.pair_code){
        $("fc_pair_code").textContent = r.data.pair_code;
        $("fc_claim_url").textContent = r.data.claim_url || "";
        $("fc_pair_box").hidden = false;
      } else {
        $("fc_pair_box").hidden = true;
      }
    }
  }

  async function refreshDebug(){
    const [pr, dbg] = await Promise.all([apiGet("/api/hwprobe"), apiGet("/api/debug")]);
    $("dbg_probe").textContent = JSON.stringify(pr.data, null, 2);
    $("dbg_info").textContent = JSON.stringify(dbg.data, null, 2);
  }

  const tzSel = $("tz_sel");
  Object.keys(TZ).forEach((k) => {
    const o = document.createElement("option");
    o.value = k; o.textContent = k; tzSel.appendChild(o);
  });
  tzSel.value = "UTC";

  $("msd").onclick = () => { sMode = "sd"; $("msd").setAttribute("aria-pressed","true"); $("mhd").setAttribute("aria-pressed","false"); startLiveStream(); };
  $("mhd").onclick = () => { sMode = "hd"; $("mhd").setAttribute("aria-pressed","true"); $("msd").setAttribute("aria-pressed","false"); startLiveStream(); };
  $("btalk").onclick = () => { startTalk(); };
  $("bmute").onclick = () => {
    if(talkActive){ toast("Speaker muted during two-way talk"); return; }
    const vid = $("live_video");
    if(!vid) return;
    vid.muted = !vid.muted;
    $("bmute").textContent = vid.muted ? "Unmute" : "Mute";
    $("bmute").setAttribute("aria-pressed", vid.muted ? "true" : "false");
    if(!vid.muted && vid.paused) vid.play().catch(() => {});
  };
  $("brefresh").onclick = () => { startLiveStream(); toast("Reconnecting stream…"); };

  $("sw_bulb").onclick = async () => {
    const next = $("sw_bulb").getAttribute("aria-checked") !== "true";
    const r = await apiPost("/api/hw", { floodlight: next ? "1" : "0", brightness: $("bulb_bright").value });
    if(r.ok){ applyHwState(r.data); toast(next ? "Floodlight ON" : "Floodlight OFF"); } else toast("Failed to toggle floodlight");
  };
  $("bulb_bright").oninput = () => { $("bulb_bright_val").textContent = $("bulb_bright").value + "%"; };
  $("bulb_bright").onchange = async () => {
    const r = await apiPost("/api/hw", { floodlight: "1", brightness: $("bulb_bright").value });
    if(r.ok){ applyHwState(r.data); toast("Brightness " + $("bulb_bright").value + "%"); }
    else { toast((r.data && r.data.error) || "Brightness update failed"); apiGet("/api/hw").then((hr) => { if(hr.ok) applyHwState(hr.data); }); }
  };
  document.querySelectorAll("[data-bright]").forEach((b) => {
    b.onclick = async () => {
      const v = b.getAttribute("data-bright");
      $("bulb_bright").value = v;
      $("bulb_bright_val").textContent = v + "%";
      const r = await apiPost("/api/hw", { floodlight: "1", brightness: v });
      if(r.ok){ applyHwState(r.data); toast("Brightness " + v + "%"); }
      else { toast((r.data && r.data.error) || "Brightness update failed"); apiGet("/api/hw").then((hr) => { if(hr.ok) applyHwState(hr.data); }); }
    };
  });
  document.querySelectorAll("#seg_ir button").forEach((b) => {
    b.onclick = async () => {
      const m = b.getAttribute("data-ir");
      const r = await apiPost("/api/hw", { ir_mode: m });
      if(r.ok){ applyHwState(r.data); toast("IR Mode: " + m); }
      else { toast((r.data && r.data.error) || "IR mode change failed"); apiGet("/api/hw").then((hr) => { if(hr.ok) applyHwState(hr.data); }); }
    };
  });
  document.querySelectorAll("#seg_led button").forEach((b) => {
    b.onclick = async () => {
      const m = b.getAttribute("data-led");
      const r = await apiPost("/api/hw", { front_led: m });
      if(r.ok){ applyHwState(r.data); toast("Status LED: " + m); }
      else { toast((r.data && r.data.error) || "LED mode change failed"); apiGet("/api/hw").then((hr) => { if(hr.ok) applyHwState(hr.data); }); }
    };
  });
  $("btn_siren").onclick = async () => {
    const next = !sirenOn;
    if(sirenTimer){ clearTimeout(sirenTimer); sirenTimer = null; }
    const r = await apiPost("/api/hw", { siren: next ? "1" : "0", duration_sec: "15" });
    if(r.ok){
      applyHwState(r.data);
      toast(next ? "Siren sounding (15 s)" : "Siren stopped");
      if(next){
        sirenTimer = setTimeout(() => {
          sirenTimer = null;
          apiGet("/api/hw").then((hr) => { if(hr.ok) applyHwState(hr.data); });
        }, 16000);
      }
    } else {
      toast((r.data && r.data.error) || "Siren command failed");
      apiGet("/api/hw").then((hr) => { if(hr.ok) applyHwState(hr.data); });
    }
  };
  if($("bai_box")){
    $("bai_box").onclick = () => {
      aiOverlayVisible = !aiOverlayVisible;
      try { localStorage.setItem("wyze_ai_overlay", aiOverlayVisible ? "1" : "0"); } catch(_) {}
      syncAiBoxButton();
      if(aiOverlayVisible){
        aiLastSeq = -1;
        renderAiOverlay();
        if(curPage === "live") startAiLivePoll();
      } else {
        stopAiLivePoll();
        renderAiOverlay([]);
        updateAiStageBadge(false, null);
      }
      toast(aiOverlayVisible ? "Live AI boxes ON" : "Live AI boxes hidden");
    };
  }
  $("sw_ai_en").onclick = async () => {
    const next = $("sw_ai_en").getAttribute("aria-checked") !== "true";
    const r = await apiPost("/api/ai", { enabled: next ? "1" : "0" });
    if(r.ok){
      aiLastSeq = -1;
      applyAiState(r.data);
      if(next && curPage === "live" && aiOverlayVisible) startAiLivePoll();
      else if(!next) stopAiLivePoll();
      toast(next ? "T41 NNA AI Detection ON" : "T41 NNA AI Detection OFF");
    } else toast("AI toggle failed");
  };
  $("sw_ai_flood").onclick = async () => {
    const next = $("sw_ai_flood").getAttribute("aria-checked") !== "true";
    const r = await apiPost("/api/ai", { floodlight_on_person: next ? "1" : "0" });
    if(r.ok){ applyAiState(r.data); toast(next ? "Auto floodlight on person ON" : "Auto floodlight on person OFF"); }
    else toast("Setting failed");
  };
  $("ai_thresh").onchange = async () => {
    const r = await apiPost("/api/ai", { threshold: $("ai_thresh").value });
    if(r.ok){ applyAiState(r.data); toast("AI threshold " + Math.round(Number($("ai_thresh").value) * 100) + "%"); }
    else { toast((r.data && r.data.error) || "Threshold update failed"); refreshAi(); }
  };
  $("ai_interval").onchange = async () => {
    const v = $("ai_interval").value;
    const r = await apiPost("/api/ai", { interval_sec: v });
    if(r.ok){ applyAiState(r.data); toast(v === "0" ? "AI tracking set to Real-Time (~3 FPS)" : ("Background AI interval " + v + " s")); }
    else { toast((r.data && r.data.error) || "Interval update failed"); refreshAi(); }
  };
  $("sw_ai_snap").onclick = async () => {
    const next = $("sw_ai_snap").getAttribute("aria-checked") !== "true";
    const r = await apiPost("/api/ai", { save_snapshot: next ? "1" : "0" });
    if(r.ok){ applyAiState(r.data); toast(next ? "Event snapshots ON" : "Event snapshots OFF"); }
    else { toast((r.data && r.data.error) || "Setting failed"); refreshAi(); }
  };
  $("sw_ai_clip").onclick = async () => {
    const next = $("sw_ai_clip").getAttribute("aria-checked") !== "true";
    const r = await apiPost("/api/ai", { save_clip: next ? "1" : "0" });
    if(r.ok){ applyAiState(r.data); toast(next ? "10 s SD event clips ON" : "SD event clips OFF"); }
    else { toast((r.data && r.data.error) || "Setting failed"); refreshAi(); }
  };
  $("ai_cooldown").onchange = async () => {
    const r = await apiPost("/api/ai", { cooldown_sec: $("ai_cooldown").value });
    if(r.ok){ applyAiState(r.data); toast("Alert cooldown " + $("ai_cooldown").value + " s"); }
    else { toast((r.data && r.data.error) || "Cooldown update failed"); refreshAi(); }
  };
  $("btn_ai_wh_save").onclick = async () => {
    const url = ($("ai_webhook").value || "").trim();
    const r = await apiPost("/api/ai", { webhook_url: url });
    if(r.ok){ applyAiState(r.data); toast(url ? "Webhook saved" : "Webhook cleared (air-gapped)"); }
    else toast((r.data && r.data.error) || "Invalid webhook URL (must start with http:// or https://)");
  };
  $("btn_ai_wh_test").onclick = async () => {
    const btn = $("btn_ai_wh_test");
    btn.disabled = true; btn.textContent = "Testing…";
    const r = await apiPost("/api/ai", { action: "test_webhook" });
    btn.disabled = false; btn.textContent = "Test";
    if(r.ok && r.data && r.data.ok){ toast("Webhook OK (HTTP " + (r.data.http_code || 200) + ")"); }
    else toast((r.data && r.data.error) || "Webhook test failed");
  };
  $("btn_ai_ev_ref").onclick = () => { refreshAiEvents(); refreshAi(); };
  $("btn_ai_ev_clear").onclick = async () => {
    const r = await apiPost("/api/ai/events", { action: "clear" });
    if(r.ok){ toast("AI events cleared"); refreshAiEvents(); refreshAi(); }
    else toast((r.data && r.data.error) || "Failed to clear AI events");
  };
  ["iq_bri","iq_con","iq_sat","iq_shp"].forEach((id) => {
    const el = $(id);
    if(el) el.oninput = () => { $(id + "_v").textContent = el.value; };
  });
  $("btn_save_stream").onclick = async () => {
    const btn = $("btn_save_stream");
    btn.disabled = true; btn.textContent = "Applying…";
    const r = await apiPost("/api/stream/config", {
      codec: $("sc_codec").value,
      resolution: $("sc_res").value,
      bitrate: $("sc_bitrate").value,
      fps: $("sc_fps").value,
      brightness: $("iq_bri").value,
      contrast: $("iq_con").value,
      saturation: $("iq_sat").value,
      sharpness: $("iq_shp").value
    });
    btn.disabled = false; btn.textContent = "Apply Stream & ISP";
    if(r.ok){
      refreshStreamConfig();
      toast(r.data && r.data.restarting ? "Stream saved — restarting encoder…" : "ISP image settings applied live");
    } else {
      toast((r.data && r.data.error) || "Stream save failed");
    }
  };
  $("btn_ai_detect").onclick = async () => {
    const btn = $("btn_ai_detect");
    btn.disabled = true; btn.textContent = "Detecting…";
    const r = await apiPost("/api/ai", { action: "detect" });
    btn.disabled = false; btn.textContent = "Detect Now";
    if(r.ok && r.data && r.data.ok !== false){
      aiOverlayVisible = true;
      syncAiBoxButton();
      aiManualHoldUntil = Date.now() + 8000;
      if(r.data.seq !== undefined) aiLastSeq = Number(r.data.seq || 0);
      renderAiDetections(r.data, true);
      updateAiStageBadge(true, r.data);
      const cnt = Number(r.data.count || 0);
      const ms = Math.round(Number(r.data.inference_ms || 0));
      toast(cnt ? ("Detected " + cnt + " object(s) in " + ms + " ms") : ("Clear (" + ms + " ms)"));
      refreshAi();
      refreshAiEvents();
    } else {
      toast((r.data && r.data.error) || "Detection failed");
    }
  };
  $("btn_ai_model_up").onclick = async () => {
    const inp = $("ai_model_file");
    if(!inp || !inp.files || !inp.files.length){ toast("Select a .mars model file first"); return; }
    const file = inp.files[0];
    if(file.size < 1024 || file.size > 4194304){ toast("Model must be 1 KB – 4 MB (.mars)"); return; }
    const btn = $("btn_ai_model_up");
    btn.disabled = true; btn.textContent = "Uploading…";
    try {
      const resp = await fetch(appUrl("/api/ai/model"), {
        method: "POST",
        headers: { "X-CCTV-Request": "1", "X-API-Key": "cctv-csrf-1", "Content-Type": "application/octet-stream" },
        body: file
      });
      if(resp.status === 401){ handle401(); return; }
      const d = await resp.json().catch(() => ({}));
      if(resp.ok){ applyAiState(d); toast("AI model installed (" + Math.round(file.size / 1024) + " KB)"); }
      else toast(d.error || "Model upload failed");
    } catch(_){
      toast("Model upload failed");
    } finally {
      btn.disabled = false; btn.textContent = "Upload Model";
    }
  };

  ["cfg_osd_en","cfg_hflip","cfg_vflip","fc_en","ip_dhcp","ssh_en","ota_keep_data","sw_pw_sync","sw_rtsp_auth","sw_onvif_en","sw_onvif_disc","sw_onvif_ev","sw_onvif_m2","sw_onvif_auth","sw_onvif_sync"].forEach((id) => {
    const el = $(id);
    if(!el) return;
    el.onclick = () => {
      setSwitch(el, el.getAttribute("aria-checked") !== "true");
      if(id === "ip_dhcp") syncIpFields();
      if(id === "sw_onvif_sync") syncOnvifCredRows();
    };
  });
  syncIpFields();
  syncOnvifCredRows();

  $("btn_copy_urls").onclick = async () => {
    const txt = ($("rtsp_urls") && $("rtsp_urls").textContent) || "";
    try {
      if(navigator.clipboard && navigator.clipboard.writeText){
        await navigator.clipboard.writeText(txt);
      } else {
        const ta = document.createElement("textarea");
        ta.value = txt; document.body.appendChild(ta); ta.select();
        document.execCommand("copy"); document.body.removeChild(ta);
      }
      toast("Stream URLs copied");
    } catch(_) { toast("Copy failed"); }
  };

  $("btn_save_rtsp").onclick = async () => {
    const auth = $("sw_rtsp_auth").getAttribute("aria-checked") === "true";
    const user = $("cfg_rtsp_user").value.trim();
    const pass = $("cfg_rtsp_pass").value;
    const port = Number($("cfg_rtsp_port").value);
    const ch0 = $("cfg_rtsp_ch0").value.trim();
    const ch1 = $("cfg_rtsp_ch1").value.trim();
    if(!/^[A-Za-z0-9._-]{1,32}$/.test(user)){ toast("RTSP username must be 1–32 letters/digits/._-"); return; }
    if(auth && pass.length === 0 && !rtspState.password_set){ toast("Enter an RTSP password (4–64 characters) when enabling RTSP auth"); return; }
    if(pass.length > 0 && (pass.length < 4 || pass.length > 64)){ toast("RTSP password must be 4–64 characters"); return; }
    if(!Number.isInteger(port) || port < 1 || port > 65535){ toast("RTSP port must be 1–65535"); return; }
    const badPath = (p) => !/^[A-Za-z0-9._/-]{1,32}$/.test(p) || p.startsWith("/") || p.endsWith("/") || p.startsWith("-") || p.includes("..");
    if(badPath(ch0) || badPath(ch1)){ toast("Invalid RTSP stream path (no leading/trailing / or ..)"); return; }
    const payload = {
      auth_required: auth ? "1" : "0",
      auth_mode: $("cfg_rtsp_mode").value,
      username: user,
      port: String(port),
      ch0_path: ch0,
      ch1_path: ch1
    };
    if(pass.length > 0) payload.password = pass;
    const r = await apiPost("/api/rtsp", payload);
    if(r.ok && r.data){
      $("cfg_rtsp_pass").value = "";
      applyRtspState(r.data);
      refreshOnvif();
      toast("RTSP settings saved — streamer restarting");
    } else {
      toast((r.data && (r.data.msg || r.data.error)) || "RTSP save failed");
    }
  };

  $("btn_save_onvif").onclick = async () => {
    const sync = $("sw_onvif_sync").getAttribute("aria-checked") === "true";
    const auth = $("sw_onvif_auth").getAttribute("aria-checked") === "true";
    const user = $("cfg_onvif_user").value.trim();
    const pass = $("cfg_onvif_pass").value;
    if(sync && auth && !rtspState.password_set){
      toast("Set an Admin/RTSP password first, or turn off Use RTSP Credentials to enter custom ONVIF credentials");
      return;
    }
    if(!sync && auth && !/^[A-Za-z0-9._-]{1,32}$/.test(user)){
      toast("Enter an ONVIF username (1–32 letters/digits/._-)");
      return;
    }
    if(!sync && auth && pass.length === 0 && !onvifState.custom_password_set){
      toast("Enter an ONVIF password (4–64 characters) for custom ONVIF auth");
      return;
    }
    if(!sync && pass.length > 0 && (pass.length < 4 || pass.length > 64)){
      toast("ONVIF password must be 4–64 characters");
      return;
    }
    const payload = {
      enabled: $("sw_onvif_en").getAttribute("aria-checked") === "true" ? "1" : "0",
      discovery: $("sw_onvif_disc").getAttribute("aria-checked") === "true" ? "1" : "0",
      events: $("sw_onvif_ev").getAttribute("aria-checked") === "true" ? "1" : "0",
      media2: $("sw_onvif_m2").getAttribute("aria-checked") === "true" ? "1" : "0",
      auth_required: auth ? "1" : "0",
      sync_rtsp: sync ? "1" : "0"
    };
    if(!sync){
      if(user || !auth) payload.username = user;
      if(pass.length > 0) payload.password = pass;
    }
    const r = await apiPost("/api/onvif", payload);
    if(r.ok && r.data){
      $("cfg_onvif_pass").value = "";
      applyOnvifState(r.data);
      toast("ONVIF settings saved");
    } else {
      toast((r.data && (r.data.msg || r.data.error)) || "ONVIF save failed");
    }
  };

  $("btn_save_cam").onclick = async () => {
    const r = await apiPost("/api/config", {
      name: $("cfg_name").value,
      osd_enabled: $("cfg_osd_en").getAttribute("aria-checked") === "true" ? "1" : "0",
      osd_label: $("cfg_osd").value,
      hflip: $("cfg_hflip").getAttribute("aria-checked") === "true" ? "1" : "0",
      vflip: $("cfg_vflip").getAttribute("aria-checked") === "true" ? "1" : "0",
      bulb_backend: $("cfg_backend").value,
      pwm_channel: $("cfg_pwm_ch").value,
      enable_gpio: $("cfg_en_gpio").value
    });
    toast(r.ok ? "Camera & lighting saved" : (r.data.error || "Save failed"));
    if(r.ok) refreshStatus();
  };

  $("btn_fc_save").onclick = async () => {
    const r = await apiPost("/api/fusscam", {
      action: "set",
      enabled: $("fc_en").getAttribute("aria-checked") === "true" ? "1" : "0",
      server: $("fc_server").value,
      label: $("fc_label").value,
      stream: $("fc_stream").value
    });
    toast(r.ok ? "Fuss-Cam Cloud updated" : (r.data.error || "Password required (HTTP 403)"));
    refreshFusscam(); refreshStatus();
  };
  $("btn_fc_pair").onclick = async () => {
    const r = await apiPost("/api/fusscam", { action: "pair", server: $("fc_server").value, label: $("fc_label").value });
    toast(r.ok ? "Pairing code ready" : (r.data.error || "Pairing failed"));
    refreshFusscam();
  };
  $("btn_fc_unpair").onclick = async () => {
    const r = await apiPost("/api/fusscam", { action: "unpair" });
    toast(r.ok ? "Unpaired & returned to air-gap" : (r.data.error || "Unpair failed"));
    refreshFusscam(); refreshStatus();
  };
  $("btn_fc_ca_save").onclick = async () => {
    const r = await apiPost("/api/fusscam/ca", { pem: $("fc_ca_pem").value });
    toast(r.ok ? "Custom Root CA saved" : (r.data.error || "CA upload rejected"));
  };
  $("btn_fc_ca_clear").onclick = async () => {
    const r = await apiPost("/api/fusscam/ca", { clear: "1" });
    if(r.ok) $("fc_ca_pem").value = "";
    toast(r.ok ? "Custom Root CA removed" : "Failed");
  };

  $("btn_wifi_refresh").onclick = async () => { await refreshWifi(); toast("Wi-Fi status refreshed"); };
  $("btn_wifi_scan").onclick = async () => {
    const scanBtn = $("btn_wifi_scan");
    const box = $("wifi_list");
    scanBtn.disabled = true;
    scanBtn.textContent = "Scanning…";
    box.textContent = "";
    const waitCell = document.createElement("div");
    waitCell.className = "cell";
    const waitP = document.createElement("p");
    waitP.className = "desc";
    waitP.textContent = "Scanning nearby 2.4 GHz networks…";
    waitCell.appendChild(waitP);
    box.appendChild(waitCell);
    const r = await apiGet("/api/wifi/scan");
    scanBtn.disabled = false;
    scanBtn.textContent = "Scan";
    box.textContent = "";
    const nets = (r.ok && Array.isArray(r.data.networks)) ? r.data.networks : [];
    const src = (r.ok && r.data.source) ? r.data.source : "none";
    if($("wifi_scan_hint")){
      $("wifi_scan_hint").textContent = src === "prescan"
        ? "Showing pre-AP 2.4 GHz scan results (camera is currently hosting Setup AP)."
        : (src === "wpa_cli" || src === "iwlist"
            ? ("Live 2.4 GHz scan via " + src + " (" + nets.length + " network" + (nets.length === 1 ? "" : "s") + ").")
            : "No networks returned — type your 2.4 GHz SSID manually below.");
    }
    if(!nets.length){
      const c = document.createElement("div");
      c.className = "cell";
      const p = document.createElement("p");
      p.className = "desc";
      p.textContent = "No 2.4 GHz networks found. You can still type your SSID manually below.";
      c.appendChild(p);
      box.appendChild(c);
      return;
    }
    nets.forEach((n) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "rowbtn";
      const spL = document.createElement("span");
      spL.className = "grow lbl";
      spL.textContent = n.ssid || "(hidden)";
      const spV = document.createElement("span");
      spV.className = "val";
      spV.textContent = (n.rssi !== undefined ? (n.rssi + " dBm") : "") + (n.security ? (" · " + n.security) : "");
      btn.appendChild(spL);
      btn.appendChild(spV);
      btn.onclick = () => {
        $("w_ssid").value = n.ssid || "";
        if(n.security === "Open") $("w_pass").value = "";
        $("w_pass").focus();
      };
      box.appendChild(btn);
    });
  };
  $("btn_wifi_save").onclick = async () => {
    const ssid = $("w_ssid").value;
    const pass = $("w_pass").value;
    const err = validWifiInput(ssid, pass);
    if(err){
      setWifiBanner("err", err);
      toast(err);
      return;
    }
    clearInterval(wifiPollTimer);
    const btn = $("btn_wifi_save");
    btn.disabled = true;
    btn.textContent = "Connecting…";
    setWifiBanner("warn", "Saving credentials and applying Wi-Fi for \"" + ssid + "\"…");
    const wasPortalHost = (location.hostname === "172.16.0.1");
    const r = await apiPost("/api/wifi", { ssid, pass });
    btn.disabled = false;
    btn.textContent = "Save & Connect Wi-Fi";
    if(r.ok && r.data && r.data.ok){
      const d = r.data;
      const hostHint = (d.hostname ? ("http://" + d.hostname + ".local") : "your router's DHCP lease for this camera");
      if(d.was_portal || wasPortalHost){
        setWifiBanner("good", "Saved \"" + ssid + "\"! Setup AP is switching to Wi-Fi client mode. Reconnect your phone/PC to \"" + ssid + "\" and open " + hostHint + ".");
        toast("Connecting to " + ssid + "…");
        return;
      }
      setWifiBanner("warn", "Credentials saved — connecting to \"" + ssid + "\" (checking link status…)");
      toast("Connecting to " + ssid + "…");
      let tries = 0;
      wifiPollTimer = setInterval(async () => {
        tries += 1;
        const st = await refreshWifi();
        if(st.ok && st.data){
          if(st.data.connected && st.data.ssid === ssid){
            clearInterval(wifiPollTimer);
            setWifiBanner("good", "Connected to \"" + ssid + "\"" + (st.data.ip ? (" · IP " + st.data.ip) : "") + ".");
            toast("Wi-Fi connected!");
          } else if(st.data.apply_state === "failed" || st.data.apply_state === "no_ip"){
            clearInterval(wifiPollTimer);
            setWifiBanner("err", st.data.last_error || st.data.apply_message || "Wi-Fi connection failed — verify SSID/password.");
            toast("Wi-Fi connection failed");
          }
        }
        if(tries >= 12){
          clearInterval(wifiPollTimer);
          setWifiBanner("warn", "Camera is joining \"" + ssid + "\". If the IP changed, open " + hostHint + ".");
        }
      }, 2000);
    } else if(r.networkError && wasPortalHost){
      setWifiBanner("good", "Setup AP closed to join \"" + ssid + "\". Reconnect your phone/PC to \"" + ssid + "\" and open http://ing-wyze-bulbcam.local (or check your router DHCP leases).");
      toast("Switching from Setup AP to " + ssid);
    } else {
      const msg = (r.data && (r.data.msg || r.data.error)) || "Wi-Fi save failed";
      setWifiBanner("err", msg);
      toast(msg);
    }
  };
  $("btn_ip_save").onclick = async () => {
    const isDhcp = $("ip_dhcp").getAttribute("aria-checked") === "true";
    const ip = $("ip_addr").value.trim();
    const mask = $("ip_mask").value.trim() || "255.255.255.0";
    const gw = $("ip_gw").value.trim();
    const dns = $("ip_dns").value.trim();
    if(!isDhcp){
      if(!validIpv4(ip)){ toast("Enter a valid Static IPv4 address"); return; }
      if(!validIpv4(mask)){ toast("Enter a valid Netmask (e.g. 255.255.255.0)"); return; }
      if(gw && !validIpv4(gw)){ toast("Enter a valid Router Gateway IPv4"); return; }
      if(dns && !validIpv4(dns)){ toast("Enter a valid Local DNS IPv4"); return; }
    }
    const r = await apiPost("/api/config", isDhcp
      ? { dhcp: "1", ip: "", mask: "255.255.255.0", gw: "", dns: "" }
      : { dhcp: "0", ip, mask, gw, dns }
    );
    toast(r.ok ? "IP settings saved" : ((r.data && (r.data.msg || r.data.error)) || "Save failed"));
    if(r.ok) refreshConfig();
  };
  $("btn_time_save").onclick = async () => {
    const tz = $("tz_sel").value;
    const r = await apiPost("/api/time", { tz_name: tz, tz_posix: TZ[tz] || "UTC0", ntp: $("ntp_srv").value });
    toast(r.ok ? "Time zone updated" : ((r.data && (r.data.msg || r.data.error)) || "Time update failed"));
    if(r.ok) refreshTime();
  };
  $("btn_pw_save").onclick = async () => {
    const user = ($("pw_user") && $("pw_user").value.trim()) || "admin";
    const p1 = $("pw_new").value, p2 = $("pw_cfm").value;
    if(!/^[A-Za-z0-9._-]{1,32}$/.test(user)){ toast("Username must be 1–32 letters/digits/._-"); return; }
    if(p1.length < 8 || p1.length > 64){ toast("Password must be 8–64 characters"); return; }
    if(p1 !== p2){ toast("Passwords do not match"); return; }
    const sync = $("sw_pw_sync") && $("sw_pw_sync").getAttribute("aria-checked") === "true" ? "1" : "0";
    const r = await apiPost("/api/password", { username: user, password: p1, sync_rtsp_onvif: sync });
    if(r.ok){
      $("pw_new").value = ""; $("pw_cfm").value = "";
      toast("Password saved — reloading to apply login…");
      waitUhttpdAndReload();
    } else {
      toast((r.data && (r.data.msg || r.data.error)) || "Password update failed");
    }
  };
  $("btn_pw_clear").onclick = async () => {
    if(!window.confirm("Remove admin password? Web UI & API will be open on your local LAN and SSH will be disabled.")) return;
    const r = await apiPost("/api/password", { action: "clear" });
    if(r.ok){
      toast("Password removed — reloading…");
      waitUhttpdAndReload();
    } else {
      toast((r.data && (r.data.msg || r.data.error)) || "Failed to remove password");
    }
  };
  if($("ssh_keys")) $("ssh_keys").addEventListener("input", () => { sshKeysDirty = true; });
  $("btn_ssh_save").onclick = async () => {
    const payload = { enabled: $("ssh_en").getAttribute("aria-checked") === "true" ? "1" : "0" };
    if(sshKeysDirty) payload.authorized_keys = $("ssh_keys").value;
    const r = await apiPost("/api/ssh", payload);
    toast(r.ok ? "SSH settings saved" : ((r.data && (r.data.msg || r.data.error)) || "SSH update failed"));
    if(r.ok){ sshKeysDirty = false; refreshSsh(); }
  };
  $("console_auth_sw").onclick = async () => {
    const next = $("console_auth_sw").getAttribute("aria-checked") !== "true";
    const r = await apiPost("/api/console", { require_login: next ? "1" : "0" });
    if(r.ok){ applyConsoleAuth(r.data); toast(next ? "Console login enabled" : "Console login disabled"); }
    else toast(r.data.msg || r.data.error || "Console setting failed");
  };
  $("btn_reboot").onclick = async () => {
    if(!window.confirm("Reboot the camera now?")) return;
    const r = await apiPost("/api/reboot", {});
    toast(r.ok ? "Rebooting camera…" : (r.data.error || "Reboot failed"));
  };
  $("btn_factory_reset").onclick = async () => {
    const c = $("reset_confirm").value.trim();
    const r = await apiPost("/api/factory_reset", { confirm: c });
    toast(r.ok ? "Factory reset scheduled…" : (r.data.error || "Type RESET to confirm"));
  };
  document.querySelectorAll("#seg_usb_mode button").forEach((b) => {
    b.onclick = async () => {
      const m = b.getAttribute("data-usb-mode");
      const r = await apiPost("/api/usb/storage", { action: "mode", mode: m });
      if(r.ok){ applyUsbState(r.data); toast("USB storage mode: " + m); }
      else toast(r.data.msg || r.data.error || "Mode change failed");
    };
  });
  $("btn_ota_upload").onclick = () => {
    const inp = $("ota_file");
    if(!inp || !inp.files || !inp.files.length){ toast("Select a firmware image first"); return; }
    const file = inp.files[0];
    if(file.size > 16777216){ toast("File exceeds 16 MiB SPI NOR limit"); return; }
    $("ota_prog_wrap").hidden = false;
    $("ota_prog_bar").style.width = "0%";
    $("ota_prog_txt").textContent = "Uploading " + file.name + "…";
    $("btn_ota_upload").disabled = true;
    const xhr = new XMLHttpRequest();
    xhr.open("POST", appUrl("/api/ota/upload"), true);
    xhr.setRequestHeader("X-CCTV-Request", "1");
    xhr.setRequestHeader("X-API-Key", "cctv-csrf-1");
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    xhr.upload.onprogress = (ev) => {
      if(ev.lengthComputable){
        const pct = Math.round((ev.loaded / ev.total) * 100);
        $("ota_prog_bar").style.width = pct + "%";
        $("ota_prog_txt").textContent = "Uploading " + file.name + " — " + pct + "%";
      }
    };
    xhr.onload = () => {
      $("btn_ota_upload").disabled = false;
      if(xhr.status === 401){ handle401(); return; }
      let d = {};
      try { d = JSON.parse(xhr.responseText || "{}"); } catch(_) {}
      if(xhr.status >= 200 && xhr.status < 300 && d.ok){
        $("ota_prog_bar").style.width = "100%";
        $("ota_prog_txt").textContent = "Upload verified — bootloader protected";
        applyOtaState(d);
        toast("Image verified (bootloader untouched)");
      } else {
        $("ota_prog_txt").textContent = "Rejected: " + (d.msg || d.error || ("HTTP " + xhr.status));
        toast(d.msg || d.error || "Upload failed");
      }
    };
    xhr.onerror = () => {
      $("btn_ota_upload").disabled = false;
      $("ota_prog_txt").textContent = "Network error during upload";
      toast("Upload network error");
    };
    xhr.send(file);
  };
  $("btn_ota_flash").onclick = async () => {
    const c = $("ota_flash_cfm").value.trim();
    const keepData = $("ota_keep_data").getAttribute("aria-checked") === "true";
    const r = await apiPost("/api/ota/flash", { confirm: c, wipe_data: keepData ? "0" : "1" });
    if(r.ok){
      $("ota_flash_cfm").value = "";
      $("ota_log").hidden = false;
      $("ota_log").textContent = r.data.msg || "Flashing (bootloader untouched)…";
      toast(r.data.msg || "App update started (bootloader untouched)");
      clearInterval(otaPollTimer);
      otaPollTimer = setInterval(async () => {
        const s = await apiGet("/api/ota/status");
        if(s.ok && s.data) applyOtaState(s.data);
      }, 1500);
    } else {
      toast(r.data.msg || r.data.error || "Type FLASH to confirm");
    }
  };
  $("btn_usb_ramdisk").onclick = async () => {
    const r = await apiPost("/api/usb/storage", { action: "ramdisk", size_mb: "20" });
    if(r.ok){ applyUsbState(r.data); toast("20 MiB USB RAM drive ready on PC"); }
    else toast(r.data.msg || r.data.error || "RAM drive failed");
  };
  $("btn_usb_ramdisk_off").onclick = async () => {
    const r = await apiPost("/api/usb/storage", { action: "ramdisk_off" });
    if(r.ok){ applyUsbState(r.data); toast("USB RAM drive freed"); }
    else toast(r.data.msg || r.data.error || "Failed");
  };
  $("btn_usb_exp_rw").onclick = async () => {
    const r = await apiPost("/api/usb/storage", { action: "export", access: "rw" });
    if(r.ok){ applyUsbState(r.data); toast("SD exported over USB (RW)"); }
    else toast(r.data.msg || r.data.error || "Export failed");
  };
  $("btn_usb_exp_ro").onclick = async () => {
    const r = await apiPost("/api/usb/storage", { action: "export", access: "ro" });
    if(r.ok){ applyUsbState(r.data); toast("SD exported over USB (RO)"); }
    else toast(r.data.msg || r.data.error || "Export failed");
  };
  $("btn_usb_mount").onclick = async () => {
    const r = await apiPost("/api/usb/storage", { action: "mount" });
    if(r.ok){ applyUsbState(r.data); toast(r.data.msg || "USB disconnected & SD mounted"); }
    else toast(r.data.msg || r.data.error || "SD mount failed");
  };
  $("btn_usb_refresh").onclick = async () => { await refreshUsbStorage(); toast("USB & SD status refreshed"); };
  $("btn_usb_flash").onclick = async () => {
    const c = $("usb_flash_cfm").value.trim();
    const img = $("usb_flash_img").value || "auto";
    const r = await apiPost("/api/usb/storage", { action: "flash", image: img, confirm: c });
    if(r.ok){ applyUsbState(r.data); $("usb_flash_cfm").value = ""; toast(r.data.msg || "Flashing from SD…"); }
    else toast(r.data.msg || r.data.error || "Type FLASH to confirm");
  };
  $("btn_probe").onclick = refreshDebug;

  window.addEventListener("hashchange", route);
  route();
  refreshStatus();
})();
</script>
</body>
</html>
"""
    return (
        tpl.replace("__FAVICON__", FAVICON_DATA_URI)
           .replace("__APPLE_CSS__", APPLE_CSS.strip())
           .replace("__SVG_SPRITE__", SVG_SPRITE.strip())
           .replace("__UNIFIED_TZ_JS__", UNIFIED_TZ_JS)
    )


def build_setup_html() -> str:
    return rf"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="color-scheme" content="light dark">
<title>Wyze Bulb Cam Setup · Thingino GPL</title>
<link rel="icon" href="{FAVICON_DATA_URI}">
<style>{APPLE_CSS.strip()}
.setup-main{{max-width:520px;margin:0 auto;padding:max(32px,env(safe-area-inset-top)) 16px calc(36px + env(safe-area-inset-bottom))}}
.hero{{display:flex;flex-direction:column;align-items:center;gap:10px;text-align:center;margin-bottom:20px}}
.appicon{{width:64px;height:64px;border-radius:16px;background:var(--accent);color:#FFFFFF;display:flex;align-items:center;justify-content:center}}
</style>
</head>
<body>
{SVG_SPRITE.strip()}
<main class="setup-main">
  <header class="hero">
    <span class="appicon"><svg class="ic" style="width:34px;height:34px;stroke-width:1.8" aria-hidden="true"><use href="#i-bulb"/></svg></span>
    <h1 class="large" style="font-size:28px">Set Up Your Bulb Cam</h1>
    <p class="subhead" style="max-width:380px">Connect <b>2.4 GHz Wi-Fi</b> (ATBM6062S), set your local admin password, and optionally configure your private FussLink relay.</p>
    <p id="setup_meta" style="font-size:12.5px;color:var(--sub)">Wyze Bulb Cam · T41NQ · Thingino GPL</p>
  </header>

  <div class="banner err" id="setup_err" role="alert" hidden style="margin-bottom:14px"><svg class="ic"><use href="#i-alert"/></svg><span id="setup_err_t"></span></div>

  <div id="setup_done" hidden style="margin-bottom:18px">
    <div class="banner good" role="status" style="margin-bottom:14px">
      <svg class="ic"><use href="#i-check"/></svg>
      <div><strong id="setup_done_title">Settings Saved!</strong><div id="setup_done_msg" style="margin-top:4px"></div></div>
    </div>
    <div class="group">
      <ol class="steps">
        <li class="step"><span class="stepn">1</span><div><strong>Reconnect your phone or computer</strong> from the <code>THINGINO-xxxx</code> Setup AP back to your Wi-Fi network (<code id="setup_done_ssid"></code>).</div></li>
        <li class="step"><span class="stepn">2</span><div><strong>Open the camera dashboard</strong> at <code id="setup_done_url"></code> (or check your router's DHCP leases).</div></li>
      </ol>
    </div>
    <a class="btn" href="/" style="margin-top:14px">Open Camera Dashboard</a>
  </div>

  <div id="setup_form">
  <section style="margin-bottom:18px">
    <div style="display:flex;justify-content:space-between;align-items:center;padding:0 16px 7px">
      <h2 class="hdr" style="padding:0">2.4 GHz Wi-Fi Network</h2>
      <button class="btn sm sec" id="s_rescan" type="button">Rescan</button>
    </div>
    <div class="group">
      <div id="setup_aps"><div class="cell"><p class="desc">Loading nearby 2.4 GHz networks…</p></div></div>
      <div class="cell"><label class="lbl" for="s_ssid">Network</label><input id="s_ssid" class="field" maxlength="32" placeholder="Pick above or type" autocapitalize="off" spellcheck="false"></div>
      <div class="cell"><label class="lbl" for="s_pass">Password</label><input id="s_pass" class="field" type="password" maxlength="64" placeholder="8–63 chars (blank for open)"></div>
      <div class="cell"><label class="lbl" for="s_qr">Import WIFI: QR</label><input id="s_qr" class="field left" placeholder="WIFI:T:WPA;S:MyNet;P:…;;"><button class="btn sm sec" id="s_qr_btn" type="button">Fill</button></div>
    </div>
  </section>

  <section style="margin-bottom:18px">
    <h2 class="hdr">Security &amp; Preferences</h2>
    <div class="group">
      <div class="cell"><label class="lbl" for="s_name">Camera Name</label><input id="s_name" class="field" maxlength="32" value="wyze-bulbcam"></div>
      <div class="cell"><label class="lbl" for="s_user">Admin Username</label><input id="s_user" class="field" maxlength="32" value="admin" placeholder="admin" autocapitalize="off" spellcheck="false"></div>
      <div class="cell"><label class="lbl" for="s_pw">Admin Password</label><input id="s_pw" class="field" type="password" maxlength="64" placeholder="Recommended, 8+ chars (protects UI/RTSP/ONVIF/SSH)"></div>
      <div class="cell"><label class="lbl" for="s_tz">Time Zone</label><select id="s_tz" class="field"></select><svg class="ic" style="width:14px;height:14px;color:var(--sub)"><use href="#i-down"/></svg></div>
      <div class="cell"><label class="lbl" for="s_fc">Private FussLink URL</label><input id="s_fc" class="field" maxlength="148" placeholder="Optional (stays disabled by default)"></div>
    </div>
    <p class="foot">Air-gapped by default: zero Wyze cloud endpoints, zero hardcoded external DNS, Setup AP stays active until Wi-Fi is configured, and Fuss-Cam Cloud remains off until explicitly enabled.</p>
  </section>

  <button class="btn" id="s_submit" type="button">Save &amp; Connect</button>
  <a class="btn sec" href="/" style="margin-top:10px">Back to Camera Dashboard</a>
  </div>
</main>
<script>
(function(){{
  "use strict";
  {UNIFIED_TZ_JS}
  const $ = (id) => document.getElementById(id);
  const BASE = (function(){{
    const p = location.pathname || "/";
    const m = p.match(/^(\/proxy\/[^\/]+)/);
    return m ? m[1] : "";
  }})();
  function appUrl(path){{
    const s = String(path || "/");
    if(/^https?:\/\//i.test(s) || (BASE && s.startsWith(BASE + "/"))) return s;
    return BASE + (s.startsWith("/") ? s : ("/" + s));
  }}
  if(BASE){{
    document.querySelectorAll('a[href^="/"]').forEach((a) => {{
      const h = a.getAttribute("href");
      if(h && !h.startsWith(BASE + "/")) a.setAttribute("href", appUrl(h));
    }});
  }}
  Object.keys(TZ).forEach((k) => {{ const o = document.createElement("option"); o.value = k; o.textContent = k; $("s_tz").appendChild(o); }});
  $("s_tz").value = "UTC";

  function unescapeQr(s){{
    return String(s || "").replace(/\\([\\;,:"])/g, "$1");
  }}

  function renderNetworks(nets){{
    const box = $("setup_aps");
    box.textContent = "";
    if(!Array.isArray(nets) || !nets.length){{
      const c = document.createElement("div");
      c.className = "cell";
      const p = document.createElement("p");
      p.className = "desc";
      p.textContent = "Enter your 2.4 GHz Wi-Fi SSID below.";
      c.appendChild(p);
      box.appendChild(c);
      return;
    }}
    nets.forEach((n) => {{
      const b = document.createElement("button");
      b.type = "button"; b.className = "rowbtn";
      const spL = document.createElement("span");
      spL.className = "grow lbl";
      spL.textContent = n.ssid || "";
      const spV = document.createElement("span");
      spV.className = "val";
      spV.textContent = (n.rssi !== undefined ? n.rssi + " dBm" : "") + (n.security ? (" · " + n.security) : "");
      b.appendChild(spL);
      b.appendChild(spV);
      b.onclick = () => {{
        $("s_ssid").value = n.ssid || "";
        if(n.security === "Open") $("s_pass").value = "";
        $("s_pass").focus();
      }};
      box.appendChild(b);
    }});
  }}

  $("s_qr_btn").onclick = () => {{
    const raw = $("s_qr").value.trim().replace(/^WIFI:/i, "");
    const sm = raw.match(/(?:^|;)S:((?:\\.|[^;])*)/);
    const pm = raw.match(/(?:^|;)P:((?:\\.|[^;])*)/);
    if(sm) $("s_ssid").value = unescapeQr(sm[1]);
    if(pm) $("s_pass").value = unescapeQr(pm[1]);
  }};

  $("s_rescan").onclick = async () => {{
    $("s_rescan").disabled = true;
    $("s_rescan").textContent = "Scanning…";
    try {{
      const r = await fetch(appUrl("/api/wifi/scan"), {{ cache: "no-store" }});
      if(!r.ok) throw new Error("HTTP " + r.status);
      const d = await r.json();
      renderNetworks(d.networks || []);
    }} catch(_) {{ renderNetworks([]); }}
    $("s_rescan").disabled = false;
    $("s_rescan").textContent = "Rescan";
  }};

  fetch(appUrl("/api/setup/info"), {{ cache: "no-store" }}).then((r) => {{ if(!r.ok) throw new Error("HTTP " + r.status); return r.json(); }}).then((d) => {{
    if(d.name) $("s_name").value = d.name;
    if(d.firmware) $("setup_meta").textContent = (d.name || "Wyze Bulb Cam") + " · " + d.firmware;
    renderNetworks(d.networks || []);
  }}).catch(() => {{ renderNetworks([]); }});

  function showSetupDone(ssid, host, pwSet){{
    $("setup_form").hidden = true;
    $("setup_done").hidden = false;
    $("setup_done_title").textContent = "Connecting to " + ssid + "…";
    $("setup_done_msg").textContent = "Credentials saved. The Setup AP is now switching to Wi-Fi client mode."
      + (pwSet ? " Admin password saved (SSH & Fuss-Cam unlocked)." : "");
    $("setup_done_ssid").textContent = ssid;
    $("setup_done_url").textContent = "http://" + (host || "wyze-bulbcam") + ".local";
  }}

  $("s_submit").onclick = async () => {{
    $("setup_err").hidden = true;
    const ssid = $("s_ssid").value;
    const pass = $("s_pass").value;
    const adminUser = ($("s_user") && $("s_user").value.trim()) || "admin";
    const adminPass = $("s_pw").value;
    const camName = $("s_name").value.trim() || "wyze-bulbcam";
    if(!ssid.trim() || ssid.length > 32 || /["\\\r\n]/.test(ssid)){{
      $("setup_err_t").textContent = "Enter a valid 2.4 GHz Wi-Fi SSID (1–32 chars, no quotes or backslashes).";
      $("setup_err").hidden = false;
      return;
    }}
    if(pass.length > 0 && !/^[0-9a-fA-F]{{64}}$/.test(pass) && (pass.length < 8 || pass.length > 63)){{
      $("setup_err_t").textContent = "WPA2/WPA3 password must be 8–63 characters (or leave blank for an open network).";
      $("setup_err").hidden = false;
      return;
    }}
    if(adminPass.length > 0 && !/^[A-Za-z0-9._-]{{1,32}}$/.test(adminUser)){{
      $("setup_err_t").textContent = "Admin username must be 1–32 letters, digits, or . _ -";
      $("setup_err").hidden = false;
      return;
    }}
    if(adminPass.length > 0 && (adminPass.length < 8 || adminPass.length > 64)){{
      $("setup_err_t").textContent = "Admin password must be 8–64 characters (or leave blank to set later).";
      $("setup_err").hidden = false;
      return;
    }}
    const tz = $("s_tz").value;
    const body = new URLSearchParams({{
      ssid, pass,
      name: camName, admin_user: adminUser, admin_pass: adminPass,
      tz_name: tz, tz_posix: TZ[tz] || "UTC0", fc_server: $("s_fc").value
    }}).toString();
    $("s_submit").disabled = true;
    $("s_submit").textContent = "Saving & Connecting…";
    try {{
      const r = await fetch(appUrl("/api/setup"), {{
        method: "POST",
        headers: {{ "Content-Type": "application/x-www-form-urlencoded", "X-CCTV-Request": "1", "X-API-Key": "cctv-csrf-1" }},
        body
      }});
      const d = await r.json().catch(() => ({{}}));
      if(r.ok && d.ok){{
        showSetupDone(ssid, d.hostname || camName, adminPass.length >= 8);
      }} else {{
        $("setup_err_t").textContent = d.msg || d.error || "Setup failed";
        $("setup_err").hidden = false;
      }}
    }} catch(_) {{
      if(location.hostname === "172.16.0.1"){{
        showSetupDone(ssid, camName, adminPass.length >= 8);
      }} else {{
        $("setup_err_t").textContent = "Connection interrupted while saving — check camera status.";
        $("setup_err").hidden = false;
      }}
    }}
    $("s_submit").disabled = false;
    $("s_submit").textContent = "Save & Connect";
  }};
}})();
</script>
</body>
</html>
"""


def build_docs_html() -> str:
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="color-scheme" content="light dark">
<title>Wyze Bulb Cam OpenAPI 3.0.3 Docs</title>
<link rel="icon" href="{FAVICON_DATA_URI}">
<style>{APPLE_CSS.strip()}
.docs-wrap{{max-width:860px;margin:0 auto;padding:18px 16px 40px;display:flex;flex-direction:column;gap:16px}}
.meth{{display:inline-block;min-width:54px;text-align:center;padding:3px 8px;border-radius:6px;font:700 12px/1.3 ui-monospace,"SF Mono",monospace;color:#fff}}
.meth.GET{{background:#0066CC}}
.meth.POST{{background:#1E7A35}}
.meth.DELETE{{background:#D70015}}
details.ep{{background:var(--card);border-radius:12px;overflow:hidden}}
details.ep summary{{display:flex;align-items:center;gap:10px;padding:12px 16px;cursor:pointer;list-style:none}}
details.ep .body{{padding:0 16px 14px;border-top:1px solid var(--sep);display:flex;flex-direction:column;gap:8px}}
</style>
</head>
<body>
<header class="topbar">
  <div class="topbrand"><strong style="font-size:16px">Wyze Bulb Cam OpenAPI 3.0.3</strong></div>
  <div class="btnrow">
    <a class="btn sm sec" href="/openapi.json" target="_blank" rel="noopener noreferrer">JSON</a>
    <a class="btn sm" href="/">Dashboard</a>
  </div>
</header>
<main class="docs-wrap">
  <div>
    <h1 class="large" id="api_title">API Reference</h1>
    <p class="subhead" id="api_desc">Zero-CDN Apple HIG interactive REST explorer. All POST &amp; DELETE endpoints enforce <code>X-CCTV-Request: 1</code>.</p>
  </div>
  <div id="ep_list" style="display:flex;flex-direction:column;gap:10px">Loading OpenAPI schema…</div>
</main>
<script>
(function(){{
  "use strict";
  const BASE = (function(){{
    const p = location.pathname || "/";
    const m = p.match(/^(\\/proxy\\/[^\\/]+)/);
    return m ? m[1] : "";
  }})();
  function appUrl(path){{
    const s = String(path || "/");
    if(/^https?:\\/\\//i.test(s) || (BASE && s.startsWith(BASE + "/"))) return s;
    return BASE + (s.startsWith("/") ? s : ("/" + s));
  }}
  if(BASE){{
    document.querySelectorAll('a[href^="/"]').forEach((a) => {{
      const h = a.getAttribute("href");
      if(h && !h.startsWith(BASE + "/")) a.setAttribute("href", appUrl(h));
    }});
  }}
  fetch(appUrl("/openapi.json"), {{ cache: "no-store" }}).then((r) => {{
    if(!r.ok) throw new Error("HTTP " + r.status);
    return r.json();
  }}).then((spec) => {{
    document.getElementById("api_title").textContent = spec.info.title + " (" + spec.info.version + ")";
    document.getElementById("api_desc").textContent = spec.info.description;
    const list = document.getElementById("ep_list");
    list.textContent = "";
    Object.entries(spec.paths || {{}}).forEach(([path, methods]) => {{
      Object.entries(methods).forEach(([m, op]) => {{
        const M = m.toUpperCase();
        const det = document.createElement("details");
        det.className = "ep";
        const sum = document.createElement("summary");
        const mb = document.createElement("span");
        mb.className = "meth " + (M === "DELETE" ? "DELETE" : (M === "POST" ? "POST" : "GET"));
        mb.textContent = M;
        const pc = document.createElement("code");
        pc.style.fontSize = "13.5px";
        pc.textContent = path;
        const sdesc = document.createElement("span");
        sdesc.className = "desc";
        sdesc.style.marginLeft = "auto";
        sdesc.textContent = op.summary || "";
        sum.appendChild(mb); sum.appendChild(pc); sum.appendChild(sdesc);
        const bodyDiv = document.createElement("div");
        bodyDiv.className = "body";
        const bdesc = document.createElement("p");
        bdesc.className = "desc";
        bdesc.textContent = op.description || op.summary || "";
        bodyDiv.appendChild(bdesc);
        let qIn = null;
        if(Array.isArray(op.parameters) && op.parameters.length){{
          const qHint = document.createElement("p");
          qHint.className = "desc";
          qHint.textContent = "Query params: " + op.parameters.map((p) => p.name + (p.required ? "*" : "")).join(", ");
          bodyDiv.appendChild(qHint);
          qIn = document.createElement("input");
          qIn.className = "field left";
          qIn.setAttribute("aria-label", "Query parameters for " + M + " " + path);
          qIn.style.cssText = "border:1px solid var(--sep);border-radius:8px;padding:7px 10px;max-width:none";
          qIn.placeholder = op.parameters.map((p) => p.name + "=").join("&");
          bodyDiv.appendChild(qIn);
        }}
        let ta = null;
        const rbContent = (op.requestBody && op.requestBody.content) || {{}};
        const isBinary = !!rbContent["application/octet-stream"] && !rbContent["application/x-www-form-urlencoded"];
        if(M === "POST"){{
          const formProps = rbContent["application/x-www-form-urlencoded"] && rbContent["application/x-www-form-urlencoded"].schema && rbContent["application/x-www-form-urlencoded"].schema.properties;
          if(formProps){{
            const pHint = document.createElement("p");
            pHint.className = "desc";
            pHint.textContent = "Form fields: " + Object.keys(formProps).join(", ");
            bodyDiv.appendChild(pHint);
          }} else if(isBinary){{
            const pHint = document.createElement("p");
            pHint.className = "desc";
            pHint.textContent = "Raw binary upload (Content-Type: application/octet-stream)";
            bodyDiv.appendChild(pHint);
          }}
          ta = document.createElement("textarea");
          ta.className = "codein";
          ta.setAttribute("aria-label", "Request body for " + M + " " + path);
          ta.rows = 2;
          ta.placeholder = isBinary ? "(Raw binary body — use dashboard upload or curl --data-binary)" : "key=value&key2=value2";
          bodyDiv.appendChild(ta);
        }}
        const brow = document.createElement("div");
        brow.className = "btnrow";
        const tryBtn = document.createElement("button");
        tryBtn.className = "btn sm";
        tryBtn.type = "button";
        tryBtn.textContent = "Try it out";
        brow.appendChild(tryBtn);
        bodyDiv.appendChild(brow);
        const out = document.createElement("pre");
        out.className = "codebox";
        out.hidden = true;
        bodyDiv.appendChild(out);
        det.appendChild(sum);
        det.appendChild(bodyDiv);
        tryBtn.onclick = async () => {{
          const ac = new AbortController();
          const opts = {{ method: M, signal: ac.signal, headers: {{ "Accept": "application/json" }} }};
          if(M === "POST" || M === "DELETE"){{
            opts.headers["X-CCTV-Request"] = "1";
            opts.headers["X-API-Key"] = "cctv-csrf-1";
          }}
          if(M === "POST"){{
            opts.headers["Content-Type"] = isBinary ? "application/octet-stream" : "application/x-www-form-urlencoded";
            opts.body = ta ? ta.value : "";
          }}
          const qs = (qIn && qIn.value.trim()) ? ("?" + qIn.value.trim().replace(/^\\?/, "")) : "";
          out.hidden = false;
          out.textContent = "Requesting…";
          try {{
            const r = await fetch(appUrl(path + qs), opts);
            const ct = (r.headers.get("content-type") || "").toLowerCase();
            if(ct.startsWith("video/") || ct.startsWith("multipart/") || ct.startsWith("image/") || ct.startsWith("application/octet-stream")){{
              try {{ ac.abort(); }} catch(_) {{}}
              out.textContent = "HTTP " + r.status + " (" + ct + ")\\nBinary/streaming response headers verified (stream closed safely).";
              return;
            }}
            const txt = await r.text();
            out.textContent = "HTTP " + r.status + "\\n" + txt.slice(0, 16384);
          }} catch(err) {{
            out.textContent = "Request failed: " + (err && err.message ? err.message : String(err));
          }}
        }};
        list.appendChild(det);
      }});
    }});
  }}).catch((e) => {{ document.getElementById("ep_list").textContent = "Failed loading /openapi.json: " + e; }});
}})();
</script>
</body>
</html>
"""


def build_openapi() -> dict:
    def op(
        summary: str,
        desc: str = "",
        params: list | None = None,
        query_params: list | None = None,
        binary: bool = False,
        binary_required: bool = True,
        resp_ct: str = "application/json",
        public: bool = False,
        csrf: bool = False,
        errors: list[str] | None = None,
    ) -> dict:
        o: dict = {
            "summary": summary,
            "description": desc or summary,
            "responses": {
                "200": {
                    "description": "OK",
                    "content": {resp_ct: {"schema": {"type": "string", "format": "binary"} if resp_ct != "application/json" else {"type": "object"}}},
                }
            },
        }
        err_list = errors if errors is not None else (["405"] if public else ["401", "405"])
        for code in err_list:
            o["responses"][code] = {"description": {"400": "Bad Request", "401": "Unauthorized", "403": "Forbidden", "404": "Not Found", "405": "Method Not Allowed", "409": "Conflict", "413": "Payload Too Large", "502": "Bad Gateway", "503": "Service Unavailable", "504": "Gateway Timeout", "507": "Insufficient Storage"}.get(code, "Error")}
        if public:
            o["security"] = []
        param_list: list[dict] = []
        if csrf:
            param_list.append({"$ref": "#/components/parameters/CsrfHeader"})
        if query_params:
            param_list.extend(
                {
                    "name": qp[0],
                    "in": "query",
                    "required": bool(qp[2]) if len(qp) > 2 else False,
                    "description": qp[1],
                    "schema": {"type": "string"},
                }
                for qp in query_params
            )
        if param_list:
            o["parameters"] = param_list
        if binary:
            o["requestBody"] = {
                "required": binary_required,
                "content": {
                    "application/octet-stream": {
                        "schema": {"type": "string", "format": "binary"}
                    }
                },
            }
        elif params:
            o["requestBody"] = {
                "content": {
                    "application/x-www-form-urlencoded": {
                        "schema": {
                            "type": "object",
                            "properties": {k: {"type": "string"} for k in params},
                        }
                    }
                }
            }
        return o

    password_path_item = {
        "get": op("Read Web UI/API Basic Auth status, admin username, and RTSP/ONVIF sync preference"),
        "post": op(
            "Set admin username/password (protects Web UI, REST API, SSH, Fuss-Cam, and optionally syncs RTSP/ONVIF) or remove password (action=clear)",
            params=["username", "admin_user", "password", "admin_pass", "sync_rtsp_onvif", "action"],
            csrf=True,
            errors=["400", "401", "403", "405", "409"],
        ),
    }

    return {
        "openapi": "3.0.3",
        "info": {
            "title": "Wyze Bulb Cam Thingino GPL Open Camera API",
            "version": "1.0.0",
            "description": (
                "HTTP (:80) and mbedTLS HTTPS (:443) REST API for Wyze Bulb Cam (Ingenic T41NQ, GC3003A, ATBM6062S) "
                "with E26 white floodlight PWM7 dimming, IR-cut night vision, deterrent siren, UDCP v1 Fuss-Cam Cloud "
                "(air-gapped enabled=0 by default, HTTP 403 until admin password is set), configurable HTTP Basic Auth, "
                "configurable RTSP (:554/ch0 & /ch1), and configurable ONVIF."
            ),
        },
        "security": [{"BasicAuth": []}],
        "components": {
            "securitySchemes": {
                "BasicAuth": {"type": "http", "scheme": "basic"},
            },
            "parameters": {
                "CsrfHeader": {
                    "name": "X-CCTV-Request",
                    "in": "header",
                    "required": True,
                    "description": "CSRF protection header required on all POST/DELETE endpoints (value: 1)",
                    "schema": {"type": "string", "enum": ["1"]},
                }
            },
        },
        "paths": {
            "/api/status": {"get": op("Device status, LAN IP, firmware version, air-gap state, and capabilities")},
            "/api/hw": {
                "get": op("Read E26 floodlight bulb, brightness, IR mode, status LED, and siren state"),
                "post": op("Control E26 floodlight, brightness (1-100), IR mode, status LED, or siren",
                           params=["floodlight", "brightness", "ir_mode", "front_led", "siren", "duration_sec"],
                           csrf=True,
                           errors=["400", "401", "403", "405"]),
            },
            "/api/config": {
                "get": op("Read camera, OSD watermark, network, lighting, and bulb backend configuration"),
                "post": op("Update camera name, OSD watermark enable/label, flip, NTP/TZ, LED/floodlight/brightness, bulb driver backend, or IPv4 settings",
                           params=["name", "osd_enabled", "osd_label", "label", "ntp", "tz", "led", "floodlight", "brightness", "hflip", "vflip", "bulb_backend", "pwm_channel", "enable_gpio", "dhcp", "ip", "mask", "gw", "dns"],
                           csrf=True,
                           errors=["400", "401", "403", "405"]),
            },
            "/api/fusscam": {
                "get": op("Read Fuss-Cam Cloud (UDCP v1) status (HTTP 403 until admin password is set)", errors=["401", "403", "405"]),
                "post": op("Configure, pair, or unpair Fuss-Cam Cloud (HTTP 403 until admin password is set)",
                           params=["action", "enabled", "server", "label", "stream"],
                           csrf=True,
                           errors=["400", "401", "403", "405", "502"]),
            },
            "/api/fusscam/ca": {
                "get": op("Check whether a custom self-hosted Root CA PEM is installed", errors=["401", "403", "405"]),
                "post": op("Upload or clear custom self-hosted Root CA PEM (HTTP 403 until admin password is set)",
                           params=["pem", "clear"],
                           csrf=True,
                           errors=["400", "401", "403", "405"]),
            },
            "/api/wifi/scan": {"get": op("Scan nearby 2.4 GHz Wi-Fi networks (ATBM6062S live wpa_cli/iwlist or pre-AP cache)")},
            "/api/wifi": {
                "get": op("Read Wi-Fi connection status, mode (portal/client), SSID, IPv4, RSSI, and apply progress"),
                "post": op("Validate, save, and apply 2.4 GHz Wi-Fi STA credentials (tears down Setup AP and switches to STA)",
                           params=["ssid", "pass"],
                           csrf=True,
                           errors=["400", "401", "403", "405"]),
            },
            "/api/time": {
                "get": op("Read configured IANA/POSIX time zone, NTP server, and current UTC clock"),
                "post": op("Configure IANA/POSIX time zone and NTP server (persisted via Thingino timectl)",
                           params=["tz_name", "tz_posix", "ntp"],
                           csrf=True,
                           errors=["400", "401", "403", "405"]),
            },
            "/api/password": password_path_item,
            "/api/auth": password_path_item,
            "/api/rtsp": {
                "get": op("Read RTSP authentication requirement, auth mode (digest, both, or basic), username, port, and stream paths (never returns plaintext password)"),
                "post": op(
                    "Configure RTSP authentication, auth mode (digest|both|basic), username, password, port, and ch0/ch1 endpoints (updates ONVIF URIs and restarts Prudynt)",
                    params=["auth_required", "auth_mode", "username", "password", "port", "ch0_path", "ch1_path"],
                    csrf=True,
                    errors=["400", "401", "403", "405"],
                ),
            },
            "/api/onvif": {
                "get": op("Read ONVIF enabled state, WS-Discovery, events, Media2, auth requirement, and credential sync mode"),
                "post": op(
                    "Enable/disable ONVIF, WS-Discovery, events, Media2 (H.265), authentication requirement, or custom ONVIF username/password",
                    params=["enabled", "discovery", "events", "media2", "auth_required", "sync_rtsp", "username", "password"],
                    csrf=True,
                    errors=["400", "401", "403", "405"],
                ),
            },
            "/api/ssh": {
                "get": op("Read Dropbear SSH enabled state and authorized keys count"),
                "post": op("Enable/disable Dropbear SSH (requires admin password or SSH key) and update Ed25519 authorized_keys",
                           params=["enabled", "authorized_keys"],
                           csrf=True,
                           errors=["400", "401", "403", "405"]),
            },
            "/api/console": {
                "get": op("Read serial console (UART ttyS1 & USB ttyGS0) login-prompt state"),
                "post": op("Enable or disable login prompt on UART & USB serial consoles",
                           params=["require_login"],
                           csrf=True,
                           errors=["400", "401", "403", "405"]),
            },
            "/api/stream.mp4": {
                "get": op(
                    "Live hardware H.264/H.265 fragmented MP4 stream (stream=sd 640x360 ch1 or stream=hd 1920x1080 ch0 + AAC)",
                    query_params=[("stream", "sd or hd"), ("ch", "0 or 1")],
                    resp_ct="video/mp4",
                    errors=["401", "405", "503"],
                )
            },
            "/api/stream.mjpg": {
                "get": op(
                    "Live multipart MJPEG fallback stream for browsers without MSE support (stream=sd or stream=hd)",
                    query_params=[("stream", "sd or hd"), ("ch", "0 or 1")],
                    resp_ct="multipart/x-mixed-replace",
                    errors=["401", "405"],
                )
            },
            "/api/talk": {
                "get": op("Check two-way speaking speaker output readiness (/run/prudynt/audio_out, 16 kHz mono s16le PCM)"),
                "post": op(
                    "Stream raw 16 kHz mono signed 16-bit LE PCM audio chunk to camera speaker PA (GPIO 63) or stop (?action=stop)",
                    query_params=[("action", "stop to end playback"), ("rate", "Sample rate 8000-48000 (default 16000)"), ("append", "1 to queue, 0 to replace")],
                    binary=True,
                    binary_required=False,
                    csrf=True,
                    errors=["400", "401", "403", "405", "413", "503", "504"],
                ),
            },
            "/api/snapshot": {
                "get": op(
                    "Alias for /api/snapshot.jpg (NVR snapshot probe compatibility; supports ?token=<thingino-api.key>)",
                    query_params=[("stream", "hd or sd"), ("token", "Optional ONVIF API token")],
                    resp_ct="image/jpeg",
                )
            },
            "/api/snapshot.jpg": {
                "get": op(
                    "Capture current JPEG snapshot from Prudynt-T (supports ?token=<thingino-api.key> for ONVIF GetSnapshotUri)",
                    query_params=[("stream", "hd or sd"), ("token", "Optional ONVIF API token")],
                    resp_ct="image/jpeg",
                )
            },
            "/api/events": {"get": op("List recent UDCP v1 camera events (/run/fusslink/events.jsonl)")},
            "/api/ai/live": {
                "get": op("Ultra-fast live T41 NNA detection feed (<5 ms, enables adaptive ~3 FPS tracking while polled and AI is enabled)"),
            },
            "/api/ai": {
                "get": op("Read Ingenic T41 NNA hardware status, Mars model state, config, webhook, and latest object detections"),
                "post": op(
                    "Configure T41 NNA AI detection/webhook or trigger immediate inference (action=detect) or webhook test (action=test_webhook)",
                    params=["action", "enabled", "threshold", "interval_sec", "floodlight_on_person", "floodlight_hold_sec", "save_snapshot", "save_clip", "cooldown_sec", "webhook_url"],
                    csrf=True,
                    errors=["400", "401", "403", "405", "503"],
                ),
            },
            "/api/ai/events": {
                "get": op("List saved T41 NNA AI detection events (microSD or RAM ring)"),
                "post": op("Clear saved AI detection events (action=clear)", params=["action"], csrf=True, errors=["400", "401", "403", "405"]),
                "delete": op("Delete all saved AI detection snapshots, clips, and metadata", csrf=True, errors=["401", "403", "405"]),
            },
            "/api/ai/event.jpg": {
                "get": op(
                    "Download saved JPEG snapshot for a specific AI event (?id=<event_id>)",
                    query_params=[("id", "AI event identifier (e.g. ai-1700000001)", True)],
                    resp_ct="image/jpeg",
                    errors=["400", "401", "404", "405"],
                ),
            },
            "/api/ai/model": {
                "post": op(
                    "Upload raw binary .mars neural network model (<=4 MiB, MARS magic verified) to /etc/models/tinydet.mars",
                    binary=True,
                    csrf=True,
                    errors=["400", "401", "403", "405", "409", "413", "507"],
                ),
            },
            "/api/stream/config": {
                "get": op("Read OpenIMP video stream (codec, resolution, bitrate, fps) and open-tx-isp IQ settings"),
                "post": op(
                    "Configure OpenIMP codec (H264/H265), resolution (1080p/720p/3mp), bitrate, fps, and live ISP IQ (brightness/contrast/saturation/sharpness)",
                    params=["codec", "resolution", "bitrate", "fps", "brightness", "contrast", "saturation", "sharpness"],
                    csrf=True,
                    errors=["400", "401", "403", "405"],
                ),
            },
            "/api/ota/status": {"get": op("Query Thingino firmware version, staged OTA image, and bootloader-safe flash progress")},
            "/api/ota/upload": {
                "post": op(
                    "Stream raw binary firmware image (<=16 MiB: full .bin, rootfs.squashfs, or uImage) to RAM and verify magic/bounds",
                    binary=True,
                    csrf=True,
                    errors=["400", "401", "403", "405", "409", "413", "507"],
                )
            },
            "/api/ota/flash": {
                "post": op(
                    "Flash staged kernel/rootfs update while keeping bootloader mtd0/mtd1 untouched (REQUIRES confirm=FLASH)",
                    params=["confirm", "wipe_data"],
                    csrf=True,
                    errors=["400", "401", "403", "405"],
                )
            },
            "/api/usb/storage": {
                "get": op("Read USB composite gadget, microSD/RAM-drive mount/export state, active mode, and staged images"),
                "post": op(
                    "Switch USB storage mode (off|manual|auto_rw|auto_ro), export SD (rw|ro), export/free 20 MiB USB RAM drive (no SD needed), disconnect USB & mount, or bootloader-safe flash (requires confirm=FLASH)",
                    params=["action", "mode", "access", "size_mb", "image", "wipe_data", "confirm"],
                    csrf=True,
                    errors=["400", "401", "403", "405"],
                ),
            },
            "/api/hwprobe": {"get": op("Read-only T41NQ GPIO/PWM/sensor/Wi-Fi hardware probe JSON")},
            "/api/debug": {"get": op("Read system diagnostics, Wi-Fi RSSI, memory, and uptime")},
            "/api/adopt/info": {"get": op("Read unauthenticated NVR managed-adoption identity, platform, RTSP paths, and lightbulb capabilities", public=True, errors=["405"])},
            "/api/adopt": {
                "post": op(
                    "Adopt camera into Fuss NVR managed mode: lock local Web UI splash, set NVR-managed admin/RTSP/ONVIF password, and sync name/NTP/TZ",
                    params=["nvr_host", "nvr_ip", "admin_user", "admin_pass", "name", "ntp", "tz"],
                    csrf=True,
                    errors=["400", "401", "403", "405", "409"],
                )
            },
            "/api/unadopt": {
                "post": op(
                    "Release camera from Fuss NVR managed mode and re-enable local Web UI (optionally clearing admin/RTSP/ONVIF auth)",
                    params=["clear_auth"],
                    csrf=True,
                    errors=["401", "403", "405", "409"],
                )
            },
            "/api/setup/info": {"get": op("Read first-boot setup info and cached 2.4 GHz Wi-Fi scan")},
            "/api/setup": {
                "post": op(
                    "Apply first-boot Wi-Fi, admin username/password, timezone, and optional relay URL",
                    params=["ssid", "pass", "name", "admin_user", "admin_pass", "tz_name", "tz_posix", "fc_server"],
                    csrf=True,
                    errors=["400", "401", "403", "405"],
                )
            },
            "/api/reboot": {"post": op("Schedule clean device reboot", csrf=True, errors=["401", "403", "405"])},
            "/api/factory_reset": {"post": op("Factory reset device (REQUIRES confirm=RESET)", params=["confirm"], csrf=True, errors=["400", "401", "403", "405"])},
            "/openapi.json": {"get": op("Download OpenAPI 3.0.3 schema JSON")},
        },
    }


def validate_js_in_html(html: str, name: str) -> None:
    scripts = re.findall(r"<script[^>]*>(.*?)</script>", html, re.S)
    assert scripts, f"{name}: no <script> block found"
    for idx, js in enumerate(scripts):
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as tf:
            tf.write(js)
            p = Path(tf.name)
        try:
            r = subprocess.run(["node", "--check", str(p)], capture_output=True, text=True)
            if r.returncode != 0:
                raise SystemExit(f"JS syntax error in {name} script #{idx}:\n{r.stderr}")
        finally:
            p.unlink(missing_ok=True)


def validate_no_cdn(html: str, name: str) -> None:
    for bad in ("cdn.jsdelivr.net", "unpkg.com", "cdnjs.cloudflare.com", "fonts.googleapis.com", "bootstrapcdn"):
        assert bad not in html.lower(), f"{name}: forbidden CDN reference '{bad}'"
    ext = re.findall(r'(?:src|href)\s*=\s*["\']https?://[^"\']+|url\(\s*["\']?https?://[^)]+', html, re.I)
    assert not ext, f"{name}: forbidden external resource URLs: {ext}"


def compact_html(html: str) -> str:
    """Trim leading/trailing line indentation and blank lines to keep SquashFS headroom comfortable."""
    out_lines = []
    for line in html.splitlines():
        s = line.strip()
        if not s:
            continue
        out_lines.append(s)
    return "\n".join(out_lines) + "\n"


def main() -> None:
    WEB_OUT.mkdir(parents=True, exist_ok=True)
    idx = compact_html(build_index_html())
    stp = compact_html(build_setup_html())
    doc = compact_html(build_docs_html())
    oa = build_openapi()

    for name, content in [("index.html", idx), ("setup.html", stp), ("docs.html", doc)]:
        validate_no_cdn(content, name)
        validate_js_in_html(content, name)
        (WEB_OUT / name).write_text(content, encoding="utf-8", newline="\n")

    (WEB_OUT / "openapi.json").write_text(json.dumps(oa, indent=2) + "\n", encoding="utf-8", newline="\n")

    pkg_www = WEB_OUT.parent / "packages" / "thingino-apple-webui" / "files" / "www"
    pkg_www.mkdir(parents=True, exist_ok=True)
    for fn in ("index.html", "setup.html", "docs.html"):
        (pkg_www / fn).write_text((WEB_OUT / fn).read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
    (pkg_www / "openapi.json").write_text(json.dumps(oa, separators=(",", ":")) + "\n", encoding="utf-8", newline="\n")

    print(f"[OK] Generated Apple HIG WebUI in {WEB_OUT} & synced to {pkg_www} (index={len(idx)}B, setup={len(stp)}B, docs={len(doc)}B, routes={len(oa['paths'])})")


if __name__ == "__main__":
    main()
