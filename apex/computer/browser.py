"""A browser APEX drives while you watch.

The window opens on your screen (not hidden) with an APEX cursor that glides to each button
before it is pressed and a caption that says what is happening and why. Pages are read as
text first: every button, link and box gets a number, and the Executor answers with that
number. A screenshot goes to a vision model only when a page has nothing readable (a canvas
or a game).

The browser is the one already on the laptop when there is one (Edge on Windows, then
Chrome), so nothing has to be downloaded. ``APEX_BROWSER`` picks another: ``msedge``,
``chrome``, ``chromium`` (Playwright's own) or the path to a browser program. It uses a
profile folder on the stick, so your normal browser's sign-ins and cookies are not touched.
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import Any, Protocol

OVERLAY_JS = r"""
(() => {
  if (window.__apex) return;
  const reduce = matchMedia('(prefers-reduced-motion: reduce)').matches;
  const css = document.createElement('style');
  css.textContent = `
    #apex-cursor{position:fixed;left:0;top:0;width:22px;height:22px;margin:-11px 0 0 -11px;z-index:2147483647;
      pointer-events:none;border-radius:50%;background:rgba(255,122,61,.9);box-shadow:0 0 0 4px rgba(255,122,61,.25),0 2px 8px rgba(0,0,0,.35);
      transition:transform ${reduce ? 0 : 220}ms cubic-bezier(.2,.8,.2,1),opacity 150ms ease-out;will-change:transform}
    #apex-cursor.press{animation:apexpress 180ms ease-out}
    @keyframes apexpress{50%{box-shadow:0 0 0 10px rgba(255,122,61,.15),0 2px 8px rgba(0,0,0,.35)}}
    #apex-caption{position:fixed;left:50%;bottom:18px;z-index:2147483647;pointer-events:none;max-width:70vw;
      transform:translate(-50%,0);font:500 13px/1.4 system-ui,sans-serif;color:#fff;background:rgba(20,20,28,.88);
      padding:8px 14px;border-radius:10px;box-shadow:0 4px 18px rgba(0,0,0,.3);transition:opacity 150ms ease-out}
    #apex-caption b{color:#ff7a3d;font-weight:600}
    .apex-ring{outline:2px solid #ff7a3d !important;outline-offset:2px !important}`;
  document.documentElement.appendChild(css);
  const cur = document.createElement('div'); cur.id = 'apex-cursor';
  const cap = document.createElement('div'); cap.id = 'apex-caption'; cap.style.opacity = 0;
  document.documentElement.append(cur, cap);
  let ring = null;
  window.__apex = {
    move(x, y) { cur.style.transform = `translate(${x}px,${y}px)`; },
    press() { cur.classList.remove('press'); void cur.offsetWidth; cur.classList.add('press'); },
    say(agent, text) { cap.innerHTML = ''; const b = document.createElement('b'); b.textContent = agent + ' · ';
      cap.append(b, document.createTextNode(text)); cap.style.opacity = 1; },
    mark(el) { if (ring) ring.classList.remove('apex-ring'); ring = el; if (el) el.classList.add('apex-ring'); },
  };
  window.__apex.move(innerWidth / 2, innerHeight / 2);
})();
"""

SNAPSHOT_JS = r"""
(limit) => {
  const sel = 'a[href],button,input,select,textarea,summary,[role=button],[role=link],[role=tab],' +
              '[role=checkbox],[role=menuitem],[role=option],[role=switch],[contenteditable=true]';
  const out = [];
  let n = 0;
  for (const el of document.querySelectorAll(sel)) {
    const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    if (r.width < 2 || r.height < 2 || s.visibility === 'hidden' || s.display === 'none') continue;
    if (el.type === 'hidden' || el.closest('#apex-caption')) continue;
    n += 1; el.setAttribute('data-apex-ref', String(n));
    const name = (el.getAttribute('aria-label') || el.innerText || el.value || el.placeholder ||
                  el.title || el.getAttribute('alt') || el.name || '').replace(/\s+/g, ' ').trim().slice(0, 80);
    const type = (el.getAttribute('type') || '').toLowerCase();
    const label = el.labels && el.labels[0] ? el.labels[0].innerText.trim().slice(0, 60) : '';
    out.push({ref: n, tag: el.tagName.toLowerCase(), role: el.getAttribute('role') || '', type,
      name: type === 'password' ? '' : name, label, placeholder: (el.placeholder || '').slice(0, 60),
      href: el.tagName === 'A' ? el.href.slice(0, 160) : '', checked: !!el.checked, disabled: !!el.disabled,
      inview: r.bottom > 0 && r.top < innerHeight});
    if (out.length >= limit) break;
  }
  const text = (document.body ? document.body.innerText : '').replace(/\n{3,}/g, '\n\n').slice(0, 5000);
  // The page's structure: headings, landmarks and anything shouting for attention, so the
  // Executor knows what is a heading and what is body text.
  const outline = [];
  const seen = (el) => { const r = el.getBoundingClientRect(), s = getComputedStyle(el);
                         return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  for (const el of document.querySelectorAll(
      'h1,h2,h3,h4,[role=heading],main,[role=main],nav,[role=navigation],form,[role=search],' +
      'dialog[open],[role=dialog],[role=alert],[aria-live=assertive]')) {
    if (outline.length >= 40 || el.closest('#apex-caption') || !seen(el)) continue;
    const tag = el.tagName.toLowerCase(), role = el.getAttribute('role') || '';
    let kind = /^h[1-6]$/.test(tag) ? tag : role === 'heading' ? 'h' + (el.getAttribute('aria-level') || '2')
             : role || ({main: 'main', nav: 'navigation', form: 'form', dialog: 'dialog'}[tag] || tag);
    if (el.getAttribute('aria-live') === 'assertive' && !role) kind = 'alert';
    const words = (el.getAttribute('aria-label') || (/^h|alert|dialog/.test(kind) ? el.innerText : '') || '')
                  .replace(/\s+/g, ' ').trim().slice(0, 100);
    outline.push({kind, text: words});
  }
  return {url: location.href, title: document.title, text, elements: out, outline,
          scroll: Math.round(scrollY), height: document.documentElement.scrollHeight};
}
"""


class Driver(Protocol):
    def observe(self) -> dict[str, Any]: ...
    def act(self, action: dict[str, Any]) -> str: ...
    def screenshot(self, path: Path) -> Path | None: ...
    def caption(self, agent: str, text: str) -> None: ...
    def close(self) -> None: ...


# A browser that hangs on start shouldn't hold the run for minutes: give up and try the next one.
LAUNCH_TIMEOUT_MS = 45_000
# Skip the welcome pages, default-browser prompts and Edge's background start-up that can stall a launch.
QUIET_START = ["--no-first-run", "--no-default-browser-check", "--disable-sync",
               "--disable-features=msEdgeStartupBoost,EdgeSigninPromo,msImplicitSignin"]


def profile_dir(opts: dict[str, Any] | None = None) -> Path:
    """Where APEX's own browser profile lives, one per browser so Edge and Chrome never share one."""
    from apex.memory.store import default_memory_dir
    name = "chromium"
    if opts:
        name = opts.get("channel") or ("custom" if opts.get("executable_path") else "chromium")
    d = Path(default_memory_dir()).parent / "browser-profile" / name
    d.mkdir(parents=True, exist_ok=True)
    return d


def use_sandbox() -> bool:
    """Keep the browser's own sandbox on. Playwright turns it off by default, which
    makes Edge and Chrome warn about --no-sandbox. Only Linux running as root or in a
    CI container really needs it off. APEX_BROWSER_SANDBOX=0 or 1 overrides."""
    forced = os.environ.get("APEX_BROWSER_SANDBOX", "").strip()
    if forced in ("0", "1"):
        return forced == "1"
    if sys.platform in ("win32", "darwin"):
        return True
    as_root = hasattr(os, "geteuid") and os.geteuid() == 0
    in_ci = bool(os.environ.get("CI")) or Path("/.dockerenv").exists()
    return not (as_root or in_ci)


def _launch_options(choice: str | None) -> list[dict[str, Any]]:
    choice = (choice or os.environ.get("APEX_BROWSER") or "").strip()
    if choice and (os.sep in choice or choice.endswith(".exe")):
        return [{"executable_path": choice}]
    if choice in ("msedge", "chrome", "chrome-beta"):
        return [{"channel": choice}]
    if choice == "chromium":
        return [{}]
    return [{"channel": "msedge"}, {"channel": "chrome"}, {}]


class Browser:
    """A Playwright browser window with the APEX cursor and caption."""

    def __init__(self, headless: bool = False, slow: float = 0.25, browser: str | None = None,
                 width: int = 1280, height: int = 860) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as e:
            raise RuntimeError("browser use needs Playwright: pip install 'apex-ai-dev-engine[computer]'") from e
        self.slow = 0 if headless else slow
        self._pw = sync_playwright().start()
        errors = []
        self._ctx = None
        for opts in _launch_options(browser):
            try:
                self._ctx = self._pw.chromium.launch_persistent_context(
                    str(profile_dir(opts)), headless=headless, viewport={"width": width, "height": height},
                    accept_downloads=False, timeout=LAUNCH_TIMEOUT_MS, args=QUIET_START,
                    chromium_sandbox=use_sandbox(), **opts)
                break
            except Exception as e:  # noqa: BLE001 - try the next browser
                errors.append(f"{opts.get('channel') or opts.get('executable_path') or 'chromium'}: "
                              f"{str(e).splitlines()[0][:120]}")
        if self._ctx is None:
            self._pw.stop()
            raise RuntimeError("no browser could start: " + "; ".join(errors) +
                               "\n  Install one with: python -m playwright install chromium")
        self._ctx.add_init_script(OVERLAY_JS)
        self.page = self._ctx.pages[0] if self._ctx.pages else self._ctx.new_page()
        self._cursor = (width / 2, height / 2)

    # ── looking ──────────────────────────────────────────────────────────────
    def _overlay(self) -> None:
        try:
            self.page.evaluate(OVERLAY_JS)
        except Exception:  # noqa: BLE001 - a page mid-navigation
            pass

    def observe(self) -> dict[str, Any]:
        try:
            self.page.wait_for_load_state("domcontentloaded", timeout=10_000)
        except Exception:  # noqa: BLE001
            pass
        self._overlay()
        return self.page.evaluate(SNAPSHOT_JS, 120)

    def screenshot(self, path: Path) -> Path | None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.page.screenshot(path=str(path))
        return path

    def caption(self, agent: str, text: str) -> None:
        try:
            self.page.evaluate("([a, t]) => window.__apex && window.__apex.say(a, t)", [agent, text[:160]])
        except Exception:  # noqa: BLE001
            pass

    # ── doing ────────────────────────────────────────────────────────────────
    def _el(self, ref: Any):
        loc = self.page.locator(f'[data-apex-ref="{int(ref)}"]')
        if loc.count() == 0:
            raise LookupError(f"there is no element [{ref}] on the page any more; look again")
        return loc.first

    def _glide(self, loc) -> None:
        loc.scroll_into_view_if_needed(timeout=5000)
        box = loc.bounding_box()
        if not box:
            return
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        self.page.evaluate("([x, y]) => window.__apex && window.__apex.move(x, y)", [x, y])
        loc.evaluate("el => window.__apex && window.__apex.mark(el)")
        time.sleep(self.slow)
        self.page.mouse.move(x, y, steps=8)
        self._cursor = (x, y)

    def act(self, action: dict[str, Any]) -> str:
        kind = action.get("action")
        if kind == "goto":
            url = str(action.get("url", ""))
            if not url.startswith(("http://", "https://")):
                url = "https://" + url
            self.page.goto(url, wait_until="domcontentloaded", timeout=30_000)
            return f"opened {self.page.url}"
        if kind in ("click", "double_click"):
            loc = self._el(action.get("ref"))
            self._glide(loc)
            self.page.evaluate("() => window.__apex && window.__apex.press()")
            loc.dblclick(timeout=10_000) if kind == "double_click" else loc.click(timeout=10_000)
            time.sleep(self.slow)
            return "clicked"
        if kind == "type":
            loc = self._el(action.get("ref"))
            if (loc.get_attribute("type") or "").lower() == "password":
                from apex.computer.safety import Blocked
                raise Blocked("that box is a password box; you type passwords yourself")
            self._glide(loc)
            loc.fill("", timeout=10_000)
            loc.press_sequentially(str(action.get("text", "")), delay=25 if self.slow else 0)
            if action.get("submit"):
                loc.press("Enter")
            return "typed"
        if kind == "select":
            loc = self._el(action.get("ref"))
            self._glide(loc)
            loc.select_option(label=str(action.get("text", "")), timeout=10_000)
            return "selected"
        if kind == "key":
            self.page.keyboard.press(str(action.get("key", "Enter")))
            return "pressed"
        if kind == "scroll":
            self.page.mouse.wheel(0, int(action.get("dy", 600)))
            time.sleep(self.slow)
            return "scrolled"
        if kind == "back":
            self.page.go_back(timeout=15_000)
            return "went back"
        if kind == "wait":
            time.sleep(min(float(action.get("seconds", 1)), 10))
            return "waited"
        raise ValueError(f"the browser can't {kind!r}")

    def read(self, url: str) -> tuple[str, str]:
        """Open ``url`` and return (title, text): research mode's reader for pages that need scripts."""
        from apex.tools.research import public_url
        if not public_url(url):
            raise ValueError("not a public web address")
        self.act({"action": "goto", "url": url})
        snap = self.observe()
        return snap.get("title", ""), snap.get("text", "")

    def close(self) -> None:
        try:
            if self._ctx is not None:
                self._ctx.close()
        finally:
            self._pw.stop()

    def __enter__(self) -> Browser:
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def describe(snap: dict[str, Any], max_elements: int = 80) -> str:
    """The page as numbered text for the Executor."""
    lines = [f"URL: {snap.get('url', '')}", f"Title: {snap.get('title', '')}",
             f"Scrolled {snap.get('scroll', 0)} of {snap.get('height', 0)} px", "", "Controls:"]
    for el in snap.get("elements", [])[:max_elements]:
        bits = [el.get("tag", "")]
        if el.get("type"):
            bits.append(el["type"])
        if el.get("role"):
            bits.append(el["role"])
        name = el.get("name") or el.get("label") or el.get("placeholder") or ""
        extra = " (off screen)" if not el.get("inview", True) else ""
        extra += " (disabled)" if el.get("disabled") else ""
        extra += " (checked)" if el.get("checked") else ""
        href = f" -> {el['href']}" if el.get("href") else ""
        lines.append(f"[{el.get('ref')}] {' '.join(bits)} \"{name}\"{href}{extra}")
    if snap.get("outline"):
        lines += ["", "Page outline:"]
        for item in snap["outline"][:40]:
            kind, words = item.get("kind", ""), item.get("text", "")
            lines.append(f"{kind} \"{words}\"" if words else kind)
    lines += ["", "Page text:", str(snap.get("text", ""))[:3000]]
    return "\n".join(lines)


def label_of(snap: dict[str, Any], ref: Any) -> str:
    for el in snap.get("elements", []):
        if str(el.get("ref")) == str(ref):
            return " ".join(x for x in (el.get("name"), el.get("label"), el.get("placeholder"),
                                        el.get("type") if el.get("type") == "password" else "") if x)
    return ""
