"""Visual guide on the shared page: the AI points, the user acts.

A Claude Code window linked to a Browser tab (see ``browser_cdp``) cannot click
in guide mode, but it can *show*: ``point_at`` finds an element of the page and
the app draws a ring and a bubble over it. The user does the click. This module
holds what that needs:

* the **guide** itself (``Guide``): steps, the current one, the element behind
  each (kept in the page, so the ring follows scrolling and layout changes) ;
* what the user does meanwhile (click on the target, elsewhere, navigation, a
  dismissal), kept as events the window can wait for (``wait_for_user``) ;
* the **secret watch**: a password or payment field that gets the focus, or a
  key that shows up in the page text, closes the browser to the AI at once (it
  is paused with a reason) until the user hands it back.

Nothing here writes to the page: elements are only read (box, label), and the
text of the bubble is plain text shown by the app (never HTML).
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from typing import TYPE_CHECKING, Any, Optional

from openjarvis.server.browser_host import BrowserError

if TYPE_CHECKING:  # pragma: no cover
    from openjarvis.server.browser_cdp import CdpPage

MAX_STEPS = 5
MAX_TEXT = 240
MAX_NAME = 120
MAX_SELECTOR = 300
MAX_EVENTS = 20
MAX_WAIT = 90.0
GUIDE_TTL = 300.0  # a forgotten ring goes away after 5 minutes
SHAPES = ("circle", "box", "arrow")
CLICK_MARGIN = 6  # px around the target that still count as "on it"
SECRET_GRACE_SECONDS = 60.0  # after a give-back, the secret watch rests this long
BINDING_PREFIX = "__jg_"

# Resolves the recipes of the steps into elements, keeps them in the page (under a
# symbol, so the ring can follow them) and returns their boxes. Read-only on the
# page, apart from scrolling the first element into view.
RESOLVE_JS = r"""(recipes) => {
  const KEY = Symbol.for('jarvis.guide');
  const vis = (e) => {
    const r = e.getBoundingClientRect(), s = getComputedStyle(e);
    return r.width > 1 && r.height > 1 && s.visibility !== 'hidden' && s.display !== 'none';
  };
  const label = (e) => (e.getAttribute('aria-label') || e.innerText || e.value
    || e.placeholder || e.title || e.alt || '').trim().replace(/\s+/g, ' ');
  const interactive = 'a,button,input,select,textarea,summary,label,[role=button],[role=link],'
    + '[role=tab],[role=menuitem],[role=checkbox],[role=switch],[tabindex]';
  const els = [], boxes = [];
  for (let i = 0; i < recipes.length; i++) {
    const r = recipes[i];
    let el = null, fixed = null;
    if (r.box) {
      // The element the box describes: among those under its centre, the one whose
      // box overlaps it best (a page container behind it would be the wrong one).
      const [x, y, w, h] = r.box;
      const iou = (b) => {
        const ix = Math.max(0, Math.min(x + w, b.right) - Math.max(x, b.left));
        const iy = Math.max(0, Math.min(y + h, b.bottom) - Math.max(y, b.top));
        const inter = ix * iy, union = w * h + b.width * b.height - inter;
        return union > 0 ? inter / union : 0;
      };
      let best = 0;
      for (const e of document.elementsFromPoint(x + w / 2, y + h / 2)) {
        if (e === document.documentElement || e === document.body) continue;
        const score = iou(e.getBoundingClientRect());
        if (score > best) { best = score; el = e; }
      }
      if (best < 0.4) { el = null; fixed = {x, y, w, h}; }
    } else if (r.selector) {
      try { el = document.querySelector(r.selector); }
      catch (e) { return {error: `Step ${i + 1}: that selector is not valid.`}; }
    } else if (r.name) {
      const q = r.name.toLowerCase();
      const all = [...document.querySelectorAll('body *')].filter(
        (e) => vis(e) && label(e).toLowerCase().includes(q));
      const area = (e) => { const b = e.getBoundingClientRect(); return b.width * b.height; };
      all.sort((a, b) => (a.matches(interactive) ? 0 : 1) - (b.matches(interactive) ? 0 : 1)
        || area(a) - area(b));
      el = all[0] || null;
    }
    if (!el && !fixed) return {error: `Step ${i + 1}: nothing on the page matches.`};
    if (el && i === 0) {
      const b = el.getBoundingClientRect();
      if (b.bottom < 0 || b.top > innerHeight || b.right < 0 || b.left > innerWidth) {
        el.scrollIntoView({block: 'center', inline: 'center'});
      }
    }
    els.push(el);
    boxes.push(fixed);
  }
  window[KEY] = {els, fixed: boxes};
  return {count: els.length};
}"""  # noqa: E501

# Box of step i now (the element may have moved, scrolled, or disappeared).
RECT_JS = r"""(i) => {
  const g = window[Symbol.for('jarvis.guide')];
  if (!g) return {gone: true};
  const el = g.els[i];
  if (!el) {
    return g.fixed[i] ? {...g.fixed[i], vw: innerWidth, vh: innerHeight} : {gone: true};
  }
  if (!el.isConnected) return {gone: true};
  const b = el.getBoundingClientRect();
  return {x: b.x, y: b.y, w: b.width, h: b.height, vw: innerWidth, vh: innerHeight};
}"""

# What is under the pointer, in a few words: never a typed value.
DESCRIBE_JS = r"""(x, y) => {
  let e = document.elementFromPoint(x, y);
  if (!e) return '';
  const t = e.closest('a,button,input,select,textarea,summary,label,[role]') || e;
  const tag = t.tagName.toLowerCase();
  // What was typed in a rich editor is in its text: never describe it.
  if (e.isContentEditable || t.isContentEditable) return 'a text area';
  if (t.getAttribute('role') === 'textbox' || t.getAttribute('role') === 'searchbox') {
    return 'a text field';
  }
  if (tag === 'input') {
    const ty = (t.type || 'text').toLowerCase();
    if (ty === 'password') return 'a password field';
    if (['button', 'submit', 'reset', 'checkbox', 'radio'].includes(ty)) {
      return `${ty === 'submit' ? 'button' : ty} "${(t.value || t.ariaLabel || '').slice(0, 60)}"`;
    }
    return 'a text field';
  }
  if (tag === 'textarea') return 'a text area';
  if (tag === 'select') return 'a drop-down list';
  const text = (t.getAttribute('aria-label') || t.innerText || t.title || '')
    .trim().replace(/\s+/g, ' ').slice(0, 60);
  const role = t.getAttribute('role') || (tag === 'a' ? 'link' : tag);
  return text ? `${role} "${text}"` : role;
}"""  # noqa: E501

# Installed in every page of the browser: a password or payment field that gets the
# focus tells the server (the binding), which closes the browser to the AI.
SECRET_FOCUS_JS = r"""(() => {
  const NAME = '%NAME%';
  const secret = (t) => {
    if (!t || t.tagName !== 'INPUT') return false;
    const ty = (t.type || '').toLowerCase(), ac = (t.autocomplete || '').toLowerCase();
    return ty === 'password' || /one-time-code|cc-number|cc-csc|cc-exp|new-password|current-password/.test(ac);
  };
  addEventListener('focusin', (e) => {
    if (secret(e.target)) { try { window[NAME]('secret'); } catch (err) {} }
  }, true);
  if (secret(document.activeElement)) { try { window[NAME]('secret'); } catch (err) {} }
})()"""  # noqa: E501

PAGE_TEXT_JS_FN = r"""() => {
  const out = [];
  const walk = (root) => {
    if (root.innerText) out.push(root.innerText);
    for (const f of root.querySelectorAll('input,textarea')) {
      const ty = (f.type || '').toLowerCase();
      if (ty !== 'password' && ty !== 'hidden' && f.value) out.push(f.value);
    }
    for (const el of root.querySelectorAll('*')) {
      if (el.shadowRoot) {
        out.push(el.shadowRoot.textContent || '');
        walk(el.shadowRoot);
      }
    }
  };
  if (document.body) walk(document.body);
  return out.join('\n').slice(0, 200000);
}"""  # noqa: E501

# Credentials by their shape that the phone relay's list does not know.
EXTRA_SECRETS = (
    re.compile(r"\b[sr]k_(?:live|test)_[A-Za-z0-9]{16,}"),  # Stripe secret keys
    re.compile(r"\bhf_[A-Za-z0-9]{30,}"),  # Hugging Face
)


def has_secret(text: str) -> bool:
    """True if the text shows a credential (an API key, a token, a private key...).

    Only formats that are credentials by their shape: a page that merely talks
    about "api key: <your key>" is not one. Reuses the patterns the phone relay
    already trusts.
    """
    if not text:
        return False
    from openjarvis.security.credential_stripper import CredentialStripper
    from openjarvis.server.phone_bridge import _MORE_SECRETS

    if CredentialStripper().strip(text) != text:
        return True
    if any(pattern.search(text) for pattern, _label in _MORE_SECRETS):
        return True
    return any(pattern.search(text) for pattern in EXTRA_SECRETS)


def _clean_text(value: Any, limit: int, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise BrowserError(f"{what} is required.")
    text = re.sub(r"\s+", " ", value).strip()
    if len(text) > limit:
        raise BrowserError(f"{what} is too long (max {limit} characters).")
    return text


def parse_steps(args: dict[str, Any]) -> list[dict[str, Any]]:
    """The steps of a ``point_at`` call, checked ; a flat call is one step."""
    steps = args.get("steps")
    if steps is None:
        steps = [args]
    if not isinstance(steps, list) or not steps:
        raise BrowserError("Give at least one step.")
    if len(steps) > MAX_STEPS:
        raise BrowserError(f"At most {MAX_STEPS} steps at once.")
    clean: list[dict[str, Any]] = []
    for i, raw in enumerate(steps, 1):
        if not isinstance(raw, dict):
            raise BrowserError(f"Step {i} must be an object.")
        step: dict[str, Any] = {
            "text": _clean_text(raw.get("text"), MAX_TEXT, f"Step {i}: text")
        }
        shape = raw.get("shape", "circle")
        if shape not in SHAPES:
            raise BrowserError(f"Step {i}: shape must be one of {', '.join(SHAPES)}.")
        step["shape"] = shape
        # One target is enough; if several are given the most exact one wins
        # (a box from the snapshot, then a selector, then the name it shows).
        kind = next(
            (k for k in ("box", "selector", "name") if raw.get(k) is not None), None
        )
        if kind is None:
            raise BrowserError(f"Step {i}: give a box, a selector or a name.")
        if kind == "box":
            box = raw["box"]
            ok = (
                isinstance(box, (list, tuple))
                and len(box) == 4
                and all(
                    isinstance(n, (int, float))
                    and not isinstance(n, bool)
                    and n == n
                    and abs(n) < 100_000
                    for n in box
                )
                and box[2] > 0
                and box[3] > 0
            )
            if not ok:
                raise BrowserError(f"Step {i}: box must be [x, y, width, height].")
            step["box"] = [float(n) for n in box]
        elif kind == "selector":
            step["selector"] = _clean_text(
                raw["selector"], MAX_SELECTOR, f"Step {i}: selector"
            )
        else:
            step["name"] = _clean_text(raw["name"], MAX_NAME, f"Step {i}: name")
        clean.append(step)
    return clean


class Guide:
    """The guide of one page: steps, current step, and what the user did."""

    def __init__(self, page: "CdpPage") -> None:
        self.page = page
        self.steps: list[dict[str, Any]] = []
        self.index = 0
        self.rect: Optional[dict[str, float]] = None
        self.version = 0  # bumps at every change the screen must redraw
        self.started = 0.0
        self.pending: list[dict[str, Any]] = []  # events not yet handed to the AI
        self.cond = asyncio.Condition()

    # -- what the screen shows ---------------------------------------------------

    @property
    def active(self) -> bool:
        return bool(self.steps) and self.rect is not None

    def view(self) -> Optional[dict[str, Any]]:
        """The current step as the screen draws it, or None."""
        if not self.active or self.rect is None:
            return None
        step = self.steps[self.index]
        vw, vh = self.rect.get("vw", 0), self.rect.get("vh", 0)
        r = self.rect
        outside = (
            r["x"] + r["w"] < 0 or r["y"] + r["h"] < 0 or r["x"] > vw or r["y"] > vh
        )
        return {
            "index": self.index,
            "total": len(self.steps),
            "text": step["text"],
            "shape": step["shape"],
            "rect": {k: round(float(r[k]), 1) for k in ("x", "y", "w", "h")},
            "offscreen": bool(vw and vh and outside),
        }

    # -- the AI starts, clears, waits --------------------------------------------

    async def start(self, steps: list[dict[str, Any]]) -> str:
        recipes = [
            {k: v for k, v in s.items() if k in ("box", "selector", "name")}
            for s in steps
        ]
        outcome = await self.page.evaluate(RESOLVE_JS, recipes)
        if not isinstance(outcome, dict) or outcome.get("error"):
            raise BrowserError(
                (outcome or {}).get("error", "Could not find that on the page.")
            )
        self.steps = steps
        self.index = 0
        self.started = time.monotonic()
        self.pending.clear()
        self.rect = None
        await self.refresh()
        if self.rect is None:
            self.steps = []
            raise BrowserError("That element is not visible on the page.")
        await self._changed()
        n = len(steps)
        return (
            f"Pointing at {n} step{'s' if n > 1 else ''}. The user does the clicking: "
            "call wait_for_user to learn what they did."
        )

    async def clear(self, reason: str = "") -> None:
        had = bool(self.steps)
        self.steps, self.index, self.rect = [], 0, None
        if had:
            await self._changed()
        if reason:
            await self.record({"kind": reason})

    async def refresh(self) -> bool:
        """Re-read the box of the current step; True if it changed."""
        if not self.steps:
            return False
        try:
            rect = await self.page.evaluate(RECT_JS, self.index)
        except BrowserError:
            return False
        if not isinstance(rect, dict) or rect.get("gone"):
            await self.clear("target_gone")
            return True
        rect = {k: float(v) for k, v in rect.items() if isinstance(v, (int, float))}
        if rect != self.rect:
            self.rect = rect
            await self._changed()
            return True
        return False

    async def _changed(self) -> None:
        async with self.page.cond:
            self.version += 1
            self.page.cond.notify_all()

    # -- what the user does ---------------------------------------------------------

    async def record(self, event: dict[str, Any]) -> None:
        if self.page.browser.paused and event.get("kind") not in ("secret", "paused"):
            return  # the user has the browser: nothing about what they do is kept
        event = {**event, "at": time.time()}
        async with self.cond:
            self.pending.append(event)
            del self.pending[:-MAX_EVENTS]
            self.cond.notify_all()

    async def on_mouse_down(self, x: float, y: float) -> None:
        """Called just before the click reaches the page: who was under it?"""
        try:
            described = await self.page.evaluate(DESCRIBE_JS, x, y)
        except BrowserError:
            described = ""
        element = described if isinstance(described, str) else ""
        if element and has_secret(element):  # a key is the label of what was clicked
            element = "something that shows a secret"
        on_target = False
        if self.active and self.rect is not None:
            r, m = self.rect, CLICK_MARGIN
            on_target = r["x"] - m <= x <= r["x"] + r["w"] + m and (
                r["y"] - m <= y <= r["y"] + r["h"] + m
            )
        if on_target:
            step = self.index + 1
            total = len(self.steps)
            await self.record(
                {
                    "kind": "clicked_target",
                    "step": step,
                    "of": total,
                    "element": element,
                }
            )
            if self.index + 1 >= total:
                await self.clear("done")
            else:
                self.index += 1
                self.rect = None
                await self.refresh()
                await self._changed()
        else:
            await self.record({"kind": "clicked_elsewhere", "element": element})

    async def on_navigated(self, url: str) -> None:
        had = bool(self.steps)
        if had:
            await self.clear()
        await self.record({"kind": "navigated", "url": url})

    def forget_events(self) -> None:
        """Drop what the AI has not read yet (the browser just changed hands)."""
        self.pending.clear()

    async def dismiss(self) -> None:
        """The user closed the bubble."""
        if self.steps:
            await self.clear("dismissed")

    async def skip(self) -> None:
        """The user pressed Next: on to the following step (or done)."""
        if not self.steps:
            return
        if self.index + 1 >= len(self.steps):
            await self.clear("done")
            return
        self.index += 1
        self.rect = None
        await self.refresh()
        await self._changed()
        await self.record(
            {"kind": "skipped", "step": self.index, "of": len(self.steps)}
        )

    async def wait(self, timeout: float) -> list[dict[str, Any]]:
        """Events since the last call (waits up to ``timeout`` s if there are none)."""
        timeout = max(0.0, min(MAX_WAIT, timeout))
        async with self.cond:
            if not self.pending:
                try:
                    await asyncio.wait_for(self.cond.wait(), timeout)
                except asyncio.TimeoutError:
                    pass
            events, self.pending = self.pending[:], []
        return events


def describe_events(
    events: list[dict[str, Any]], url: str = "", title: str = ""
) -> str:
    """The events as one short report for the AI (no typed values, no secrets)."""
    report = _describe(events, url, title)
    if has_secret(report):  # last net: never hand a credential to the AI
        return (
            "Something happened on the page, but the details may show a secret: "
            "take a new browser_snapshot once the browser is yours."
        )
    return report


def _describe(events: list[dict[str, Any]], url: str, title: str) -> str:
    if not events:
        return "Nothing happened yet: the user has not clicked."
    lines: list[str] = []
    for e in events:
        kind = e.get("kind")
        what = e.get("element") or "something"
        if kind == "clicked_target":
            lines.append(
                f"The user clicked the highlighted element ({what}), "
                f"step {e['step']} of {e['of']}."
            )
        elif kind == "clicked_elsewhere":
            lines.append(f"The user clicked something else: {what}.")
        elif kind == "navigated":
            lines.append("The page changed: the highlight was removed.")
        elif kind == "dismissed":
            lines.append("The user closed the highlight.")
        elif kind == "skipped":
            lines.append(f"The user skipped to step {e['step'] + 1} of {e['of']}.")
        elif kind == "done":
            lines.append("All the steps are done.")
        elif kind == "expired":
            lines.append("The highlight expired: nobody used it for a while.")
        elif kind == "target_gone":
            lines.append("The highlighted element disappeared from the page.")
        elif kind == "paused":
            lines.append(
                "The user took the browser back: wait until they give it back."
            )
        elif kind == "secret":
            lines.append(
                "A secret may be showing on the page (a password field or a key), so "
                "the browser is closed to you until the user gives it back."
            )
    if url and not any(e.get("kind") in ("paused", "secret") for e in events):
        lines.append(
            f"The page is now: {url}" + (f' ("{title}")' if title else "") + "."
        )
    return " ".join(lines)


def binding_name(token: str) -> str:
    """The name of the page binding (random per page: a page cannot guess it)."""
    return BINDING_PREFIX + token


def secret_focus_script(name: str) -> str:
    return SECRET_FOCUS_JS.replace("%NAME%", name)


def recipes_json(
    steps: list[dict[str, Any]],
) -> str:  # pragma: no cover - debugging aid
    return json.dumps(steps)
