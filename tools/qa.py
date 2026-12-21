#!/usr/bin/env python3
"""MonoMint ClipBrief — one reusable verification run.

"이 회의 얼마짜리?" moved to Monomint.Services (apps/meeting-cost/, 2026-12-20).
The root index.html here is now only a redirect stub that keeps the old address
(search index, shared links, bookmarks) alive. This script is the QA gate the
repo bot reads (`gate.py` G4·G5 / `repo_agent.py`): it checks the stub's
redirect markers, that a share link (#mode=cost&n=9…) still lands on the new
tool with the same values, and the two legal documents that stay here.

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
# The root address is a noindex redirect stub, so it is no longer in the sitemap.
SITEMAP_PAGES = ("https://monomint-lab.github.io/Monomint.ClipBrief/privacy.html",
                 "https://monomint-lab.github.io/Monomint.ClipBrief/terms.html")
# Where the old root address must send people. Every marker must stay in index.html.
REDIRECT_TARGET = "https://monomint-lab.github.io/Monomint.Services/apps/meeting-cost/"
STUB_MARKERS = (
    ('<meta name="robots" content="noindex,follow">', "noindex"),
    ('<link rel="canonical" href="%s">' % REDIRECT_TARGET, "canonical -> new tool"),
    ('location.replace("%s" + location.search + location.hash)' % REDIRECT_TARGET, "JS redirect keeps ?query and #hash"),
    ('<meta http-equiv="refresh" content="0; url=%s">' % REDIRECT_TARGET, "meta refresh fallback"),
    ('class="go" id="go" href="%s"' % REDIRECT_TARGET, "visible link to the new address"),
)
SHARE_HASH = "#mode=cost&n=9&pay=7000&s=1"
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
  for (const el of document.querySelectorAll('body *')) {
    if (['SCRIPT', 'STYLE', 'NOSCRIPT', 'SVG', 'PATH', 'RECT', 'CIRCLE'].indexOf(el.tagName) >= 0) continue;
    if (!hasOwnText(el)) continue;
    if (el.checkVisibility && !el.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})) continue;
    const cs = getComputedStyle(el);
    if (parseFloat(cs.fontSize) === 0) continue;
    const fg0 = parse(cs.color);
    fg0.a = fg0.a * opacityOf(el);
    let worst = Infinity;
    for (const bg of bgCandidates(el)) {
      const r = ratio(over(fg0, bg), bg);
      if (r < worst) worst = r;
    }
    const size = parseFloat(cs.fontSize), weight = parseInt(cs.fontWeight) || 400;
    const large = size >= 24 || (size >= 18.66 && weight >= 700);
    const need = large ? 3 : 4.5;
    if (worst < need) out.push({text: el.innerText.trim().replace(/\s+/g, ' ').slice(0, 34), ratio: Math.round(worst * 100) / 100, need: need});
  }
  return out;
}
"""

# One-page audit: metadata, headings, ids/anchors, local links, JSON-LD.
JS_AUDIT = r"""
() => {
  const m = s => { const e = document.querySelector(s); return e ? (e.getAttribute('content') || e.getAttribute('href')) : null; };
  const lds = [...document.querySelectorAll('script[type="application/ld+json"]')];
  let ld = null, ldOk = true, ldErr = null;
  if (lds.length) {
    try { ld = JSON.parse(lds[0].textContent); } catch (e) { ldOk = false; ldErr = String(e); }
  }
  const ids = {}, dup = [];
  for (const e of document.querySelectorAll('[id]')) { if (ids[e.id]) dup.push(e.id); ids[e.id] = 1; }
  const missingAnchors = [...new Set([...document.querySelectorAll('a[href^="#"]')]
    .map(a => a.getAttribute('href'))
    .filter(h => h.length > 1 && !document.getElementById(h.slice(1))))];
  const localLinks = [...new Set([...document.querySelectorAll('a[href]')]
    .map(a => a.getAttribute('href'))
    .filter(h => h && !/^(#|https?:|mailto:|tel:)/i.test(h)))];
  return {
    lang: document.documentElement.lang || '',
    title: document.title,
    desc: m('meta[name="description"]'),
    robots: m('meta[name="robots"]'),
    canonical: m('link[rel="canonical"]'),
    theme: m('meta[name="theme-color"]'),
    og: Object.fromEntries([...document.querySelectorAll('meta[property^="og:"]')].map(e => [e.getAttribute('property'), e.getAttribute('content')])),
    tw: Object.fromEntries([...document.querySelectorAll('meta[name^="twitter:"]')].map(e => [e.getAttribute('name'), e.getAttribute('content')])),
    icons: document.querySelectorAll('link[rel~="icon"], link[rel="apple-touch-icon"]').length,
    h1: document.querySelectorAll('h1').length,
    dup: dup, missingAnchors: missingAnchors, localLinks: localLinks,
    ldCount: lds.length, ldOk: ldOk, ldErr: ldErr, ld: ld
  };
}
"""

# After a Tab press: what is focused and is its outline visible and >= 2px?
JS_FOCUS = r"""
() => {
  const e = document.activeElement;
  if (!e || e === document.body) return null;
  const cs = getComputedStyle(e);
  const r = e.getBoundingClientRect();
  // is the focused control actually on top at its own centre (not covered)?
  const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
  const hit = document.elementFromPoint(Math.min(Math.max(cx, 0), window.innerWidth - 1), Math.min(Math.max(cy, 0), window.innerHeight - 1));
  const covered = !(hit && (hit === e || e.contains(hit) || hit.contains(e)));
  return {tag: e.tagName.toLowerCase(), cls: typeof e.className === 'string' ? e.className : '',
          outlineStyle: cs.outlineStyle, outlineWidth: parseFloat(cs.outlineWidth) || 0,
          covered: covered, hit: hit ? hit.tagName.toLowerCase() + '.' + hit.className : null};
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
    detail = {"pages": [], "http": {}, "smoke": {}, "stub": {}, "meta": {}}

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
        for needle, label in STUB_MARKERS:
            if needle not in index_html:
                failures.append("index.html stub: missing %s" % label)
        sitemap = open(os.path.join(ROOT, "sitemap.xml"), encoding="utf-8").read()
        for loc in SITEMAP_PAGES:
            if "<loc>%s</loc>" % loc not in sitemap:
                failures.append("sitemap.xml is missing %s" % loc)

        # 1. HTTP — the page everywhere, plus every sitemap URL in live mode.
        http = {"pages": [], "sitemap": [], "sitemap_ok": None}
        code, err = http_status(base)
        http["pages"].append({"url": base, "status": code, "error": err})
        if code != 200:
            failures.append("HTTP / (stub) -> %s %s" % (code if code else "no response", short_err(err)))
        code, err = http_status(REDIRECT_TARGET)
        http["target"] = {"url": REDIRECT_TARGET, "status": code, "error": err}
        if code is None:
            raise ObservationError("redirect target unreachable (%s)" % short_err(err))
        if code != 200:
            failures.append("redirect target %s -> %s" % (REDIRECT_TARGET, code))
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
                        audit = page.evaluate(JS_AUDIT) if width == 390 else None
                        focus = None
                        motion = None
                        if width == 390:
                            page.keyboard.press("Tab")
                            focus = page.evaluate(JS_FOCUS)
                            page.emulate_media(reduced_motion="reduce")
                            motion = page.evaluate("getComputedStyle(document.documentElement).scrollBehavior")
                            page.emulate_media(reduced_motion="no-preference")
                    except Exception as e:
                        failures.append("%s %dpx: could not observe (%s)" % (p["label"], width, short_err(str(e))))
                        page.close()
                        ctx.close()
                        continue

                    rec = errors_by_page.setdefault(p["label"], {"errors": [], "noise": [], "scroll": 0,
                                                                "views": {}, "taps": {}, "pill": None, "contrast": [],
                                                                "audit": None, "focus": None, "motion": None})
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
                        rec["audit"] = audit
                        rec["focus"] = focus
                        rec["motion"] = motion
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

                # Legal-document metadata, structure, links, focus and motion.
                audit = rec.get("audit") or {}
                canonical = LIVE_BASE + p["path"]
                if audit:
                    og = audit.get("og") or {}
                    tw = audit.get("tw") or {}
                    if audit.get("canonical") != canonical:
                        failures.append("%s: canonical %s != %s" % (p["label"], audit.get("canonical"), canonical))
                    if og.get("og:url") != canonical:
                        failures.append("%s: og:url %s != canonical" % (p["label"], og.get("og:url")))
                    if not (audit.get("desc") or "").strip():
                        failures.append("%s: missing meta description" % p["label"])
                    if not (audit.get("title") or "").strip():
                        failures.append("%s: empty <title>" % p["label"])
                    if not (og.get("og:title") and og.get("og:description")):
                        failures.append("%s: missing og:title/og:description" % p["label"])
                    if not (tw.get("twitter:card") and tw.get("twitter:title") and tw.get("twitter:description")):
                        failures.append("%s: missing twitter:card/title/description" % p["label"])
                    if not (og.get("og:image") and tw.get("twitter:image")):
                        failures.append("%s: missing og:image / twitter:image" % p["label"])
                    if audit.get("ldCount") != 1 or not audit.get("ldOk"):
                        failures.append("%s: JSON-LD invalid (%s)" % (p["label"], audit.get("ldErr") or ("count=%s" % audit.get("ldCount"))))
                    else:
                        ld = audit.get("ld") or {}
                        if ld.get("@id") != canonical or ld.get("url") != canonical:
                            failures.append("%s: JSON-LD @id/url do not match canonical" % p["label"])
                    if audit.get("h1") != 1:
                        failures.append("%s: expected one <h1>, found %s" % (p["label"], audit.get("h1")))
                    if audit.get("dup"):
                        failures.append("%s: duplicate id(s): %s" % (p["label"], ", ".join(audit["dup"][:4])))
                    if audit.get("missingAnchors"):
                        failures.append("%s: dead #anchor(s): %s" % (p["label"], ", ".join(audit["missingAnchors"][:4])))
                    for href in audit.get("localLinks") or []:
                        rel = "index.html" if href in ("./", ".", "/", "./index.html") else href.split("#")[0].split("?")[0]
                        if rel and not os.path.exists(os.path.join(ROOT, rel)):
                            failures.append("%s: local link target missing: %s" % (p["label"], href))
                    focus = rec.get("focus") or {}
                    if focus.get("outlineStyle") in (None, "none") or (focus.get("outlineWidth") or 0) < 2:
                        failures.append("%s: no focus-visible outline >= 2px on first Tab stop" % p["label"])
                    if focus.get("covered"):
                        failures.append("%s: focused %s is covered by %s" % (p["label"], focus.get("cls") or focus.get("tag"), focus.get("hit")))
                    if rec.get("motion") != "auto":
                        failures.append("%s: prefers-reduced-motion scroll-behavior is %r (expected auto)" % (p["label"], rec.get("motion")))
                    detail["meta"][p["path"]] = {
                        "title": audit.get("title"), "canonical": audit.get("canonical"), "robots": audit.get("robots"),
                        "h1": audit.get("h1"), "ldCount": audit.get("ldCount"), "ldOk": audit.get("ldOk"),
                        "dup": audit.get("dup"), "missingAnchors": audit.get("missingAnchors"),
                        "localLinks": audit.get("localLinks"), "focus": rec.get("focus"), "motion": rec.get("motion"),
                    }

            # 3.5 Redirect stub: the page a visitor sees before (or without) the jump.
            #     Scripts and the meta refresh are stripped in memory only, so the
            #     same HTML/CSS is measured at all three widths; metadata and the
            #     first Tab stop are read from the rendered stub too.
            stub_html = re.sub(r"<script>.*?</script>", "", index_html, flags=re.S)
            stub_html = re.sub(r'<meta http-equiv="refresh"[^>]*>', "", stub_html)
            stub = {"views": {}, "errors": 0, "scroll_failures": 0, "taps": 0,
                    "meta": {}, "focus": None, "contrast": []}
            stub_audit = None
            for width, height in VIEWPORTS:
                sctx = browser.new_context(viewport={"width": width, "height": height}, locale=KO_LOCALE)
                spage = sctx.new_page()
                sseen = []
                spage.on("console", lambda m: sseen.append(m.text) if m.type == "error" else None)
                spage.on("pageerror", lambda e: sseen.append(str(e)))

                def _stub_route(route, _request=None, _base=base, _html=stub_html):
                    u = route.request.url
                    if u == _base or u == _base + "index.html":
                        route.fulfill(body=_html, content_type="text/html; charset=utf-8")
                    else:
                        route.abort()

                spage.route("**/*", _stub_route)
                try:
                    spage.goto(base, wait_until="load", timeout=30000)
                    spage.wait_for_timeout(200)
                    s_scroll = spage.evaluate(JS_SCROLL)
                    s_taps = spage.evaluate(JS_TAPS) if width in MOBILE else []
                    s_contrast = spage.evaluate(JS_CONTRAST) if width == 390 else []
                    s_audit = spage.evaluate(JS_AUDIT) if width == 390 else None
                    s_focus = None
                    if width == 390:
                        spage.keyboard.press("Tab")
                        s_focus = spage.evaluate(JS_FOCUS)
                except Exception as e:
                    failures.append("/ (stub) %dpx: could not observe (%s)" % (width, short_err(str(e))))
                    stub["scroll_failures"] += 1
                    spage.close()
                    sctx.close()
                    continue

                real = [short_err(x) for x in sseen if not is_noise(x)]
                if real:
                    stub["errors"] += len(real)
                    failures.append("/ (stub) %dpx: %d console/page error(s): %s" % (width, len(real), real[0]))
                ok_scroll = s_scroll[0] <= s_scroll[1] + 1
                if not ok_scroll:
                    stub["scroll_failures"] += 1
                    failures.append("/ (stub) %dpx: horizontal scroll %dpx wide in %dpx viewport" % (width, s_scroll[0], width))
                if width in MOBILE:
                    stub["taps"] = max(stub["taps"], len(s_taps))
                    if s_taps:
                        desc = ", ".join("%s %sx%s%s" % (s["el"], s["w"], s["h"], (' "%s"' % s["text"]) if s["text"] else "")
                                         for s in s_taps[:4])
                        warnings.append("tap<44 / (stub) %dpx: %d element(s) - %s" % (width, len(s_taps), desc))
                if width == 390:
                    stub_audit = s_audit
                    stub["focus"] = s_focus
                    stub["contrast"] = s_contrast
                    for c in s_contrast[:5]:
                        warnings.append("contrast / (stub): %.2f:1 \"%s\"" % (c["ratio"], c["text"]))
                stub["views"][str(width)] = "ok" if (not real and ok_scroll) else "FAIL"
                spage.close()
                sctx.close()

            if stub_audit:
                og = stub_audit.get("og") or {}
                tw = stub_audit.get("tw") or {}
                stub["meta"] = {
                    "title": stub_audit.get("title"), "desc": stub_audit.get("desc"),
                    "robots": stub_audit.get("robots"), "canonical": stub_audit.get("canonical"),
                    "theme": stub_audit.get("theme"), "icons": stub_audit.get("icons"),
                    "h1": stub_audit.get("h1"), "lang": stub_audit.get("lang"), "og": og, "tw": tw,
                }
                fmsg = []
                if stub_audit.get("lang") != "ko": fmsg.append("html lang is not ko")
                if not (stub_audit.get("title") or "").strip(): fmsg.append("empty <title>")
                if not (stub_audit.get("desc") or "").strip(): fmsg.append("missing meta description")
                if stub_audit.get("robots") != "noindex,follow": fmsg.append("robots is not noindex,follow")
                if stub_audit.get("canonical") != REDIRECT_TARGET: fmsg.append("canonical is not the new tool")
                if not stub_audit.get("theme"): fmsg.append("missing theme-color")
                if (stub_audit.get("icons") or 0) < 1: fmsg.append("missing favicon link")
                if stub_audit.get("h1") != 1: fmsg.append("expected one <h1>, found %s" % stub_audit.get("h1"))
                if not (og.get("og:title") and og.get("og:description") and og.get("og:url") and og.get("og:type")):
                    fmsg.append("missing og:title/description/url/type")
                if og.get("og:url") != LIVE_BASE: fmsg.append("og:url is not the old address")
                if not (tw.get("twitter:card") and tw.get("twitter:title") and tw.get("twitter:description")):
                    fmsg.append("missing twitter:card/title/description")
                if stub_audit.get("dup"): fmsg.append("duplicate id(s): %s" % ", ".join(stub_audit["dup"][:4]))
                if stub_audit.get("missingAnchors"): fmsg.append("dead #anchor(s): %s" % ", ".join(stub_audit["missingAnchors"][:4]))
                for href in stub_audit.get("localLinks") or []:
                    rel = "index.html" if href in ("./", ".", "/", "./index.html") else href.split("#")[0].split("?")[0]
                    if rel and not os.path.exists(os.path.join(ROOT, rel)):
                        fmsg.append("local link target missing: %s" % href)
                s_focus = stub["focus"] or {}
                if s_focus.get("outlineStyle") in (None, "none") or (s_focus.get("outlineWidth") or 0) < 2:
                    fmsg.append("no focus-visible outline >= 2px on first Tab stop")
                if s_focus.get("covered"):
                    fmsg.append("focused %s is covered by %s" % (s_focus.get("cls") or s_focus.get("tag"), s_focus.get("hit")))
                for msg in fmsg:
                    failures.append("/ (stub): %s" % msg)
            detail["stub"] = stub

            # 4. Redirect smoke — the old address (plain, and with a share link)
            #    must land on the new tool, keep the #hash, and the tool must
            #    apply it. The tool's own QA lives in Monomint.Services; only
            #    uncaught page errors on landing count here.
            smoke = {"ok": True, "steps": [], "samples": {}}
            ctx = browser.new_context(viewport={"width": 390, "height": 844}, locale=KO_LOCALE)
            page = ctx.new_page()
            smoke_errs = []
            page.on("pageerror", lambda e: smoke_errs.append(str(e)))

            def step(name, ok, info=""):
                smoke["steps"].append({"step": name, "ok": bool(ok), "info": info})
                if not ok:
                    smoke["ok"] = False

            def sample():
                return page.evaluate(JS_COST)

            try:
                # 옛 주소 그대로 → 새 도구 주소로 넘어가는가
                page.goto(base, wait_until="commit", timeout=30000)
                page.wait_for_url(REDIRECT_TARGET + "*", timeout=30000)
                step("옛 주소 → 새 주소 이동", page.url.startswith(REDIRECT_TARGET), page.url)

                # 옛 공유 링크(#mode=cost&n=…&pay=…&s=1)가 해시째 넘어가고 값이 적용되는가
                page.goto(base + SHARE_HASH, wait_until="commit", timeout=30000)
                page.wait_for_url(REDIRECT_TARGET + "*", timeout=30000)
                page.wait_for_load_state("load", timeout=30000)
                page.wait_for_timeout(600)
                step("공유 링크 #해시 유지", page.url == REDIRECT_TARGET + SHARE_HASH, page.url)
                d = sample()
                smoke["samples"]["deeplink"] = d
                step("새 도구에 공유 링크 값 적용(9명·7,000만원)",
                     d["people"] == "9" and d["pay"] == "7000" and "9명" in (d["rate"] or ""),
                     "people=%s pay=%s rate=%s" % (d["people"], d["pay"], d["rate"]))
            except Exception as e:
                smoke["ok"] = False
                failures.append("SMOKE could not finish (%s)" % short_err(str(e)))

            for st in smoke["steps"]:
                if not st["ok"]:
                    failures.append("SMOKE %s — %s" % (st["step"], st["info"]))
            real_smoke_errs = [short_err(x) for x in smoke_errs if not is_noise(x)]
            if real_smoke_errs:
                failures.append("SMOKE %d page error(s): %s" % (len(real_smoke_errs), real_smoke_errs[0]))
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
        "stub": detail["stub"],
        "meta": detail["meta"],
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
    st = rep.get("stub") or {}
    if st.get("views"):
        lines.append("%-10s %-6s %-6s %-6s %-7s %-7s %-8s %s" % (
            "/ (stub)", st["views"].get("390", "-"), st["views"].get("320", "-"), st["views"].get("1280", "-"),
            st.get("errors", "?"), st.get("scroll_failures", "?"), st.get("taps", "?"), "-"))
    sm = rep.get("smoke") or {}
    lines.append("SMOKE redirect       %s (%d/%d steps)" % (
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
