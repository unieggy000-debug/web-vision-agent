"""Frontend inspection — evidence-only Playwright page probes (no tech guessing)."""

from __future__ import annotations

import re
from urllib.parse import urljoin, urlparse

from playwright.sync_api import sync_playwright
from tools.url_safety import assert_final_page_url, install_navigation_guard, validate_public_url
from tools.security import redact_data, redact_text, safe_url

GOTO_TIMEOUT_MS = 20_000
WAIT_MS = 500
MAX_SCRIPT_SAMPLES = 40
MAX_CLUE_ITEMS = 25
MAX_KEYFRAMES = 12
MAX_TRANSITION_RULES = 24
MAX_SELECTOR_LEN = 120
MAX_RULE_CSS_CHARS = 400
MAX_TOTAL_CHARS = 6000
MAX_USED_BY = 5

# Patterns: name -> list of regexes matched against HTML / script URLs / globals.
LIBRARY_PATTERNS: list[tuple[str, list[re.Pattern[str]]]] = [
    ("GSAP", [re.compile(r"gsap", re.I), re.compile(r"ScrollTrigger", re.I), re.compile(r"TweenMax", re.I)]),
    ("Three.js", [re.compile(r"three(?:\.min)?\.js", re.I), re.compile(r"three/build", re.I), re.compile(r"\bTHREE\b")]),
    ("Lenis", [re.compile(r"lenis", re.I)]),
    ("Framer Motion", [re.compile(r"framer-motion", re.I), re.compile(r"framer\.motion", re.I)]),
    ("Lottie", [re.compile(r"lottie", re.I), re.compile(r"bodymovin", re.I)]),
    ("Swiper", [re.compile(r"swiper", re.I)]),
    ("Barba.js", [re.compile(r"barba(?:\.js|\.umd)?", re.I), re.compile(r"@barba/core", re.I)]),
    ("Anime.js", [re.compile(r"anime(?:\.min)?\.js", re.I), re.compile(r"animejs", re.I)]),
    ("Locomotive Scroll", [re.compile(r"locomotive[-_]?scroll", re.I)]),
    ("React", [re.compile(r"react(?:[-.]dom)?(?:\.production|\.development)?(?:\.min)?\.js", re.I), re.compile(r"__REACT_DEVTOOLS", re.I)]),
    ("Vue", [re.compile(r"vue(?:\.runtime)?(?:\.esm)?(?:\.min)?\.js", re.I), re.compile(r"__VUE__", re.I)]),
    ("Next.js", [re.compile(r"__NEXT_DATA__", re.I), re.compile(r"/_next/", re.I), re.compile(r"next/dist", re.I)]),
    ("Nuxt", [re.compile(r"__NUXT__", re.I), re.compile(r"/_nuxt/", re.I)]),
    ("Svelte", [re.compile(r"svelte", re.I), re.compile(r"__svelte", re.I)]),
    ("Astro", [re.compile(r"astro-island", re.I), re.compile(r"data-astro-", re.I)]),
    ("Webpack", [re.compile(r"webpack", re.I), re.compile(r"__webpack_require__", re.I)]),
    ("Vite", [re.compile(r"/@vite/", re.I), re.compile(r"vite/client", re.I)]),
]

FRAMEWORK_CHECKS: list[tuple[str, str, str]] = [
    # name, kind, pattern_or_key
    ("Next.js", "html", r"__NEXT_DATA__"),
    ("Next.js", "html", r"/_next/"),
    ("Nuxt", "html", r"__NUXT__"),
    ("Nuxt", "html", r"/_nuxt/"),
    ("Astro", "html", r"astro-island"),
    ("Astro", "html", r"data-astro-"),
    ("React", "global", "React"),
    ("React", "global", "__REACT_DEVTOOLS_GLOBAL_HOOK__"),
    ("Vue", "global", "Vue"),
    ("Vue", "global", "__VUE__"),
    ("Svelte", "html", r"__svelte"),
]


def _fail(url: str, error: str) -> dict:
    return {
        "ok": False,
        "url": safe_url(url or "", keep_public_query=True),
        "framework": None,
        "libraries": [],
        "frontend_clues": None,
        "animation_clues": [],
        "motion_css": empty_motion_css(),
        "error": redact_text(error),
    }


def empty_motion_css() -> dict:
    return {"keyframes": [], "transitions": [], "omitted": []}


def _clip(text: object, limit: int) -> str:
    value = str(text or "").strip()
    if len(value) <= limit:
        return value
    return value[: max(0, limit - 1)] + "…"


def cap_motion_css(raw: object) -> dict:
    """Keep only capped, in-use keyframes/transitions. Never invents rules."""
    out = empty_motion_css()
    if not isinstance(raw, dict):
        return out

    omitted: list[str] = []
    for item in raw.get("omitted") or []:
        text = str(item or "").strip()
        if text and text not in omitted:
            omitted.append(text)

    unused = int(raw.get("unused_keyframe_count") or 0)
    if unused > 0:
        omitted.append(f"unused_keyframes:{unused}")

    keyframes: list[dict] = []
    for item in raw.get("keyframes") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        css = _clip(item.get("css"), MAX_RULE_CSS_CHARS)
        if not name or not css:
            continue
        used_by: list[str] = []
        for sel in item.get("used_by") or []:
            clipped = _clip(sel, MAX_SELECTOR_LEN)
            if clipped and clipped not in used_by:
                used_by.append(clipped)
            if len(used_by) >= MAX_USED_BY:
                break
        keyframes.append({"name": name[:80], "css": css, "used_by": used_by})
        if len(keyframes) >= MAX_KEYFRAMES:
            omitted.append("capped")
            break

    transitions: list[dict] = []
    for item in raw.get("transitions") or []:
        if not isinstance(item, dict):
            continue
        css = _clip(item.get("css"), MAX_RULE_CSS_CHARS)
        selector = _clip(item.get("selector"), MAX_SELECTOR_LEN)
        if not css:
            continue
        triggers: list[str] = []
        for trig in item.get("triggers") or []:
            t = str(trig or "").strip().lower()
            if t in {"hover", "focus", "active", "rest"} and t not in triggers:
                triggers.append(t)
        if not triggers:
            triggers = ["rest"]
        transitions.append(
            {
                "selector": selector,
                "css": css,
                "duration": _clip(item.get("duration"), 80),
                "triggers": triggers,
            }
        )
        if len(transitions) >= MAX_TRANSITION_RULES:
            if "capped" not in omitted:
                omitted.append("capped")
            break

    budget = MAX_TOTAL_CHARS
    def _fits(blob: str) -> bool:
        nonlocal budget
        n = len(blob)
        if n > budget:
            return False
        budget -= n
        return True

    kept_kf: list[dict] = []
    for item in keyframes:
        if _fits(item["css"]):
            kept_kf.append(item)
        else:
            if "capped" not in omitted:
                omitted.append("capped")
            break
    kept_tr: list[dict] = []
    for item in transitions:
        if _fits(item["css"]):
            kept_tr.append(item)
        else:
            if "capped" not in omitted:
                omitted.append("capped")
            break

    out["keyframes"] = kept_kf
    out["transitions"] = kept_tr
    out["omitted"] = omitted
    return out


def merge_motion_css_into_case(case: dict, cache: dict[str, dict]) -> dict:
    """Attach cached inspect_frontend motion_css onto a save_case payload."""
    from tools.memory import normalize_url

    if not isinstance(case, dict):
        return case
    url = normalize_url(str(case.get("url") or ""))
    cached = cache.get(url) if url else None
    if not isinstance(cached, dict):
        return case
    if not (
        cached.get("keyframes")
        or cached.get("transitions")
        or cached.get("omitted")
    ):
        return case
    out = dict(case)
    frontend = dict(out.get("frontend") if isinstance(out.get("frontend"), dict) else {})
    frontend["motion_css"] = cap_motion_css(cached)
    out["frontend"] = frontend
    return out


MOTION_CSS_PROBE = """() => {
  const MAX_SAMPLE = 800;
  const sample = Array.from(document.querySelectorAll('body *')).slice(0, MAX_SAMPLE);

  const selFor = (el) => {
    try {
      if (el.id) return el.tagName.toLowerCase() + '#' + el.id;
      const raw = typeof el.className === 'string' ? el.className.trim() : '';
      const cls = raw ? raw.split(/\\s+/).slice(0, 2).join('.') : '';
      const tag = el.tagName.toLowerCase();
      return cls ? (tag + '.' + cls) : tag;
    } catch (e) {
      return (el && el.tagName) ? el.tagName.toLowerCase() : 'el';
    }
  };

  const usedNames = new Set();
  const usedBy = {};
  const computedTransitions = [];

  for (const el of sample) {
    let s;
    try { s = getComputedStyle(el); } catch (e) { continue; }
    const tr = (s.transition || '').trim();
    const trDur = (s.transitionDuration || '').trim();
    const animName = (s.animationName || '').trim();
    const animDur = (s.animationDuration || '').trim();
    const hasTr = tr && tr !== 'none' && tr !== 'all 0s ease 0s' && trDur && trDur !== '0s' && !/^0s(, 0s)*$/.test(trDur);
    const names = (animName && animName !== 'none')
      ? animName.split(',').map(x => x.trim().replace(/^["']|["']$/g, '')).filter(Boolean)
      : [];
    const selector = selFor(el);
    for (const n of names) {
      usedNames.add(n);
      if (!usedBy[n]) usedBy[n] = [];
      if (usedBy[n].indexOf(selector) === -1) usedBy[n].push(selector);
    }
    if (hasTr) {
      computedTransitions.push({
        selector: selector,
        css: selector + ' { transition: ' + tr + '; }',
        duration: trDur,
        triggers: ['rest']
      });
    }
  }

  const keyframesAll = [];
  const styleRules = [];
  const omitted = [];

  const triggersOf = (sel) => {
    const t = [];
    if (/:hover\\b/i.test(sel)) t.push('hover');
    if (/:focus\\b/i.test(sel)) t.push('focus');
    if (/:active\\b/i.test(sel)) t.push('active');
    return t;
  };

  const stripPseudos = (sel) => sel.replace(/:(hover|focus-visible|focus-within|focus|active)(\\([^)]*\\))?/gi, '');

  const selectorHitsDom = (sel) => {
    const base = stripPseudos(sel || '');
    const parts = base.split(',');
    for (const part of parts) {
      const q = part.trim();
      if (!q) continue;
      try {
        if (document.querySelector(q)) return true;
      } catch (e) {}
    }
    return false;
  };

  const isMotionStyle = (style) => {
    if (!style) return { motion: false, anim: '', tr: '', dur: '' };
    const anim = (style.animationName || style.getPropertyValue('animation-name') || '').trim();
    const tr = (style.transition || style.getPropertyValue('transition') || '').trim();
    const trProp = (style.transitionProperty || style.getPropertyValue('transition-property') || '').trim();
    const dur = (
      style.transitionDuration ||
      style.getPropertyValue('transition-duration') ||
      style.animationDuration ||
      style.getPropertyValue('animation-duration') ||
      ''
    ).trim();
    const transform = (style.transform || style.getPropertyValue('transform') || '').trim();
    const opacity = (style.opacity || style.getPropertyValue('opacity') || '').trim();
    const filter = (style.filter || style.getPropertyValue('filter') || '').trim();
    const hasAnim = !!(anim && anim !== 'none');
    const hasTr = !!(tr && tr !== 'none') || !!(trProp && trProp !== 'none');
    const hasMotionProp = !!(transform && transform !== 'none') || opacity !== '' || !!(filter && filter !== 'none');
    return {
      motion: hasAnim || hasTr || hasMotionProp,
      anim,
      tr: tr || trProp,
      dur
    };
  };

  const walk = (rules) => {
    if (!rules) return;
    for (const rule of rules) {
      try {
        const type = rule.type;
        if (type === CSSRule.KEYFRAMES_RULE || type === 7) {
          keyframesAll.push({ name: rule.name, css: String(rule.cssText || '') });
        } else if (type === CSSRule.STYLE_RULE || type === 1) {
          const sel = String(rule.selectorText || '');
          const info = isMotionStyle(rule.style);
          const trig = triggersOf(sel);
          if (!info.motion && !trig.length) continue;
          if (!info.motion) continue;
          if (!selectorHitsDom(sel)) continue;
          if (info.anim && info.anim !== 'none') {
            info.anim.split(',').forEach(n => {
              const name = n.trim().replace(/^["']|["']$/g, '');
              if (name) usedNames.add(name);
            });
          }
          styleRules.push({
            selector: sel,
            css: String(rule.cssText || ''),
            duration: info.dur,
            triggers: trig.length ? trig : ['rest']
          });
        } else if (rule.cssRules) {
          walk(rule.cssRules);
        }
      } catch (e) {}
    }
  };

  for (const sheet of Array.from(document.styleSheets || [])) {
    try {
      walk(sheet.cssRules);
    } catch (e) {
      omitted.push('cross_origin_stylesheet');
    }
  }

  const keyframes = [];
  for (const kf of keyframesAll) {
    if (!usedNames.has(kf.name)) continue;
    keyframes.push({
      name: kf.name,
      css: kf.css,
      used_by: (usedBy[kf.name] || []).slice(0, 5)
    });
  }

  const seen = new Set();
  const transitions = [];
  const pushRule = (row) => {
    const key = (row.css || '') + '|' + (row.selector || '');
    if (seen.has(key)) return;
    seen.add(key);
    transitions.push(row);
  };
  styleRules.forEach(pushRule);
  computedTransitions.forEach(pushRule);

  return {
    keyframes,
    transitions,
    omitted: Array.from(new Set(omitted)),
    unused_keyframe_count: Math.max(0, keyframesAll.length - keyframes.length)
  };
}"""


def extract_motion_css_from_page(page) -> dict:
    """Read in-use CSS motion rules from an open Playwright page."""
    try:
        raw = page.evaluate(MOTION_CSS_PROBE)
    except Exception:
        return empty_motion_css()
    return cap_motion_css(raw)


def _add_unique(items: list[str], value: str, limit: int = MAX_CLUE_ITEMS) -> None:
    value = (value or "").strip()
    if not value or value in items:
        return
    if len(items) >= limit:
        return
    items.append(value)


def _scriptish_corpus(html: str, script_srcs: list[str]) -> list[tuple[str, str]]:
    """Keep source provenance so a word in page copy is not runtime proof."""
    parts: list[tuple[str, str]] = [("script_url", s) for s in script_srcs]
    without_scripts = re.sub(r"<script\b[^>]*>.*?</script>", " ", html or "", flags=re.I | re.S)
    for m in re.finditer(r"<script\b([^>]*)>(.*?)</script>", html or "", re.I | re.S):
        if not re.search(r"\bsrc\s*=", m.group(1), re.I):
            parts.append(("inline_script", m.group(2)[:8_000]))
    for m in re.finditer(r"""\b(?:class|id)=['\"]([^'\"]+)['\"]""", without_scripts, re.I):
        parts.append(("dom_attribute", m.group(1)[:200]))
    for m in re.finditer(r"""\bdata-[\w-]+=['\"]([^'\"]+)['\"]""", without_scripts, re.I):
        parts.append(("dom_attribute", m.group(0)[:200]))
    visible_text = re.sub(r"<style\b[^>]*>.*?</style>", " ", without_scripts, flags=re.I | re.S)
    visible_text = re.sub(r"<[^>]+>", " ", visible_text)
    parts.append(("page_text", visible_text[:100_000]))
    return parts


def _match_libraries(html: str, script_srcs: list[str], globals_hit: dict) -> list[dict]:
    found: dict[str, dict] = {}
    haystacks = _scriptish_corpus(html, script_srcs)
    rank = {"unknown": 0, "medium": 1, "high": 2}

    for name, patterns in LIBRARY_PATTERNS:
        matches: list[tuple[int, str, str, str]] = []
        for source, hay in haystacks:
            for pattern in patterns:
                m = pattern.search(hay or "")
                if not m:
                    continue
                matched = m.group(0)[:80]
                if source == "script_url":
                    evidence_url = safe_url(hay)[:300]
                    confidence = "medium"  # Loaded asset, but not proof it ran.
                    evidence = f"script_url: {evidence_url} (matched {matched})"
                elif source == "dom_attribute" and (
                    matched.startswith("__") or re.search(r"svelte-[a-z0-9]{6,}", hay, re.I)
                ):
                    confidence = "medium"
                    evidence = f"dom_runtime_marker: {matched}"
                else:
                    confidence = "unknown"
                    evidence = f"{source}: keyword {matched} (runtime unverified)"
                matches.append((rank[confidence], source, matched, evidence))
                break
        if matches:
            matches.sort(key=lambda item: item[0], reverse=True)
            best = matches[0]
            evidence = list(dict.fromkeys(item[3] for item in matches))[:5]
            found[name] = {
                "name": name,
                "confidence": ("unknown", "medium", "high")[best[0]],
                "evidence": evidence,
                "evidence_source": best[1],
                "matched_keyword": best[2],
            }

    # SvelteKit entry assets are stronger than a generic mention of Svelte.
    sveltekit_asset = next(
        (s for s in script_srcs if re.search(r"/_app/immutable/entry/(?:start|app)[^/]*\.js", urlparse(s).path, re.I)),
        None,
    )
    if sveltekit_asset:
        evidence_url = safe_url(sveltekit_asset)[:300]
        found["Svelte"] = {
            "name": "Svelte", "confidence": "high",
            "evidence": [f"sveltekit_script_url: {evidence_url}"],
            "evidence_source": "sveltekit_script_url", "matched_keyword": "/_app/immutable/entry/",
        }

    # Globals are strong evidence even without script URL match.
    global_lib_map = {
        "gsap": "GSAP",
        "GreenSockGlobals": "GSAP",
        "THREE": "Three.js",
        "Lenis": "Lenis",
        "anime": "Anime.js",
        "LocomotiveScroll": "Locomotive Scroll",
        "barba": "Barba.js",
        "Swiper": "Swiper",
    }
    for gkey, lname in global_lib_map.items():
        if globals_hit.get(gkey):
            entry = found.get(lname) or {
                "name": lname,
                "confidence": "high",
                "evidence": [],
            }
            tip = f"window.{gkey} is present"
            if tip not in entry["evidence"]:
                entry["evidence"] = [tip] + list(entry.get("evidence") or [])
            entry["confidence"] = "high"
            entry["evidence_source"] = "runtime_global"
            entry["matched_keyword"] = gkey
            found[lname] = entry

    return list(found.values())


def _detect_framework(html: str, globals_hit: dict, script_srcs: list[str]) -> dict:
    evidence: list[str] = []
    name = "unknown"
    confidence = "unknown"

    if globals_hit.get("__NEXT_DATA__") or "__NEXT_DATA__" in html or any(
        "/_next/" in s for s in script_srcs
    ):
        ev = []
        if globals_hit.get("__NEXT_DATA__"):
            ev.append("window.__NEXT_DATA__ is present")
        if "__NEXT_DATA__" in html:
            ev.append("Detected __NEXT_DATA__ in page HTML")
        for s in script_srcs:
            if "/_next/" in s:
                ev.append(safe_url(s))
                break
        return {"name": "Next.js", "confidence": "high", "evidence": ev[:5]}

    if globals_hit.get("__NUXT__") or "__NUXT__" in html or any("/_nuxt/" in s for s in script_srcs):
        ev = []
        if globals_hit.get("__NUXT__"):
            ev.append("window.__NUXT__ is present")
        if "__NUXT__" in html:
            ev.append("Detected __NUXT__ in page HTML")
        for s in script_srcs:
            if "/_nuxt/" in s:
                ev.append(safe_url(s))
                break
        return {"name": "Nuxt", "confidence": "high", "evidence": ev[:5]}

    if "astro-island" in html or "data-astro-" in html:
        return {
            "name": "Astro",
            "confidence": "high",
            "evidence": ["Detected Astro island / data-astro-* markers in HTML"],
        }

    sveltekit_asset = next(
        (s for s in script_srcs if re.search(r"/_app/immutable/entry/(?:start|app)[^/]*\.js", urlparse(s).path, re.I)),
        None,
    )
    if sveltekit_asset:
        evidence_url = safe_url(sveltekit_asset)[:300]
        return {"name": "SvelteKit", "confidence": "high", "evidence": [f"sveltekit_script_url: {evidence_url}"]}

    if globals_hit.get("__REACT_DEVTOOLS_GLOBAL_HOOK__") or globals_hit.get("React"):
        evidence = []
        if globals_hit.get("React"):
            evidence.append("window.React is present")
        if globals_hit.get("__REACT_DEVTOOLS_GLOBAL_HOOK__"):
            evidence.append("window.__REACT_DEVTOOLS_GLOBAL_HOOK__ is present")
        for s in script_srcs:
            if re.search(r"react", s, re.I):
                evidence.append(safe_url(s))
                break
        return {
            "name": "React",
            "confidence": "medium" if evidence else "low",
            "evidence": evidence[:5],
        }

    if globals_hit.get("Vue") or globals_hit.get("__VUE__"):
        evidence = []
        if globals_hit.get("Vue"):
            evidence.append("window.Vue is present")
        if globals_hit.get("__VUE__"):
            evidence.append("window.__VUE__ is present")
        return {"name": "Vue", "confidence": "medium", "evidence": evidence}

    without_scripts = re.sub(r"<script\b[^>]*>.*?</script>", " ", html or "", flags=re.I | re.S)
    if re.search(r"\b(?:class|id)=['\"][^'\"]*\bsvelte-[a-z0-9]{6,}", without_scripts, re.I):
        return {"name": "Svelte", "confidence": "medium", "evidence": ["dom_runtime_marker: svelte-* class/id"]}

    if 'id="__next"' in html or "id='__next'" in html:
        return {"name": "Next.js", "confidence": "medium", "evidence": ['HTML marker: id="__next"']}

    return {"name": name, "confidence": confidence, "evidence": evidence}


def inspect_frontend(url: str) -> dict:
    """
    Page-level frontend inspection with evidence-only reporting.

    Never raises to the Agent Loop. Does not download whole sites or guess tech from visuals.
    """
    if not (url or "").strip():
        return _fail(url or "", "Empty URL.")

    try:
        url = validate_public_url(url, resolve_dns=True)
    except ValueError as exc:
        return _fail("", f"Unsafe URL: {exc}")
    playwright = None
    browser = None

    try:
        playwright = sync_playwright().start()
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        install_navigation_guard(page)
        page.goto(url, wait_until="domcontentloaded", timeout=GOTO_TIMEOUT_MS)
        page.wait_for_timeout(WAIT_MS)

        final_url = assert_final_page_url(page)
        html = page.content() or ""
        # Cap HTML corpus size for regex scanning.
        html_scan = html[:500_000]

        probe = page.evaluate(
            """() => {
              const scripts = Array.from(document.scripts || []).map(s => ({
                src: s.src || '',
                type: s.type || '',
                inlineLen: s.src ? 0 : (s.textContent || '').length
              }));
              const links = Array.from(document.querySelectorAll('link[href]')).map(l => ({
                rel: l.rel || '',
                href: l.href || ''
              }));
              const meta = Array.from(document.querySelectorAll('meta')).map(m => ({
                name: m.getAttribute('name') || m.getAttribute('property') || '',
                content: (m.getAttribute('content') || '').slice(0, 120)
              })).filter(m => m.name);
              const globals = {
                React: typeof window.React !== 'undefined',
                Vue: typeof window.Vue !== 'undefined',
                __VUE__: typeof window.__VUE__ !== 'undefined',
                __REACT_DEVTOOLS_GLOBAL_HOOK__: typeof window.__REACT_DEVTOOLS_GLOBAL_HOOK__ !== 'undefined',
                gsap: typeof window.gsap !== 'undefined',
                GreenSockGlobals: typeof window.GreenSockGlobals !== 'undefined',
                THREE: typeof window.THREE !== 'undefined',
                Lenis: typeof window.Lenis !== 'undefined',
                anime: typeof window.anime !== 'undefined',
                LocomotiveScroll: typeof window.LocomotiveScroll !== 'undefined',
                barba: typeof window.barba !== 'undefined',
                Swiper: typeof window.Swiper !== 'undefined',
                __NEXT_DATA__: typeof window.__NEXT_DATA__ !== 'undefined',
                __NUXT__: typeof window.__NUXT__ !== 'undefined'
              };
              const media = {
                canvas: document.querySelectorAll('canvas').length,
                video: document.querySelectorAll('video').length,
                svg: document.querySelectorAll('svg').length,
                iframe: document.querySelectorAll('iframe').length,
                webglContexts: (() => {
                  let n = 0;
                  document.querySelectorAll('canvas').forEach(c => {
                    try {
                      if (c.getContext('webgl') || c.getContext('webgl2') || c.getContext('experimental-webgl')) n += 1;
                    } catch (e) {}
                  });
                  return n;
                })()
              };
              const sample = Array.from(document.querySelectorAll('body *')).slice(0, 800);
              let transition = 0, animation = 0, transform = 0, opacityAnimated = 0;
              let filter = 0, backdrop = 0, fixed = 0, sticky = 0;
              for (const el of sample) {
                const s = getComputedStyle(el);
                if (s.transition && s.transition !== 'all 0s ease 0s' && s.transition !== 'none') transition += 1;
                if (s.animation && s.animation !== 'none' && s.animationName !== 'none') animation += 1;
                if (s.transform && s.transform !== 'none') transform += 1;
                if (s.filter && s.filter !== 'none') filter += 1;
                if (s.backdropFilter && s.backdropFilter !== 'none') backdrop += 1;
                if (s.position === 'fixed') fixed += 1;
                if (s.position === 'sticky') sticky += 1;
                if (s.opacity !== '1' && s.opacity !== '') opacityAnimated += 1;
              }
              return { scripts, links, meta, globals, media, cssCounts: {
                transition, animation, transform, filter, backdropFilter: backdrop, fixed, sticky,
                nonOpaque: opacityAnimated, sampled: sample.length
              }};
            }"""
        )

        script_srcs: list[str] = []
        scripts_clue: list[str] = []
        for item in (probe.get("scripts") or [])[:MAX_SCRIPT_SAMPLES]:
            src = (item.get("src") or "").strip()
            if src:
                clean_src = safe_url(urljoin(final_url, src))
                script_srcs.append(clean_src)
                _add_unique(scripts_clue, clean_src)
            elif int(item.get("inlineLen") or 0) > 0:
                _add_unique(scripts_clue, f"inline script (~{item.get('inlineLen')} chars)")

        # Absolute-ize relative script URLs for evidence clarity.
        abs_scripts = []
        for s in script_srcs:
            abs_scripts.append(safe_url(urljoin(final_url, s)))

        globals_hit = {k: bool(v) for k, v in (probe.get("globals") or {}).items() if v}

        libraries = _match_libraries(html_scan, abs_scripts, globals_hit)
        framework = _detect_framework(html_scan, globals_hit, abs_scripts)

        css_clues: list[str] = []
        counts = probe.get("cssCounts") or {}
        for key, label in [
            ("transition", "elements with CSS transition"),
            ("animation", "elements with CSS animation"),
            ("transform", "elements with CSS transform"),
            ("filter", "elements with CSS filter"),
            ("backdropFilter", "elements with backdrop-filter"),
            ("fixed", "position:fixed elements"),
            ("sticky", "position:sticky elements"),
            ("nonOpaque", "elements with opacity != 1"),
        ]:
            n = int(counts.get(key) or 0)
            if n > 0:
                css_clues.append(f"{label}: {n} (sampled {counts.get('sampled', 0)} nodes)")

        dom_clues: list[str] = []
        for link in (probe.get("links") or [])[:20]:
            href = link.get("href") or ""
            rel = link.get("rel") or ""
            if href:
                _add_unique(dom_clues, f"link[{redact_text(rel)}]: {safe_url(urljoin(final_url, href))}")
        for meta in (probe.get("meta") or [])[:15]:
            meta_name = redact_text(meta.get("name"))
            meta_content = "[redacted]" if re.search(
                r"(?i)auth|cookie|token|secret|key|password|signature", meta_name
            ) else redact_text(meta.get("content"))
            _add_unique(dom_clues, f"meta[{meta_name}]: {meta_content}")

        # data-* / generator hints from HTML (evidence snippets only).
        for pat, label in [
            (r'data-reactroot', "data-reactroot attribute"),
            (r'data-reactid', "data-reactid attribute"),
            (r'id="__next"', "div#__next"),
            (r'id="__nuxt"', "div#__nuxt"),
            (r'ng-version=', "Angular ng-version attribute"),
        ]:
            if re.search(pat, html_scan, re.I):
                _add_unique(dom_clues, f"HTML marker: {label}")

        media_clues: list[str] = []
        media = probe.get("media") or {}
        for key in ("canvas", "video", "svg", "iframe", "webglContexts"):
            n = int(media.get(key) or 0)
            if n > 0:
                media_clues.append(f"{key}: {n}")

        animation_clues: list[str] = []
        if int(counts.get("transition") or 0) > 0:
            animation_clues.append("CSS transitions present on sampled DOM nodes")
        if int(counts.get("animation") or 0) > 0:
            animation_clues.append("CSS animations present on sampled DOM nodes")
        if int(counts.get("transform") or 0) > 0:
            animation_clues.append("CSS transforms present on sampled DOM nodes")
        if int(media.get("webglContexts") or 0) > 0:
            animation_clues.append("Canvas WebGL context(s) obtained successfully")
        if int(media.get("canvas") or 0) > 0 and int(media.get("webglContexts") or 0) == 0:
            animation_clues.append("canvas elements present; WebGL context not confirmed")
        for lib in libraries:
            if lib.get("confidence") == "unknown":
                continue
            if lib["name"] in {
                "GSAP",
                "Three.js",
                "Lenis",
                "Lottie",
                "Anime.js",
                "Locomotive Scroll",
                "Barba.js",
                "Framer Motion",
                "Swiper",
            }:
                animation_clues.append(
                    f"{lib['name']} evidence: {'; '.join(lib.get('evidence') or [])}"
                )

        frontend_clues = {
            "css": css_clues,
            "dom": dom_clues,
            "media": media_clues,
            "scripts": scripts_clue,
        }

        motion_css = extract_motion_css_from_page(page)

        return redact_data({
            "ok": True,
            "url": safe_url(final_url or url, keep_public_query=True),
            "framework": framework,
            "libraries": libraries,
            "frontend_clues": frontend_clues,
            "animation_clues": animation_clues,
            "motion_css": motion_css,
            "error": None,
        })
    except Exception as exc:
        return _fail(url, f"{type(exc).__name__}: {exc}")
    finally:
        if browser is not None:
            try:
                browser.close()
            except Exception:
                pass
        if playwright is not None:
            try:
                playwright.stop()
            except Exception:
                pass
