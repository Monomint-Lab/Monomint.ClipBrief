#!/usr/bin/env python3
"""MonoMint ClipBrief — one reusable verification run.

The site is a single page: "이 회의 얼마짜리?" (meeting-cost timer + real hourly
wage). This script is the QA gate the repo bot reads (`gate.py` G4·G5 /
`repo_agent.py`): it checks the layout every phone sees and then drives the
calculator itself — people/pay input, timer start, the money piling up, pause,
reset and the people presets — so a broken button fails here instead of on the
visitor's screen.

    python3 tools/qa.py           # local: serve this folder over http.server
    python3 tools/qa.py --live    # https://monomint-lab.github.io/Monomint.ClipBrief/
    python3 tools/qa.py --json    # machine-readable summary (result / fails)

Exit codes: 0 = pass, 1 = a P0 violation (blocking), 2 = the observation itself failed.
Needs only Python 3 and Playwright (sync API, Chromium); no other package.
"""

import argparse
import functools
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIVE_BASE = "https://monomint-lab.github.io/Monomint.ClipBrief/"

# This container's Chromium sometimes needs a local copy of libnspr4/libnss.
# Append whichever of these exist; on a normal machine nothing is added.
LIB_DIRS = (
    "/workspace/.libs/usr/lib/x86_64-linux-gnu",
    "/workspace/tmp/libfix/root/usr/lib/x86_64-linux-gnu",
)

# The version pill in <header>. A mismatch is a warning, not a blocker: the app
# bumps its own version and the QA line follows in the same commit.
PAGES = (
    {"path": "", "label": "/", "pill": "v2.1.1"},
    {"path": "privacy.html", "label": "/privacy.html", "pill": "v1.0"},
    {"path": "terms.html", "label": "/terms.html", "pill": "v1.0"},
)

# The two legal documents. A policy page is still a page Google reads, so each
# one has to keep the analytics/ad markers, the canonical URL and a link back
# into the app and to its sibling.
LEGAL_MARKERS = (
    ("googletagmanager.com/gtag/js?id=G-SLP33NQ8TS", "GA4 tag"),
    ('name="google-adsense-account" content="ca-pub-4329093663684341"', "AdSense meta"),
    ("pagead2.googlesyndication.com/pagead/js/adsbygoogle.js", "AdSense script"),
    ('rel="canonical" href="https://monomint-lab.github.io/Monomint.ClipBrief/', "canonical"),
    ("monomint.lab@gmail.com", "contact email"),
    ("by Carpe.diem", "by Carpe.diem credit"),
    ('href="./"', "link back to the app"),
)
SITEMAP_PAGES = ("https://monomint-lab.github.io/Monomint.ClipBrief/",
                 "https://monomint-lab.github.io/Monomint.ClipBrief/privacy.html",
                 "https://monomint-lab.github.io/Monomint.ClipBrief/terms.html")
VIEWPORTS = ((390, 844), (320, 640), (1280, 900))
MOBILE = (390, 320)  # where tap targets are measured (1280 is layout + console only)

# The site answers in the visitor's own language; pin Korean so the regression
# values below (대기 · 진행 중 · 초기화) mean the Korean page.
KO_LOCALE = "ko-KR"

# Analytics makes console noise when the network is closed (local runs in this
# container cannot reach googletagmanager). Counted as a warning, never a pass
# for a real page error.
NOISE = ("googletagmanager", "google-analytics", "gtag/js", "ERR_NAME_NOT_RESOLVED",
         "ERR_INTERNET_DISCONNECTED", "net::ERR_CONNECTION")

JS_TAPS = r"""
() => {
  const out = [];
  const sel = 'a, button, summary, [role=button], input[type=button]';
  for (const el of document.querySelectorAll(sel)) {
    if (el.checkVisibility && !el.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})) continue;
    const r = el.getBoundingClientRect();
    if (r.width === 0 && r.height === 0) continue;
    if (r.width >= 44 && r.height >= 44) continue;
    const tag = el.tagName.toLowerCase();
    const cs = getComputedStyle(el);
    const ptag = el.parentElement ? el.parentElement.tagName.toLowerCase() : '';
    // WCAG 2.5.8 exception: an inline text link inside a sentence.
    if (tag === 'a' && ['p', 'li', 'td'].indexOf(ptag) >= 0 && cs.display === 'inline') continue;
    // A text link/chip whose width is set by its text still has a 44px row.
    if (r.height >= 44) continue;
    // A pseudo-element that widens the hit area to 44x44 counts.
    let covered = false;
    for (const pe of ['::after', '::before']) {
      const p = getComputedStyle(el, pe);
      if (p.content === 'none' || p.display === 'none') continue;
      const w = parseFloat(p.width) || 0, h = parseFloat(p.height) || 0;
      if (w >= 44 && h >= 44) covered = true;
    }
    if (covered) continue;
    out.push({
      el: el.id ? '#' + el.id
        : tag + (typeof el.className === 'string' && el.className.trim()
            ? '.' + el.className.trim().split(/\s+/).join('.') : ''),
      w: Math.round(r.width * 10) / 10,
      h: Math.round(r.height * 10) / 10,
      text: ((el.innerText || el.getAttribute('aria-label') || '') + '').trim().replace(/\s+/g, ' ').slice(0, 24)
    });
  }
  return out;
}
"""

JS_PILL = r"""
() => { const e = document.querySelector('.pill, .mm-pill'); return e ? e.textContent.trim() : null; }
"""

JS_SCROLL = r"""
() => [document.documentElement.scrollWidth, window.innerWidth]
"""

JS_CONTRAST = r"""
() => {
  const parse = c => { const m = (c.match(/[\d.]+/g) || []).map(Number); return {r: m[0] || 0, g: m[1] || 0, b: m[2] || 0, a: m.length > 3 ? m[3] : 1}; };
  const over = (f, b) => ({r: f.r * f.a + b.r * (1 - f.a), g: f.g * f.a + b.g * (1 - f.a), b: f.b * f.a + b.b * (1 - f.a), a: 1});
  const lum = c => { const f = v => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); }; return 0.2126 * f(c.r) + 0.7152 * f(c.g) + 0.0722 * f(c.b); };
  const ratio = (a, b) => { const l1 = lum(a), l2 = lum(b); return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05); };
  const bgCandidates = el => {
    const layers = [];
    let n = el, base = null, gradFallback = null;
    while (n && n.nodeType === 1) {
      const cs = getComputedStyle(n);
      const bg = parse(cs.backgroundColor);
      if (bg.a >= 0.999) { base = [bg]; break; }
      if (bg.a > 0) layers.push(bg);
      const img = cs.backgroundImage || 'none';
      if (img.indexOf('gradient') >= 0) {
        const cols = (img.match(/(?:rgba?|color)\([^)]*\)/g) || []).map(parse);
        if (cols.length) gradFallback = cols[cols.length - 1];
      }
      n = n.parentElement;
    }
    if (!base) base = [gradFallback && gradFallback.a >= 0.999 ? gradFallback : {r: 255, g: 255, b: 255, a: 1}];
    return base.map(c => layers.slice().reverse().reduce((acc, l) => over(l, acc), c));
  };
  const opacityOf = el => { let o = 1, n = el; while (n && n.nodeType === 1) { o *= parseFloat(getComputedStyle(n).opacity); n = n.parentElement; } return o; };
  const hasOwnText = el => { for (const n of el.childNodes) if (n.nodeType === 3 && n.textContent.trim()) return true; return false; };
  const out = [];
  for (const el of document.querySelectorAll('p, .card-note, .field-hint')) {
    if (!el.innerText || !el.innerText.trim()) continue;
    if (!hasOwnText(el)) continue;
    if (el.checkVisibility && !el.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})) continue;
    const fg0 = parse(getComputedStyle(el).color);
    fg0.a = fg0.a * opacityOf(el);
    let worst = Infinity;
    for (const bg of bgCandidates(el)) {
      const r = ratio(over(fg0, bg), bg);
      if (r < worst) worst = r;
    }
    if (worst < 4.5) out.push({text: el.innerText.trim().replace(/\s+/g, ' ').slice(0, 34), ratio: Math.round(worst * 100) / 100});
  }
  return out;
}
"""

# Everything the smoke run reads in one go: the two inputs, the money, the
# clock, the state chip and the people chips.
JS_COST = r"""
() => {
  const g = id => document.getElementById(id);
  const txt = id => { const e = g(id); return e ? (e.textContent || '').trim() : null; };
  const digits = s => { const m = ((s || '') + '').replace(/[^0-9]/g, ''); return m ? parseInt(m, 10) : 0; };
  return {
    people: g('people') ? g('people').value : null,
    pay: g('pay') ? g('pay').value : null,
    hourly: g('hourly') ? g('hourly').value : null,
    cost: digits(txt('costValue')),
    costText: txt('costValue'),
    elapsed: txt('elapsed'),
    state: txt('stateChip'),
    timerLabel: txt('timerLabel'),
    rate: (txt('rateLine') || '').replace(/\s+/g, ' '),
    coffee: txt('coffeeN'),
    chicken: txt('chickenN'),
    costIdle: g('costLine') ? g('costLine').classList.contains('is-idle') : null,
    linkHint: g('linkHint') ? !g('linkHint').hidden : null,
    pressed: [...document.querySelectorAll('[data-people]')]
      .map(b => [b.getAttribute('data-people'), b.getAttribute('aria-pressed')])
  };
}
"""

JS_MODE = r"""
() => {
  const g = id => document.getElementById(id);
  const txt = id => { const e = g(id); return e ? (e.textContent || '').trim() : null; };
  return {
    costVisible: g('panelCost') ? !g('panelCost').hidden : null,
    wageVisible: g('panelWage') ? !g('panelWage').hidden : null,
    tabCost: g('tabCost') ? g('tabCost').getAttribute('aria-pressed') : null,
    tabWage: g('tabWage') ? g('tabWage').getAttribute('aria-pressed') : null,
    realHourly: txt('realHourly'),
    contractGross: txt('contractGross'),
    diffPct: txt('diffPct'),
    weeklyHours: txt('weeklyHours'),
    netHint: txt('netHint'),
    sal: g('sal') ? g('sal').value : null
  };
}
"""


class ObservationError(Exception):
    pass


def prepare_env():
    dirs = [d for d in LIB_DIRS if os.path.isdir(d)]
    extra = os.environ.get("QA_LD_LIBRARY_PATH", "")
    dirs += [d for d in extra.split(":") if d and os.path.isdir(d)]
    if not dirs:
        return
    parts = dirs + [p for p in os.environ.get("LD_LIBRARY_PATH", "").split(":") if p]
    seen, ordered = set(), []
    for p in parts:
        if p not in seen:
            seen.add(p)
            ordered.append(p)
    os.environ["LD_LIBRARY_PATH"] = ":".join(ordered)


def http_status(url, timeout=15):
    req = urllib.request.Request(url, headers={"User-Agent": "MonoMint-QA/1.0 (+tools/qa.py)"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, ""
    except urllib.error.HTTPError as e:
        return e.code, str(e)
    except Exception as e:  # network, TLS, timeout
        return None, str(e)


def sitemap_locs(base, timeout=15):
    req = urllib.request.Request(base + "sitemap.xml", headers={"User-Agent": "MonoMint-QA/1.0 (+tools/qa.py)"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        text = r.read().decode("utf-8", "replace")
    return re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", text)


class QuietHandler(SimpleHTTPRequestHandler):
    """Silent server: a browser that closes a request early is not a QA error."""

    def log_message(self, fmt, *args):
        pass

    def handle_error(self, request, client_address):
        pass

    def copyfile(self, source, outputfile):
        try:
            super().copyfile(source, outputfile)
        except (BrokenPipeError, ConnectionResetError):
            pass


def start_local_server():
    handler = functools.partial(QuietHandler, directory=ROOT)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, "http://127.0.0.1:%d/" % srv.server_address[1]


def short_err(msg):
    msg = (msg or "").strip().replace("\n", " ")
    return msg[:160]


def is_noise(msg):
    low = (msg or "").lower()
    return any(n.lower() in low for n in NOISE)


def clock_seconds(text):
    """'01:02' or '1:02:03' -> seconds; anything unreadable -> None."""
    if not text:
        return None
    parts = text.strip().split(":")
    try:
        nums = [int(p) for p in parts]
    except ValueError:
        return None
    if len(nums) == 2:
        return nums[0] * 60 + nums[1]
    if len(nums) == 3:
        return nums[0] * 3600 + nums[1] * 60 + nums[2]
    return None


def run(live=False):
    started = time.time()
    failures = []   # P0
    warnings = []   # P1 / advisory
    rows = []
    detail = {"pages": [], "http": {}, "smoke": {}}

    base = LIVE_BASE if live else None
    srv = None
    if not live:
        srv, base = start_local_server()

    try:
        # 0. Legal documents + sitemap, read from disk: the markers and links
        #    that must not disappear when the app page is edited around them.
        index_html = open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()
        for path in ("privacy.html", "terms.html"):
            doc = open(os.path.join(ROOT, path), encoding="utf-8").read()
            for needle, label in LEGAL_MARKERS:
                if needle not in doc:
                    failures.append("%s: missing marker %s" % (path, label))
            sibling = "terms.html" if path == "privacy.html" else "privacy.html"
            if 'href="%s"' % sibling not in doc:
                failures.append("%s does not link %s" % (path, sibling))
            if path not in index_html:
                failures.append("index.html footer does not link %s" % path)
        sitemap = open(os.path.join(ROOT, "sitemap.xml"), encoding="utf-8").read()
        for loc in SITEMAP_PAGES:
            if "<loc>%s</loc>" % loc not in sitemap:
                failures.append("sitemap.xml is missing %s" % loc)

        # 1. HTTP — the page everywhere, plus every sitemap URL in live mode.
        http = {"pages": [], "sitemap": [], "sitemap_ok": None}
        for p in PAGES:
            url = base + p["path"]
            code, err = http_status(url)
            http["pages"].append({"url": url, "status": code, "error": err})
            if code != 200:
                failures.append("HTTP %s -> %s %s" % (p["label"], code if code else "no response", short_err(err)))
        if live:
            try:
                locs = sitemap_locs(base)
            except Exception as e:
                http["sitemap_ok"] = False
                failures.append("sitemap.xml unreadable: %s" % short_err(str(e)))
                locs = []
            for loc in locs:
                code, _err = http_status(loc)
                http["sitemap"].append({"url": loc, "status": code})
                if code != 200:
                    failures.append("sitemap URL %s -> %s" % (loc, code if code else "no response"))
            if not locs:
                failures.append("sitemap.xml lists no URLs")
            http["sitemap_ok"] = bool(locs) and all(s["status"] == 200 for s in http["sitemap"])
        detail["http"] = http

        # 2. Browser observation.
        try:
            from playwright.sync_api import sync_playwright
        except Exception as e:
            raise ObservationError("playwright not importable: %s" % short_err(str(e)))

        try:
            pw = sync_playwright().start()
        except Exception as e:
            raise ObservationError("playwright start failed: %s" % short_err(str(e)))
        try:
            browser = pw.chromium.launch()
        except Exception as e:
            pw.stop()
            raise ObservationError("chromium launch failed: %s" % short_err(str(e)))

        try:
            errors_by_page = {}
            for width, height in VIEWPORTS:
                ctx = browser.new_context(viewport={"width": width, "height": height}, locale=KO_LOCALE)
                for p in PAGES:
                    page = ctx.new_page()
                    seen = []
                    page.on("console", lambda m: seen.append(m.text) if m.type == "error" else None)
                    page.on("pageerror", lambda e: seen.append(str(e)))
                    url = base + p["path"]
                    status = None
                    try:
                        resp = page.goto(url, wait_until="load", timeout=30000)
                        status = resp.status if resp else None
                        page.wait_for_timeout(500)
                        scroll = page.evaluate(JS_SCROLL)
                        pill = page.evaluate(JS_PILL) if width == 390 else None
                        taps = page.evaluate(JS_TAPS) if width in MOBILE else []
                        contrast = page.evaluate(JS_CONTRAST) if width == 390 else []
                    except Exception as e:
                        failures.append("%s %dpx: could not observe (%s)" % (p["label"], width, short_err(str(e))))
                        page.close()
                        ctx.close()
                        continue

                    rec = errors_by_page.setdefault(p["label"], {"errors": [], "noise": [], "scroll": 0,
                                                                "views": {}, "taps": {}, "pill": None, "contrast": []})
                    if status is None or status >= 400:
                        failures.append("%s %dpx: HTTP %s" % (p["label"], width, status))
                    real_errs = [short_err(x) for x in seen if not is_noise(x)]
                    noise = [short_err(x) for x in seen if is_noise(x)]
                    if real_errs:
                        rec["errors"].extend(real_errs)
                        failures.append("%s %dpx: %d console/page error(s): %s"
                                        % (p["label"], width, len(real_errs), real_errs[0]))
                    if noise:
                        rec["noise"].extend(noise)
                        warnings.append("%s %dpx: %d analytics/network console line(s) ignored (offline run)"
                                        % (p["label"], width, len(noise)))
                    ok_scroll = scroll[0] <= scroll[1] + 1
                    if not ok_scroll:
                        rec["scroll"] += 1
                        failures.append("%s %dpx: horizontal scroll %dpx wide in %dpx viewport"
                                        % (p["label"], width, scroll[0], scroll[1]))
                    if width in MOBILE:
                        rec["taps"][width] = taps
                    if width == 390:
                        rec["pill"] = pill
                        rec["contrast"] = contrast
                    rec["views"][width] = "ok" if (not real_errs and ok_scroll and status and status < 400) else "FAIL"
                    page.close()
                ctx.close()

            # 3. Rows + pill / tap / contrast judgement.
            for p in PAGES:
                rec = errors_by_page.get(p["label"])
                if rec is None:
                    rows.append({"page": p["label"], "views": {}, "errors": "?", "scroll": "?", "taps": "?", "pill": p["pill"]})
                    continue
                tap_max, tap_where, samples = 0, None, []
                for w in MOBILE:
                    t = rec["taps"].get(w, [])
                    if len(t) > tap_max:
                        tap_max, tap_where, samples = len(t), w, t
                if tap_max:
                    desc = ", ".join("%s %sx%s%s" % (s["el"], s["w"], s["h"], (' "%s"' % s["text"]) if s["text"] else "")
                                     for s in samples[:4])
                    warnings.append("tap<44 %s %dpx: %d element(s) - %s" % (p["label"], tap_where, tap_max, desc))
                pill = rec["pill"]
                if pill != p["pill"]:
                    warnings.append("pill %s: expected %s, found %s" % (p["label"], p["pill"], pill))
                for c in rec["contrast"][:5]:
                    warnings.append("contrast %s: %.2f:1 \"%s\"" % (p["label"], c["ratio"], c["text"]))
                view_cells = {}
                for w, _h in VIEWPORTS:
                    v = rec["views"].get(w)
                    view_cells[str(w)] = v if v else "skip"
                rows.append({
                    "page": p["label"],
                    "views": view_cells,
                    "errors": len(rec["errors"]),
                    "scroll": rec["scroll"],
                    "taps": tap_max,
                    "pill": pill or "-",
                })
                detail["pages"].append({
                    "path": p["path"],
                    "views": view_cells,
                    "errors": rec["errors"],
                    "scroll_failures": rec["scroll"],
                    "tap_violations": {str(w): rec["taps"].get(w, []) for w in MOBILE},
                    "pill": pill,
                    "pill_expected": p["pill"],
                    "contrast_warnings": rec["contrast"],
                })

            # 4. Core-feature smoke — the calculator has to actually compute.
            #    A fresh context starts with empty localStorage, so the page
            #    opens on its own defaults (5명 · 연봉 5,000만원 · 0원).
            smoke = {"ok": True, "steps": [], "samples": {}}
            ctx = browser.new_context(viewport={"width": 390, "height": 844}, locale=KO_LOCALE)
            page = ctx.new_page()
            smoke_errs = []
            page.on("console", lambda m: smoke_errs.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: smoke_errs.append(str(e)))

            def step(name, ok, info=""):
                smoke["steps"].append({"step": name, "ok": bool(ok), "info": info})
                if not ok:
                    smoke["ok"] = False

            def sample():
                return page.evaluate(JS_COST)

            try:
                page.goto(base, wait_until="load", timeout=30000)
                page.wait_for_timeout(400)

                s0 = sample()
                smoke["samples"]["default"] = s0
                step("기본값(5명·연봉 5,000만원·0원)", s0["people"] == "5" and s0["cost"] == 0 and s0["state"] == "대기",
                     "people=%s cost=%s state=%s rate=%s" % (s0["people"], s0["cost"], s0["state"], s0["rate"]))

                # 인원 7명 · 연봉 6,000만원
                page.fill("#people", "7")
                page.fill("#pay", "6000")
                page.wait_for_timeout(250)
                s1 = sample()
                smoke["samples"]["input"] = s1
                step("인원·연봉 입력 반영(7명)", s1["people"] == "7" and "7명" in s1["rate"] and s1["cost"] == 0,
                     "people=%s rate=%s cost=%s" % (s1["people"], s1["rate"], s1["cost"]))

                # 시작 → 누적 비용이 0보다 크고 계속 커지는가
                page.click("#timerBtn")
                page.wait_for_timeout(1500)
                t1 = sample()
                page.wait_for_timeout(1400)
                t2 = sample()
                smoke["samples"]["running1"] = t1
                smoke["samples"]["running2"] = t2
                step("타이머 시작 상태", t1["state"] == "진행 중" and t1["timerLabel"] == "일시정지",
                     "state=%s label=%s" % (t1["state"], t1["timerLabel"]))
                step("누적 비용 0원 초과", t1["cost"] > 0, "cost=%s elapsed=%s" % (t1["cost"], t1["elapsed"]))
                step("누적 비용 증가", t2["cost"] > t1["cost"], "%s -> %s" % (t1["cost"], t2["cost"]))
                sec1, sec2 = clock_seconds(t1["elapsed"]), clock_seconds(t2["elapsed"])
                step("경과 시간 증가", sec1 is not None and sec2 is not None and sec2 > sec1,
                     "%s -> %s" % (t1["elapsed"], t2["elapsed"]))
                # 단가가 화면의 '인원·1인 시급'과 맞는가 (경고만: 화면 표기 반올림 여지)
                m = re.search(r"(\d+)명\s*·\s*1인 시급\s*([\d,]+)원", t2["rate"] or "")
                if m and sec2:
                    per_sec = int(m.group(2).replace(",", "")) * int(m.group(1)) / 3600.0
                    if not (per_sec * sec2 - 3 <= t2["cost"] <= per_sec * (sec2 + 1) + 3):
                        warnings.append("SMOKE 단가 불일치: %s명·시급 %s원 → %.0f원/s, %s초에 %s원"
                                        % (m.group(1), m.group(2), per_sec, sec2, t2["cost"]))

                # 일시정지 → 값이 더 늘지 않는가
                page.click("#timerBtn")
                page.wait_for_timeout(300)
                p1 = sample()
                page.wait_for_timeout(700)
                p2 = sample()
                smoke["samples"]["paused"] = p1
                step("일시정지", p1["state"] == "일시정지" and p1["timerLabel"] == "계속",
                     "state=%s label=%s" % (p1["state"], p1["timerLabel"]))
                step("일시정지 중 누적 비용 고정", p2["cost"] == p1["cost"], "%s -> %s" % (p1["cost"], p2["cost"]))

                # 초기화 → 0원 · 00:00 · 대기
                page.click("#resetCostBtn")
                page.wait_for_timeout(300)
                r = sample()
                smoke["samples"]["reset"] = r
                step("초기화(0원·00:00·대기)", r["cost"] == 0 and r["elapsed"] == "00:00" and r["state"] == "대기",
                     "cost=%s elapsed=%s state=%s" % (r["cost"], r["elapsed"], r["state"]))
                step("초기화 후 버튼 복귀", r["timerLabel"] == "시작", "label=%s" % r["timerLabel"])

                # 프리셋 12명
                page.click('[data-people="12"]')
                page.wait_for_timeout(250)
                c = sample()
                smoke["samples"]["preset"] = c
                on = [k for k, v in c["pressed"] if v == "true"]
                step("프리셋 12명 반영", c["people"] == "12" and "12명" in c["rate"],
                     "people=%s rate=%s" % (c["people"], c["rate"]))
                step("프리셋 선택 표시(aria-pressed)", on == ["12"], "pressed=%s" % on)
                step("프리셋 후에도 0원", c["cost"] == 0, "cost=%s" % c["cost"])

                # 모드 B(내 진짜 시급) 전환 — 두 번째 핵심 화면
                page.click("#tabWage")
                page.wait_for_timeout(350)
                w = page.evaluate(JS_MODE)
                smoke["samples"]["wage"] = w
                step("시급 탭 전환", w["wageVisible"] is True and w["costVisible"] is False and w["tabWage"] == "true",
                     "wage=%s cost=%s" % (w["wageVisible"], w["costVisible"]))
                real = int(re.sub(r"[^0-9]", "", w["realHourly"] or "") or 0)
                step("진짜 시급 계산(0원 초과)", real > 0,
                     "realHourly=%s contractGross=%s diff=%s" % (w["realHourly"], w["contractGross"], w["diffPct"]))
                step("계약서 대비 차이 표시", (w["diffPct"] or "").endswith("%"), "diff=%s" % w["diffPct"])

                page.click("#tabCost")
                page.wait_for_timeout(300)
                back = page.evaluate(JS_MODE)
                step("비용 탭 복귀", back["costVisible"] is True and back["tabCost"] == "true",
                     "cost=%s tab=%s" % (back["costVisible"], back["tabCost"]))

                # 공유 링크(#mode=cost&n=…&pay=…&s=1)로 같은 조건 열기 — 이 페이지의
                # 대표 기능이고, 예전에 부트가 멈추면 조용히 깨지던 자리다.
                page.goto(base + "#mode=cost&n=9&pay=7000&s=1", wait_until="load", timeout=30000)
                page.wait_for_timeout(500)
                d = sample()
                smoke["samples"]["deeplink"] = d
                step("공유 링크 값 적용(9명·7,000만원)",
                     d["people"] == "9" and d["pay"] == "7000" and "9명" in (d["rate"] or ""),
                     "people=%s pay=%s rate=%s" % (d["people"], d["pay"], d["rate"]))
                step("공유 링크 안내 배너", d["linkHint"] is True, "linkHint=%s" % d["linkHint"])

                # 다시 열어도 마지막 설정이 남는가(localStorage)
                page.click('[data-people="12"]')
                page.wait_for_timeout(250)
                page.goto(base, wait_until="load", timeout=30000)
                page.wait_for_timeout(500)
                keep = sample()
                smoke["samples"]["restored"] = keep
                step("다시 열어도 설정 유지(12명)",
                     keep["people"] == "12" and "12명" in (keep["rate"] or ""),
                     "people=%s rate=%s" % (keep["people"], keep["rate"]))

                # 시급 화면 입력 초기화(#resetWageBtn)
                page.click("#tabWage")
                page.wait_for_timeout(250)
                page.fill("#sal", "6000")
                page.wait_for_timeout(250)
                page.click("#resetWageBtn")
                page.wait_for_timeout(300)
                rw = page.evaluate(JS_MODE)
                smoke["samples"]["wage_reset"] = rw
                step("시급 입력 초기화(연봉 4,000만원)", rw["sal"] == "4000",
                     "sal=%s netHint=%s" % (rw["sal"], rw["netHint"]))
            except Exception as e:
                smoke["ok"] = False
                failures.append("SMOKE could not finish (%s)" % short_err(str(e)))

            for st in smoke["steps"]:
                if not st["ok"]:
                    failures.append("SMOKE %s — %s" % (st["step"], st["info"]))
            real_smoke_errs = [short_err(x) for x in smoke_errs if not is_noise(x)]
            if real_smoke_errs:
                failures.append("SMOKE %d console/page error(s): %s" % (len(real_smoke_errs), real_smoke_errs[0]))
            smoke["errors"] = real_smoke_errs
            detail["smoke"] = smoke
            page.close()
            ctx.close()
        finally:
            browser.close()
            pw.stop()
    finally:
        if srv is not None:
            srv.shutdown()

    result = "PASS" if not failures else "FAIL"
    return {
        "repo": "Monomint.ClipBrief",
        "base": base,
        "mode": "live" if live else "local",
        "duration_s": round(time.time() - started, 1),
        "rows": rows,
        "http": detail["http"],
        "pages": detail["pages"],
        "smoke": detail["smoke"],
        "result": result,
        "fails": failures,
        "warnings": list(dict.fromkeys(warnings)),
    }


def print_table(rep):
    lines = []
    header = "%-10s %-6s %-6s %-6s %-7s %-7s %-8s %s" % ("PAGE", "390", "320", "1280", "errors", "scroll", "taps<44", "pill")
    lines.append(header)
    for r in rep["rows"]:
        lines.append("%-10s %-6s %-6s %-6s %-7s %-7s %-8s %s" % (
            r["page"], r["views"].get("390", "-"), r["views"].get("320", "-"), r["views"].get("1280", "-"),
            r["errors"], r["scroll"], r["taps"], r["pill"]))
    sm = rep.get("smoke") or {}
    lines.append("SMOKE calculator     %s (%d/%d steps)" % (
        "ok" if sm.get("ok") else "FAIL",
        sum(1 for s in sm.get("steps") or [] if s["ok"]), len(sm.get("steps") or [])))
    for st in sm.get("steps") or []:
        lines.append("  %s %s%s" % ("✓" if st["ok"] else "✗", st["step"],
                                    ("  [%s]" % st["info"]) if st.get("info") else ""))
    lines.append("RESULT               %s" % rep["result"])
    if rep["fails"]:
        lines.append("")
        for f in rep["fails"]:
            lines.append("FAIL  " + f)
    if rep["warnings"]:
        lines.append("")
        for w in rep["warnings"]:
            lines.append("WARN  " + w)
    lines.append("(%s, %.1fs)" % (rep["base"], rep["duration_s"]))
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="One reusable verification run for MonoMint ClipBrief.")
    ap.add_argument("--live", action="store_true", help="check the published GitHub Pages site instead of a local server")
    ap.add_argument("--json", action="store_true", help="print a machine-readable summary instead of the table")
    args = ap.parse_args(argv)

    prepare_env()
    try:
        rep = run(live=args.live)
    except ObservationError as e:
        print("QA could not observe: %s" % e, file=sys.stderr)
        return 2
    except Exception as e:  # noqa: BLE001 - any hard failure is an observation failure
        print("QA could not observe: %s" % short_err(str(e)), file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        print(print_table(rep))
    return 0 if rep["result"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
