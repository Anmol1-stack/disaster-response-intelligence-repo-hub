#!/usr/bin/env python3
"""
Browser check of the web UI: Selenium + headless Firefox against the
running app. Successor of reports/session-2026-10-07/scripts/ff_ui.py.

    .venv/bin/python scripts/ui_check.py docs/screenshots/ui [--no-ask]

Prints one PASS / FAIL line per check (SKIP for what --no-ask leaves
out), saves <prefix>-*.png screenshots and exits 1 when a check failed.

--no-ask   never calls the LLM: no question is asked and Explain /
           Suggest refactor are only checked for presence (their click is
           skipped). Code Search, Sourcegraph and "why this result" need no
           LLM and are always checked.

Desktop checks run at a 1440x900 viewport; the phone checks load the app
in a 390x844 iframe (headless Firefox will not make a window narrower
than 500 CSS px, with or without layout.css.devPixelsPerPx) and fail on
any horizontal scroll. The iframe is hosted on a page of the app's own
origin, because the app's CSP (frame-ancestors 'self') refuses every
other parent, about:blank included.

Security: the page must send its Content-Security-Policy, and every
pinned CDN library must have loaded (a wrong integrity hash or a CSP
violation blocks it, and the console check fails on the violation).

Console: WebDriver BiDi collects console messages and uncaught errors from
the first page load on (falls back to a logger injected after each load).

Environment: BASE_URL (default http://localhost:8080), FIREFOX_BIN,
GECKODRIVER, SOURCEGRAPH_WAIT (seconds, default 60).
"""

import argparse
import json
import os
import shutil
import sys
import time
import urllib.request

from selenium import webdriver
from selenium.common.exceptions import WebDriverException
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.firefox.options import Options
from selenium.webdriver.firefox.service import Service
from selenium.webdriver.support.ui import Select


BASE_URL = os.environ.get("BASE_URL", "http://localhost:8080").rstrip("/")
ACCESS_TOKEN = os.environ.get("HUB_ACCESS_TOKEN", "")   # the server's token for the LLM endpoints; never printed
FIREFOX_BIN = os.environ.get("FIREFOX_BIN", "/snap/firefox/current/usr/lib/firefox/firefox")
GECKODRIVER = os.environ.get("GECKODRIVER", shutil.which("geckodriver") or "/snap/bin/geckodriver")

# sourcegraph.com is sometimes slow or throttled: results OR an in-panel warning must show within this
SOURCEGRAPH_WAIT = float(os.environ.get("SOURCEGRAPH_WAIT", "60"))

DESKTOP = (1440, 900)
PHONE = (390, 844)

SEARCH_QUERY = "where is the map pin logic"
# Sourcegraph is an exact search: a symbol name, so the panel has something to find
SOURCEGRAPH_QUERY = "PostPolicy"
# Off topic on purpose: the hub refuses it with its closest code and NO LLM call, which gives
# the result-card checks (links, buttons, why panel, Impact) real cards without spending tokens
OFF_TOPIC_QUESTION = "How do I bake a chocolate cake?"
ASK_QUESTION = "How does the UpdateUsecase work?"

# Injected when BiDi is unavailable (misses errors raised before it is installed)
LOGGER_JS = """
if (!window.__logs) {
    window.__logs = [];
    for (const level of ['warn', 'error']) {
        const original = console[level];
        console[level] = (...args) => { window.__logs.push(level + ': ' + args.map(String).join(' ')); original(...args); };
    }
    window.addEventListener('error', e => window.__logs.push('pageerror: ' + e.message));
    window.addEventListener('unhandledrejection', e => window.__logs.push('pageerror: unhandled rejection ' + e.reason));
}
"""

NO_HSCROLL_JS = """
const d = document.documentElement;
return {scroll: d.scrollWidth, client: d.clientWidth, inner: window.innerWidth, body: document.body.scrollWidth};
"""

# WebDriver scripts run in a sandbox that sees window properties but not the
# page's top-level const / let bindings (chunkRegistry). This runs a function
# of one element inside the page itself and hands its JSON result back
# through a DOM attribute, which both sides can read. The page's CSP only
# runs inline scripts carrying its nonce, so the injected one copies it.
PAGE_EVAL_JS = """
const [source, target] = arguments;
if (target) target.setAttribute('data-ui-check-target', '');
const script = document.createElement('script');
const nonced = document.querySelector('script[nonce]');
if (nonced && nonced.nonce) script.setAttribute('nonce', nonced.nonce);
script.textContent = `try {
    document.documentElement.dataset.uiCheck = JSON.stringify((${source})(document.querySelector('[data-ui-check-target]')));
} catch (error) {
    document.documentElement.dataset.uiCheck = JSON.stringify({ui_check_error: String(error)});
}`;
document.head.appendChild(script);
script.remove();
if (target) target.removeAttribute('data-ui-check-target');
const value = document.documentElement.dataset.uiCheck;
delete document.documentElement.dataset.uiCheck;
return value;
"""


def fetch_json(path):
    with urllib.request.urlopen(BASE_URL + path, timeout=30) as response:
        return json.load(response)


def fetch_headers(path):
    with urllib.request.urlopen(BASE_URL + path, timeout=30) as response:
        return response.headers


# Every pinned CDN library, as the page sees it: a script blocked by its
# integrity hash or by the CSP leaves its global undefined, a blocked
# stylesheet leaves link.sheet null and the icons without their font
CDN_LIBRARIES_JS = """() => {
    const icon = document.querySelector('.ph');
    return {
        marked: typeof marked !== 'undefined' && typeof marked.parse === 'function',
        DOMPurify: typeof DOMPurify !== 'undefined' && typeof DOMPurify.sanitize === 'function',
        mermaid: typeof mermaid !== 'undefined' && typeof mermaid.render === 'function',
        hljs: typeof hljs !== 'undefined' && typeof hljs.highlightElement === 'function',
        phosphorSheets: Array.from(document.querySelectorAll('link[href*="@phosphor-icons/web@"]')).map(link => Boolean(link.sheet)),
        phosphorFont: icon ? getComputedStyle(icon).fontFamily : '',
        integrity: Array.from(document.querySelectorAll('script[src^="https://"], link[rel=stylesheet][href^="https://cdn"]'))
            .every(el => /^sha384-/.test(el.getAttribute('integrity') || '')),
    };
}"""


def wait_for(predicate, timeout, interval=0.25):
    """The first truthy value of predicate() within `timeout` seconds, else None."""

    deadline = time.monotonic() + timeout

    while True:

        try:
            value = predicate()
        except WebDriverException:
            value = None

        if value:
            return value

        if time.monotonic() >= deadline:
            return None

        time.sleep(interval)


class UI:
    """The browser plus the PASS / FAIL bookkeeping, screenshots and console log."""

    def __init__(self, prefix):
        self.prefix = prefix
        self.failed = []
        self.logs = []
        self.bidi = False

        options = Options()
        options.add_argument("-headless")
        options.binary_location = FIREFOX_BIN
        options.enable_bidi = True
        self.drv = webdriver.Firefox(options=options, service=Service(GECKODRIVER))

        try:
            self.drv.script.add_console_message_handler(
                lambda entry: self.logs.append(f"console.{entry.level}: {entry.text}"))
            self.drv.script.add_javascript_error_handler(
                lambda entry: self.logs.append(f"pageerror: {entry.text}"))
            self.bidi = True
        except Exception as error:  # older driver / no BiDi: injected logger instead
            print(f"INFO BiDi console capture unavailable ({error}); using an injected logger")

    # ---- bookkeeping ---------------------------------------------------

    def check(self, name, condition, detail=""):
        status = "PASS" if condition else "FAIL"
        print(f"{status} {name}" + (f" | {detail}" if detail else ""), flush=True)
        if not condition:
            self.failed.append(name)
        return bool(condition)

    @staticmethod
    def skip(name, reason):
        print(f"SKIP {name} | {reason}", flush=True)

    def shot(self, name, element=None):
        path = f"{self.prefix}-{name}.png"
        if element is not None:
            element.screenshot(path)
        else:
            self.drv.save_screenshot(path)
        print(f"INFO screenshot {path}", flush=True)

    # ---- page helpers --------------------------------------------------

    def open(self, url):
        self.drv.get(url)
        self.install_logger()

    def install_logger(self):
        if not self.bidi:
            self.drv.execute_script(LOGGER_JS)

    def page_logs(self):
        if self.bidi:
            return list(self.logs)
        try:
            return self.drv.execute_script("return window.__logs || []")
        except WebDriverException:
            return []

    def js(self, script, *args):
        return self.drv.execute_script(script, *args)

    def page_eval(self, function_source, element=None):
        """JSON result of `function_source` (a JS function of `element`) run in the page's own scope."""

        value = self.js(PAGE_EVAL_JS, function_source, element)
        return json.loads(value) if value else None

    def find(self, selector, root=None):
        return (root or self.drv).find_elements(By.CSS_SELECTOR, selector)

    def one(self, selector, root=None):
        return (root or self.drv).find_element(By.CSS_SELECTOR, selector)

    def text(self, element_id):
        return self.drv.find_element(By.ID, element_id).text

    def tab(self, name):
        self.one(f".tab-btn[data-tab={name}]").click()
        time.sleep(0.5)

    def scroll_to(self, element, block="start"):
        self.js("arguments[0].scrollIntoView({block: arguments[1]})", element, block)
        time.sleep(0.4)

    def set_viewport(self, width, height):
        """Resize the window so the page viewport is exactly width x height."""

        self.drv.set_window_size(width, height)
        inner = self.js("return [window.innerWidth, window.innerHeight]")
        self.drv.set_window_size(width + (width - inner[0]), height + (height - inner[1]))
        return self.js("return [window.innerWidth, window.innerHeight]")

    def stats_loaded(self):
        # the sidebar status box left the page on 2026-10-27: read the script's own state
        return bool(self.js("return !!(window.drihStats && window.drihStats.chunks > 0)"))


# ============================================================
# Desktop (1440x900)
# ============================================================

def check_security(ui):
    headers = fetch_headers("/")
    csp = headers.get("Content-Security-Policy", "")
    ui.check("page sends its CSP (script nonce, no inline handlers, frame-ancestors 'self'), nosniff and no-referrer",
             "script-src 'self' 'nonce-" in csp and "'unsafe-inline'" not in csp.split("script-src", 1)[1].split(";", 1)[0]
             and "frame-ancestors 'self'" in csp and headers.get("X-Content-Type-Options") == "nosniff"
             and headers.get("Referrer-Policy") == "no-referrer",
             csp[:110] + ("…" if len(csp) > 110 else ""))

    libraries = ui.page_eval(CDN_LIBRARIES_JS) or {}
    loaded = [name for name in ("marked", "DOMPurify", "mermaid", "hljs") if libraries.get(name)]
    sheets = libraries.get("phosphorSheets") or []
    ui.check("pinned CDN libraries loaded through their integrity checks (marked, DOMPurify, mermaid, highlight.js, Phosphor)",
             len(loaded) == 4 and sheets == [True, True] and "Phosphor" in (libraries.get("phosphorFont") or "")
             and libraries.get("integrity") is True,
             f"scripts {', '.join(loaded) or '-'} | phosphor sheets {sheets} font {libraries.get('phosphorFont')!r}"
             f" | all sha384: {libraries.get('integrity')}")


def check_repo_picker(ui, stats):
    """
    The repository picker (2026-10-29). Off (the default, UI_REPO_PICKER
    unset): the sidebar control stays hidden and the page is Ushahidi-only
    as before. On: it lists the visible repositories, and picking another one
    redraws the sample questions, the catalog count and the Repository tab,
    then switching back restores the Ushahidi cards.
    """
    picker = ui.one("#repoPicker")
    hidden = ui.js("return arguments[0].classList.contains('hidden')", picker)
    if not stats.get("repo_picker"):
        ui.check("repository picker hidden (UI_REPO_PICKER off): the page is Ushahidi-only", hidden)
        return
    ui.check("repository picker shown (UI_REPO_PICKER on)", not hidden)
    select = ui.one("#repoSelect")
    options = ui.js("return Array.from(arguments[0].options).map(o => o.value)", select)
    default = stats.get("default_repo") or "ushahidi"
    other = next((o for o in options if o != default), None)
    ui.check("picker offers more than one code base", len(options) >= 2 and bool(other), ", ".join(options))
    if not other:
        return
    try:
        indexed = [r["name"] for r in fetch_json("/api/repos").get("repos", []) if not r.get("hidden") and (r.get("chunks") or 0) > 0]
    except Exception:  # an older server: no /api/repos
        indexed = options
    ui.check("picker lists every indexed code base", sorted(options) == sorted(indexed), f"{options} vs indexed {indexed}")
    first_card = lambda: ui.js("const c = document.querySelector('#questionGrid .qcard'); return c ? c.dataset.question : ''")  # noqa: E731
    before = first_card()
    previous = before
    for other in [o for o in options if o != default]:     # every other code base, one after another
        ui.tab("home")
        ui.js("arguments[0].value = arguments[1]; arguments[0].dispatchEvent(new Event('change'))", select, other)
        changed = wait_for(lambda: first_card() not in (previous, "") and first_card(), 15)
        ui.check(f"picking {other} redraws the sample questions", bool(changed), f"first card: {changed!r}")
        previous = changed or previous
        ui.check(f"hero names the picked code base ({other})", default.split("_")[0] not in (ui.text("chatHeader") or "").lower(),
                 ui.text("chatHeader"))
        ui.tab("catalog")
        count = wait_for(lambda: (ui.text("navCatalogCount") or "–") not in ("–", "0", "") and ui.text("navCatalogCount"), 30)
        ui.check(f"catalog reloaded for {other}", bool(count), f"{count} endpoints")
        ui.tab("github")
        time.sleep(0.5)
        ui.check(f"Repository tab describes {other}", default not in (ui.text("repoTab") or "").lower(), (ui.text("repoTab") or "")[:80])
        ui.shot(f"repo-{other}")
        ui.tab("questions")
        ui.check(f"Test Dataset tab lists {other}'s benchmark", bool(wait_for(lambda: ui.find("#datasetTab .dataset-list li"), 15)))
    ui.tab("home")
    ui.js("arguments[0].value = arguments[1]; arguments[0].dispatchEvent(new Event('change'))", select, default)
    restored = wait_for(lambda: first_card() == before, 15)
    ui.check("switching back restores the Ushahidi cards", bool(restored))


def check_home(ui, stats):
    loaded = wait_for(ui.stats_loaded, 40)
    ui.check("stats loaded", loaded, f"{ui.js('return window.drihStats && window.drihStats.chunks')} chunks")
    ui.check("no sidebar status box, no input hints under the Ask bar, no Insights tab",
             not ui.find("#statusPanel, .input-hint, .tab-btn[data-tab=insights], #insights"))
    check_security(ui)
    ui.check("6 question cards", len(ui.find(".qcard")) == 6)

    ui.check("hero shows only the title (no badge, description, repository chips or number tiles)",
             not ui.find("#chatHeader .eyebrow, #chatHeader p, #heroRepos, #statStrip"))

    ui.check("no repository dropdowns: Ask and Code Search always search Ushahidi",
             not ui.find("#askRepo, #codeSearchRepo, #statRepos"))

    select = Select(ui.drv.find_element(By.ID, "askModel"))
    values = [option.get_attribute("value") for option in select.options]
    labels = [option.text for option in select.options]
    ui.check("model select lists the /api/stats models",
             values[:1] == [""] and values[1:] == list(stats.get("models") or []) and len(values) >= 2,
             " | ".join(labels))

    ui.shot("home")

    # theme toggle (remembered per browser)
    ui.one("#themeToggle").click()
    time.sleep(0.6)
    ui.check("light theme applied", ui.js("return document.documentElement.getAttribute('data-theme')") == "light")
    ui.shot("home-light")
    ui.one("#themeToggle").click()
    time.sleep(0.4)
    ui.check("dark theme restored", ui.js("return document.documentElement.getAttribute('data-theme')") is None)

    # keyboard: "/" focuses the question box
    ui.one("body").send_keys("/")
    time.sleep(0.2)
    ui.check("'/' focuses the search box", ui.drv.switch_to.active_element.get_attribute("id") == "searchInput")


def sourcegraph_outcome(ui):
    """'results' / 'warning' / 'no match' once the panel has an answer, else None."""

    if "Asking Sourcegraph" in ui.text("sourcegraphMeta"):
        return None
    if ui.find("#sourcegraphResults .source-item"):
        return "results"
    if ui.find("#sourcegraphResults .warning-card"):
        return "warning"
    if any("No Sourcegraph match" in el.text for el in ui.find("#sourcegraphResults .empty-state")):
        return "no match"
    return None


def check_code_search(ui, stats, ask):
    """The Code Search tab: Sourcegraph only since 2026-10-27 (the local-index column left the page)."""

    ui.tab("codesearch")
    ui.check("Code Search has no local-index column (Sourcegraph only)",
             not ui.find("#localSearchColumn, #codeSearchResults, #codeSearchMeta") and ui.find("#sourcegraphPanel"))
    box = ui.drv.find_element(By.ID, "codeSearchInput")
    box.send_keys(SOURCEGRAPH_QUERY)
    started = time.monotonic()
    box.send_keys(Keys.ENTER)
    first = ui.one("#sourcegraphPanel")
    why_panel = None

    # ---- Sourcegraph: results OR an in-panel warning within SOURCEGRAPH_WAIT --
    remaining = max(1.0, SOURCEGRAPH_WAIT - (time.monotonic() - started))
    outcome = wait_for(lambda: sourcegraph_outcome(ui), remaining, interval=0.5)
    waited = time.monotonic() - started

    if why_panel is not None:
        # Taken after the Sourcegraph panel settled, so the screenshot never
        # shows a half-rendered card on the right (seen on 2026-10-22)
        ui.scroll_to(why_panel, "center")
        ui.shot("why")
    detail = ui.text("sourcegraphMeta").replace("\n", " ")[:120]
    if outcome == "warning":
        detail = ui.one("#sourcegraphResults .warning-card").text.replace("\n", " ")[:160]
    ui.check(f"Sourcegraph panel answered within {SOURCEGRAPH_WAIT:.0f} s ({outcome or 'no answer'})", outcome,
             f"{waited:.1f} s | {detail}")

    panel = ui.one("#sourcegraphPanel")
    if outcome == "results":
        query = ui.one("#sourcegraphQuery .sg-query-text").text
        ui.check("formulated Sourcegraph query shown", query.startswith("repo:"), query[:110])
        sg_link = ui.one("#sourcegraphResults .source-item .source-link").get_attribute("href")
        rev = (stats.get("sourcegraph") or {}).get("rev", "")[:12]
        ui.check("Sourcegraph deep link pinned to the indexed commit",
                 sg_link.startswith((stats.get("sourcegraph") or {}).get("url", "https://sourcegraph.com")) and rev and f"@{rev}" in sg_link,
                 sg_link)
        attempts = ui.find("#sourcegraphQuery .sg-attempts summary")
        if attempts:
            attempts[0].click()
        sg_items = ui.find("#sourcegraphResults .source-item")
        ui.one("summary", sg_items[0]).click()
        time.sleep(0.4)
    ui.scroll_to(panel)
    ui.shot("sourcegraph")

    ui.scroll_to(ui.one("#codesearch .page-head"))
    ui.shot("codesearch")
    ui.check("Code Search panel spans the page (single column)",
             ui.js("const p = document.getElementById('sourcegraphPanel').getBoundingClientRect(); "
                   "const c = document.querySelector('#codesearch .page-container').getBoundingClientRect(); "
                   "return p.width > c.width * 0.8"))

    # ---- light theme on the new components --------------------------------
    ui.one("#themeToggle").click()
    time.sleep(0.6)
    ui.check("light theme applied on Code Search", ui.js("return document.documentElement.getAttribute('data-theme')") == "light")
    ui.scroll_to(first)
    ui.shot("codesearch-light")
    ui.one("#themeToggle").click()
    time.sleep(0.4)

    # ---- the Sourcegraph switch is remembered in this browser -------------
    switch = ui.one("#sourcegraphPanel .switch")
    switch.click()
    time.sleep(0.4)
    stored = ui.js("return localStorage.getItem('drih-sourcegraph')")
    off_text = ui.text("sourcegraphResults")
    ui.check("Sourcegraph switch off: panel dimmed, off message shown, remembered",
             stored == "off" and "disabled" in panel.get_attribute("class") and "Sourcegraph is off" in off_text,
             f"localStorage={stored!r}")
    switch.click()
    time.sleep(0.4)
    ui.check("Sourcegraph switch back on", ui.js("return localStorage.getItem('drih-sourcegraph')") == "on"
             and "disabled" not in panel.get_attribute("class"))

    # ---- second repository: still indexed and served by the API ------------
    # The web UI searches Ushahidi only since 2026-10-25; the multi-repository
    # index (course topic 5) stays reachable through the API and the CLI.
    self_repo = (stats.get("repos") or {}).get("self")
    if not self_repo:
        ui.check("repository 'self' is indexed", False, "missing from /api/stats")
        return
    data = fetch_json("/api/search?q=hybrid+scoring+weights&k=3&repo=self")
    results = data.get("results", []) if isinstance(data, dict) else data
    ui.check("API still searches the second repository ('self') on request",
             bool(results) and all(r.get("repo") == "self" for r in results),
             f"{len(results)} results, first {results[0].get('file') if results else '-'}")


def check_catalog(ui):
    """API Catalog tab: endpoints from the route files, filters, handler links (no LLM)."""

    ui.tab("catalog")
    loaded = wait_for(lambda: len(ui.find("#catalogList .catalog-row")) >= 150, 30)
    rows = ui.find("#catalogList .catalog-row")
    ui.check("API catalog lists the route-file endpoints", loaded, f"{len(rows)} rows | {ui.text('catalogMeta')[:120]}")
    links = [a.get_attribute("href") for a in ui.find("#catalogList .catalog-row .source-link")]
    ui.check("catalog rows link to handler code and route lines on GitHub",
             bool(links) and all(str(h).startswith("https://github.com/ushahidi/platform/blob/") for h in links[:40]),
             links[0] if links else "-")
    box = ui.drv.find_element(By.ID, "catalogFilter")
    box.send_keys("auth:api")
    time.sleep(0.3)
    filtered = ui.find("#catalogList .catalog-row")
    ui.check("catalog filter narrows the list (auth:api)", 0 < len(filtered) < len(rows), f"{len(filtered)} of {len(rows)}")
    box.clear()
    box.send_keys(" ")
    Select(ui.drv.find_element(By.ID, "catalogVersion")).select_by_value("v5")
    time.sleep(0.3)
    v5 = [r.text for r in ui.find("#catalogList .catalog-path")]
    ui.check("catalog version filter keeps only /v5 paths", bool(v5) and all(p.startswith("/v5") for p in v5), f"{len(v5)} rows")
    Select(ui.drv.find_element(By.ID, "catalogVersion")).select_by_value("")
    ui.shot("catalog")


def check_evidence_cards(ui, stats, ask):
    """
    The result cards of an Ask reply: an off-topic question is refused with its closest code and no
    LLM call, so the cards (highlighting, GitHub link, buttons, why panel, summary, Impact) can be
    checked without tokens. The abstain card itself is checked too.
    """

    repos = stats.get("repos") or {}
    ushahidi = repos.get("ushahidi", {})
    ui.tab("home")
    box = ui.drv.find_element(By.ID, "searchInput")
    box.send_keys(OFF_TOPIC_QUESTION)
    box.send_keys(Keys.ENTER)
    items = wait_for(lambda: ui.find("#chatMessages .answer-stack .source-item"), 40) or []
    # With GENERAL_ANSWERS on, the model is asked once whether the question is in scope (one short call,
    # cached afterwards): the cake question is refused as out of scope. Without a working key the plain
    # "Not enough evidence" refusal shows instead; both count.
    abstain = ui.find("#chatMessages .abstain-card")
    # textContent: Selenium's .text is empty for a card scrolled out of the visible pane
    card_text = " ".join(ui.js("return arguments[0].textContent", abstain[0]).split()) if abstain else ""
    ui.check("off-topic question is refused (out of scope, or not enough evidence without a key)",
             bool(abstain) and ("Out of scope" in card_text or "Not enough evidence" in card_text) and bool(ui.find("#chatMessages .meta-chip.evidence.bad")),
             card_text[:120] if abstain else "no abstain card")
    ui.check("the refusal still lists the closest code", len(items) >= 3, f"{len(items)} cards")
    if not items:
        return

    first = items[0]
    ui.js("arguments[0].open = true", first)
    time.sleep(0.5)
    ui.check("code is syntax-highlighted",
             ui.find(".source-code .hljs-keyword, .source-code .hljs-variable, .source-code .hljs-title", first))
    ui.check("result cards show the index-time summary", bool(ui.find(".source-summary", first)))

    href = ui.one(".source-link", first).get_attribute("href")
    commit = ushahidi.get("commit") or stats.get("ushahidi_commit", "")
    base = (ushahidi.get("url") or "https://github.com/ushahidi/platform").rstrip("/")
    ui.check("GitHub link pinned to the indexed commit with a line anchor",
             commit and href.startswith(f"{base}/blob/{commit}/") and "#L" in href, href)

    buttons = {b.get_attribute("data-action"): b for b in ui.find(".source-actions button", first)}
    ui.check("Explain, Suggest refactor, Impact and Why buttons present and enabled",
             set(buttons) == {"explain", "refactor", "impact", "why"} and all(b.is_displayed() and b.is_enabled() for b in buttons.values()),
             ", ".join(b.text for b in buttons.values()))

    # What a click would send, without sending it (no LLM)
    probe = ui.page_eval("item => ({body: chunkRequestBody(chunkRegistry.get(item.dataset.key), currentModel()),"
                         " why: chunkRegistry.get(item.dataset.key).why || null})", first) or {}
    body = probe.get("body") or {}
    ui.check("Explain / Refactor would POST the chunk id of the result", body.get("chunk_id"), json.dumps(probe.get("body", probe)))
    if not ask:
        ui.skip("click Explain / Suggest refactor", "--no-ask: the click calls the LLM (checked in ask mode on the answer's evidence)")

    if "why" in buttons:
        ui.js("arguments[0].click()", buttons["why"])
        time.sleep(0.5)
        rows = ui.find(".why-panel .why-row", first)
        fills = ui.js("""
            return Array.from(arguments[0].querySelectorAll('.why-fill')).map(fill =>
                fill.getBoundingClientRect().width / fill.parentElement.getBoundingClientRect().width);""", first)
        why = probe.get("why") or {}
        similarity = float(why.get("similarity") or 0)
        ui.check("why toggle opens a panel with 6 bars", len(rows) == 6 and len(fills) == 6 and fills[0] > 0,
                 " | ".join(r.text.replace("\n", " ") for r in rows[:3]))
        # Each bar on its own scale (script.js WHY_SCALE): similarity 0..1, names 0..3, words 0..5, implementation 0..1
        expected = [
            similarity,
            float(why.get("exact_identifier_score") or 0) / 3,
            len(why.get("identifier_matches") or []) / 5,
            len(why.get("code_matches") or []) / 5,
            len(why.get("structural_matches") or []) / 5,
            float(why.get("implementation_score") or 0),
        ]
        expected = [max(0.0, min(1.0, value)) for value in expected]
        ui.check("why bars are scaled per component (each term on its own scale, not a share of the score)",
                 len(fills) == 6 and all(abs(f - e) < 0.02 for f, e in zip(fills, expected, strict=True)),
                 "bars " + ", ".join(f"{f:.0%}" for f in fills) + " | expected " + ", ".join(f"{e:.0%}" for e in expected))
        ranks = ui.one(".why-panel .why-ranks", first).text.replace("\n", " ")
        ui.check("why panel shows semantic / hybrid / final ranks",
                 all(word in ranks for word in ("semantic #", "hybrid #", "final #")) and "not reranked by the LLM" in ranks, ranks)
        ui.scroll_to(ui.one(".why-panel", first), "center")
        ui.shot("why")

    ui.js("arguments[0].click()", buttons["impact"])
    panel = wait_for(lambda: ui.find(".impact-result", first), 30)
    # textContent, not .text: Selenium's .text is empty for parts scrolled out of the message pane
    text = ui.js("return arguments[0].textContent", panel[0]) if panel else ""
    ui.check("Impact panel shows risk, callers, endpoints, tests and file history",
             bool(panel) and "risk" in text and "Callers" in text and "File history" in text and "Tests" in text,
             " | ".join(line for line in text.splitlines()[:3]))
    ui.scroll_to(first, "center")
    ui.shot("impact")
    # a fresh conversation for whatever asks next (the ask-mode question must not become a follow-up)
    ui.one("#newChatBtn").click()
    time.sleep(0.3)


def check_concepts(ui):
    """Concept Map tab: concepts open into briefings, sub-concepts open the same way, the filter narrows (no LLM)."""

    ui.tab("concepts")
    cards = wait_for(lambda: ui.find("#conceptMap > .concept-card"), 30) or []
    ui.check("Concept Map lists the top-level concepts", len(cards) >= 8, f"{len(cards)} concepts | {ui.text('conceptMeta')[:80]}")
    if not cards:
        return
    ui.js("arguments[0].click()", ui.one(":scope > .concept-head", cards[0]))
    body = wait_for(lambda: [b for b in ui.find(":scope > .concept-body .concept-section", cards[0])], 30) or []
    headings = [h.text for h in ui.find(":scope > .concept-body .concept-section > h4", cards[0])]
    ui.check("a concept opens into its briefing sections", len(body) >= 2, " | ".join(headings)[:120])
    ui.check("the briefing has 'What it is' and 'Start reading here'",
             any("WHAT IT IS" in h.upper() for h in headings) and any("START READING" in h.upper() for h in headings), " | ".join(headings)[:120])
    subs = ui.find(":scope > .concept-body .concept-card", cards[0])
    ui.check("sub-concepts appear inside the opened concept", len(subs) >= 2, f"{len(subs)} sub-concepts")
    if subs:
        ui.js("arguments[0].click()", ui.one(":scope > .concept-head", subs[0]))
        opened = wait_for(lambda: ui.find(":scope > .concept-body .concept-section", subs[0]), 30)
        ui.check("a sub-concept opens the same way", bool(opened))
    ui.shot("concepts")
    box = ui.drv.find_element(By.ID, "conceptFilter")
    box.send_keys("sms")
    time.sleep(0.3)
    visible = [c for c in ui.find("#conceptMap > .concept-card") if "hidden" not in c.get_attribute("class")]
    ui.check("the concept filter narrows the list", 0 < len(visible) < len(cards), f"{len(visible)} of {len(cards)}")
    box.clear()
    box.send_keys(" ")
    box.clear()


def click_svg(ui, element):
    """SVG nodes have no .click(): dispatch the event the page listens for."""

    ui.js("arguments[0].dispatchEvent(new MouseEvent('click', {bubbles: true}))", element)


def check_scenarios(ui):
    """Scenarios tab: stories load, steps open the code, Next moves, V3 vs V5 compare, Impact from a step (no LLM)."""

    ui.tab("scenarios")
    cards = wait_for(lambda: ui.find("#scenarioPicker .scenario-card"), 30) or []
    ui.check("Scenarios lists the stories", len(cards) >= 4, f"{len(cards)} stories")
    step = wait_for(lambda: ui.find("#scenarioPlayer .scenario-step"), 30)
    number = ui.js("return (document.querySelector('#scenarioPlayer .scenario-num') || {}).textContent || ''")
    links = [a.get_attribute("href") for a in ui.find("#scenarioPlayer .scenario-step a.source-link")]
    ui.check("the first story opens on step 1 with a link to its exact lines", bool(step) and number.startswith("Step 1 of")
             and any("#L" in str(h) for h in links), f"{number} | {links[0] if links else '-'}")
    time.sleep(0.6)   # the step card fades in
    ui.shot("scenarios")
    ui.js("arguments[0].click()", ui.one('#scenarioPlayer [data-action="scenario-next"]'))
    time.sleep(0.4)
    number = ui.js("return document.querySelector('#scenarioPlayer .scenario-num').textContent")
    ui.check("Next moves to step 2", number.startswith("Step 2 of"), number)
    web = [c for c in ui.find("#scenarioPicker .scenario-card") if c.get_attribute("data-id") == "web-report"]
    if not ui.check("the web-report story is listed", bool(web)):
        return
    ui.js("arguments[0].click()", web[0])
    route = wait_for(lambda: ui.find("#scenarioPlayer .scenario-route .http-method"), 30)
    ui.check("an entry step shows its route and middleware", bool(route))
    ui.js("arguments[0].click()", ui.one('#scenarioPlayer [data-action="scenario-compare"]'))
    rows = wait_for(lambda: ui.find("#scenarioPlayer .compare-table tbody tr"), 10) or []
    activity = ui.find("#scenarioPlayer .activity-card")
    ui.check("the web report compares the V3 and V5 code side by side", len(rows) >= 5 and len(activity) >= 2,
             f"{len(rows)} rows, {len(activity)} activity cards")
    ui.shot("scenarios-compare")
    ui.js("arguments[0].click()", ui.one('#scenarioPlayer [data-action="scenario-version"][data-index="0"]'))
    impact = wait_for(lambda: ui.find('#scenarioPlayer [data-action="scenario-impact"]'), 10)
    if impact:
        ui.js("arguments[0].click()", impact[0])
        ui.check("Impact opens from a scenario step", bool(wait_for(lambda: ui.find("#scenarioPlayer .impact-result"), 30)))


def check_catalog_example(ui):
    """API Catalog: the Example request panel for POST /v5/posts (a body from Ushahidi's tests, rules, cURL, outcomes)."""

    ui.tab("catalog")
    wait_for(lambda: len(ui.find("#catalogList .catalog-row")) >= 150, 30)
    box = ui.drv.find_element(By.ID, "catalogFilter")
    box.clear()
    box.send_keys("postcontroller store")
    time.sleep(0.4)
    row = next((r for r in ui.find("#catalogList .catalog-row") if r.get_attribute("data-key").startswith("POST /v5/posts ")), None)
    if not ui.check("POST /v5/posts is in the catalog", row is not None):
        return
    ui.js("arguments[0].click()", ui.one('[data-action="catalog-example"]', row))
    result = wait_for(lambda: ui.find(".example-result", row), 30)
    text = ui.js("return arguments[0].textContent", result[0]) if result else ""
    ui.check("Example request shows a real body from Ushahidi's own tests", "Ushahidi's own tests" in text and '"title"' in text, text[:90].strip())
    ui.scroll_to(row)
    ui.shot("catalog-example", row)
    ui.js("arguments[0].click()", ui.one('[data-action="example-tab"][data-pane="rules"]', row))
    rules = ui.find(".rules-table tbody tr", row)
    ui.check("the Rules tab lists PostRequest's fields with their allowed values", len(rules) >= 8
             and "archived" in ui.js("return arguments[0].textContent", row), f"{len(rules)} fields")
    ui.shot("catalog-example-rules", row)
    ui.js("arguments[0].click()", ui.one('[data-action="example-tab"][data-pane="curl"]', row))
    curl = ui.js("return arguments[0].querySelector('[data-pane=curl] code').textContent", row)
    ui.check("the cURL tab has a ready command for /api/v5/posts", curl.startswith("curl -X POST") and "/api/v5/posts" in curl, curl[:70])
    ui.js("arguments[0].click()", ui.one('[data-action="example-tab"][data-pane="response"]', row))
    outcomes = ui.find(".outcome-list li", row)
    ui.check("What comes back lists the status codes the tests expect", len(outcomes) >= 2, f"{len(outcomes)} outcomes")
    box.clear()
    box.send_keys(" ")


def check_hidden_features(ui, hidden):
    """Features the server hides (UI_HIDDEN_FEATURES) show neither a tab nor a page; the Concept Map opens on Connections."""

    for feature in ("investigate", "scenarios"):
        shown = ui.js("const b = document.querySelector(arguments[0]); return b && getComputedStyle(b).display !== 'none'", f'.tab-btn[data-tab="{feature}"]')
        ui.check(f"{feature} tab {'hidden' if feature in hidden else 'shown'} as configured", bool(shown) == (feature not in hidden))
    ui.tab("concepts")
    read_shown = ui.js("const e = document.getElementById('conceptReadView'); return getComputedStyle(e).display !== 'none'")
    switch_shown = ui.js("const e = document.querySelector('#concepts .view-switch'); return e && getComputedStyle(e).display !== 'none'")
    expect = "concept-explanations" not in hidden
    ui.check(f"Concept Map explanations {'hidden' if not expect else 'shown'} as configured", read_shown == expect and bool(switch_shown) == expect)
    if not expect:
        concepts = wait_for(lambda: ui.find("#codeMapCanvas .cm-concept"), 30) or []
        ui.check("Concept Map opens straight on Connections", len(concepts) >= 8, f"{len(concepts)} concepts")
    ui.tab("home")


def check_code_map(ui, click_switch=True):
    """Concept Map > Connections: concept graph, one concept's classes, a searched class with its blast radius (no LLM)."""

    ui.tab("concepts")
    if click_switch:   # with the explanations hidden the tab already opens on Connections
        ui.js("arguments[0].click()", ui.one('#concepts [data-action="map-view"][data-view="graph"]'))
    concepts = wait_for(lambda: ui.find("#codeMapCanvas .cm-concept"), 30) or []
    time.sleep(0.6)   # the map fades in
    ui.check("Connections draws the concepts and their links", len(concepts) >= 8 and len(ui.find("#codeMapCanvas .cm-edge")) >= 5,
             f"{len(concepts)} concepts, {len(ui.find('#codeMapCanvas .cm-edge'))} links")
    ui.shot("codemap-concepts", ui.one("#codeMapView"))
    reports = next((c for c in concepts if c.get_attribute("data-id") == "reports"), concepts[0] if concepts else None)
    if reports is None:
        return
    click_svg(ui, reports)
    nodes = wait_for(lambda: ui.find("#codeMapCanvas .cm-node"), 30) or []
    time.sleep(0.6)
    ui.check("a concept opens into its main classes, by role", len(nodes) >= 8, f"{len(nodes)} classes")
    ui.shot("codemap-concept", ui.one("#codeMapView"))
    box = ui.drv.find_element(By.ID, "codeMapSearch")
    box.send_keys("PostRepository")
    suggestions = wait_for(lambda: ui.find("#codeMapSuggest .suggest-item"), 15) or []
    ui.check("the code map search suggests classes", len(suggestions) >= 2, f"{len(suggestions)} suggestions")
    box.send_keys(Keys.ENTER)
    center = wait_for(lambda: ui.find("#codeMapCanvas .cm-node.center"), 30)
    panel = ui.js("return document.getElementById('codeMapPanel').textContent")
    ui.check("a class shows who uses it, what it uses, and the blast radius", bool(center) and "If you change this file" in panel
             and len(ui.find("#codeMapCanvas .cm-node")) >= 5, " ".join(panel.split())[:110])
    time.sleep(0.6)
    ui.set_viewport(DESKTOP[0], 1500)   # the file view with its blast radius is taller than one screen
    ui.scroll_to(ui.one("#codeMapView"))
    ui.shot("codemap-file", ui.one("#codeMapView"))
    ui.js("document.documentElement.dataset.theme = 'light'")
    time.sleep(0.4)
    ui.shot("codemap-file-light", ui.one("#codeMapView"))
    ui.js("document.documentElement.dataset.theme = 'dark'")
    ui.set_viewport(*DESKTOP)
    ui.js("arguments[0].click()", ui.one('#concepts [data-action="map-view"][data-view="read"]'))


def check_investigate(ui):
    """Investigate tab in rule-based mode (no AI call): report with the fixed headings, evidence cards, endpoints."""

    ui.tab("investigate")
    switch = ui.drv.find_element(By.ID, "investigateAi")
    if switch.is_selected():
        ui.js("arguments[0].click()", switch)          # no AI agents in the automated check
    ui.js("arguments[0].click()", ui.one("#investigate [data-incident]"))
    report = wait_for(lambda: ui.find("#investigateResult .simple-card .markdown-body h2"), 60) or []
    # textContent: Selenium's .text is empty for headings outside the visible pane
    headings = [ui.js("return arguments[0].textContent", h).strip() for h in report]
    ui.check("Investigate (rule-based) produces a report with the six headings",
             len(headings) == 6 and headings[0] == "Likely cause" and headings[-1] == "What to check first", " | ".join(headings))
    ui.check("the investigation shows evidence cards", len(ui.find("#investigateResult .source-item")) >= 3)
    ui.check("the investigation is marked as a rule-based trace", any("rule-based" in c.text for c in ui.find("#investigateResult .meta-chip")))
    ui.shot("investigate")


def check_insights(ui):
    """The Insights tab left the page on 2026-10-27 (GET /api/insights stays): only its absence is checked."""

    ui.check("no Insights tab", not ui.find(".tab-btn[data-tab=insights], #insights"))


def check_ask(ui):
    """One real question (LLM rerank + answer) and one Explain click."""

    ui.tab("home")
    box = ui.drv.find_element(By.ID, "searchInput")
    box.send_keys(ASK_QUESTION)
    box.send_keys(Keys.ENTER)
    time.sleep(0.3)
    steps = len(ui.find("#chatMessages .pipeline .step"))
    ui.check("pipeline stepper shown (or answer already in)", steps == 3 or ui.find("#chatMessages .answer-stack"))
    ui.shot("thinking")

    wait_for(lambda: ui.find("#chatMessages .answer-stack, #chatMessages .error-card")
             and not ui.find("#chatMessages .pipeline"), 180, interval=1)
    time.sleep(3)  # Mermaid draws asynchronously
    meta = ui.find("#chatMessages .answer-meta")
    meta_text = meta[0].text.replace("\n", " ")[:140] if meta else "-"
    ui.check("answer rendered", ui.find("#chatMessages .simple-card, #chatMessages .warning-card"), meta_text)

    llm_used = bool(ui.find("#chatMessages .simple-card"))
    if llm_used:
        badge = ui.find("#chatMessages .meta-chip.grounding")
        ui.check("citation (grounding) badge shown", badge, badge[0].text if badge else "-")
        ui.check("diagram svg rendered", len(ui.find("#chatMessages .diagram-container svg")) == 1)
    else:
        warning = ui.find("#chatMessages .warning-card")
        ui.check("search-only answer (LLM unavailable): badge and diagram not expected", True,
                 warning[0].text.replace("\n", " ")[:160] if warning else "")

    evidence = ui.find("#chatMessages .sources-container .source-item")
    ui.check("evidence list present", len(evidence) >= 3, f"{len(evidence)} chunks")

    # in_prompt: only the cards whose code the model read carry the "in prompt" chip
    # (SOURCE 1..n: 3 for a Groq answer, 2 for the local model, none without an answer)
    marked = [int(item.get_attribute("data-rank")) for item in evidence if item.get_attribute("data-in-prompt") == "true"]
    chips = ui.find("#chatMessages .sources-container .source-llm")
    pills = " | ".join(pill.text for pill in ui.find("#chatMessages .sources-container .green-header .pill")).lower()   # CSS upper-cases pills
    if llm_used:
        ui.check("'in prompt' chip on exactly the evidence the model read (sources[].in_prompt)",
                 1 <= len(marked) <= 3 and marked == list(range(1, len(marked) + 1)) and len(chips) == len(marked)
                 and f"{len(marked)} sent to the model" in pills,
                 f"cards {marked} | {pills}")
    else:
        ui.check("no 'in prompt' chip without an LLM answer", not marked and not chips and "not sent to a model" in pills, pills)
    # the sidebar status box (statLatency) left the page on 2026-10-27: the timings are chips on the answer
    timings = [chip.text for chip in ui.find("#chatMessages .meta-chip") if chip.text.endswith((" s", " ms"))]
    ui.check("answer timings shown on the answer", bool(timings), " | ".join(timings[:4]))

    ui.js("document.querySelector('#chatMessages').scrollTop = 0")
    time.sleep(0.4)
    ui.shot("answer")

    card = ui.find("#chatMessages .diagram-container")
    if card:
        ui.scroll_to(card[0])
        ui.shot("diagram")
        ui.one(".card-action", card[0]).click()
        time.sleep(0.8)
        ui.check("diagram modal opens", "hidden" not in ui.drv.find_element(By.ID, "diagramModal").get_attribute("class"))
        ui.shot("diagram-modal")
        ui.one("body").send_keys(Keys.ESCAPE)
        time.sleep(0.3)
        ui.check("Esc closes the modal", "hidden" in ui.drv.find_element(By.ID, "diagramModal").get_attribute("class"))

    # citation links jump to their evidence card
    cites = ui.find("#chatMessages a.cite")
    if cites:
        number = cites[0].get_attribute("data-cite")
        ui.js("arguments[0].click()", cites[0])
        time.sleep(0.8)
        target = ui.find(f"#chatMessages .source-item[data-rank='{number}']")
        ui.check(f"citation link opens evidence card {number}", target and target[0].get_attribute("open") is not None)
    elif llm_used:
        print("INFO the answer has no inline (SOURCE n) citation to click", flush=True)

    sources_list = ui.find("#chatMessages .sources-list")
    if sources_list and "hidden" in sources_list[0].get_attribute("class"):
        ui.one("#chatMessages .green-header").click()
        time.sleep(0.5)
    if not evidence:
        return
    item = evidence[0]
    ui.scroll_to(item)
    if item.get_attribute("open") is None:
        ui.one("summary", item).click()
        time.sleep(0.4)

    why = ui.find(".why-btn", item)
    if why:
        why[0].click()
        time.sleep(0.4)
        ui.check("evidence why panel opens with 6 bars", len(ui.find(".why-panel .why-row", item)) == 6,
                 ui.one(".why-panel .why-ranks", item).text.replace("\n", " "))
    ui.shot("evidence")

    # one Explain call (LLM)
    ui.one(".source-actions button[data-action=explain]", item).click()
    done = wait_for(lambda: ui.find(".tool-result.explain .tool-body, .tool-result.error", item), 120, interval=1)
    explanation = ui.find(".tool-result.explain .tool-body", item)
    error = ui.find(".tool-result.error", item)
    detail = (explanation[0].text if explanation else error[0].text if error else "no reply")[:140].replace("\n", " ")
    ui.check("Explain renders an LLM explanation", done and explanation and len(explanation[0].text) > 40, detail)
    if explanation:
        ui.check("Explain shows model and prompt version",
                 "explain@" in ui.one(".tool-result.explain .tool-meta", item).text,
                 ui.one(".tool-result.explain .tool-meta", item).text.replace("\n", " "))
        ui.scroll_to(ui.one(".tool-result", item))
        ui.shot("explain")

    ui.one(".chat-topbar .icon-btn").click()
    time.sleep(0.4)
    ui.check("New chat resets the view", "chat-mode" not in ui.drv.find_element(By.ID, "home").get_attribute("class"))


def check_assistants(ui):
    """AI Assistants tab: the MCP tools, one pane per assistant with its config, the copy button (no LLM)."""

    ui.tab("assistants")
    tools = wait_for(lambda: ui.find("#assistantsBody .assist-tool"), 20) or []
    names = [t.find_element(By.TAG_NAME, "code").text for t in tools]
    ui.check("AI Assistants lists the hub's MCP tools", len(tools) == 7 and "hub_search" in names, ", ".join(names))
    clients = ui.find('#assistantsBody [data-action="assistant-client"]')
    ui.check("one tab per assistant", [c.text.strip() for c in clients] == ["Claude Code", "Cursor", "Gemini CLI"],
             " | ".join(c.text.strip() for c in clients))
    first = ui.js("return document.querySelector('#assistantsBody .assist-pane:not(.hidden) .copy-block-text').value")
    ui.check("the Claude Code pane shows its .mcp.json config", '"drih-hub"' in first and "rag/hub_mcp.py" in first)
    ui.shot("assistants")
    if len(clients) == 3:
        ui.js("arguments[0].click()", clients[2])
        time.sleep(0.3)
        ui.scroll_to(ui.one("#assistantsBody .assist-connect"), "start")
        time.sleep(0.3)
        pane = ui.js("""const p = document.querySelector('#assistantsBody .assist-pane:not(.hidden)');
                        return [p.dataset.client, p.textContent]""")
        ui.check("the Gemini CLI tab switches the pane and lists its commands",
                 pane[0] == "gemini-cli" and "/hub:search" in pane[1] and ".gemini/settings.json" in pane[1], pane[0])
        ui.shot("assistants-gemini")
    button = ui.one('#assistantsBody .assist-pane:not(.hidden) [data-action="copy-block"]')
    ui.js("arguments[0].click()", button)
    time.sleep(0.4)
    toast = ui.js("return (document.getElementById('toast') || {}).textContent || ''")
    ui.check("Copy config answers (copied, or a clipboard notice in a headless browser)",
             "Copied" in button.text or "clipboard" in toast, toast.strip()[:60])
    # "Try it live": the page plays the assistant and runs hub_search through the MCP server code (no LLM)
    ui.scroll_to(ui.one("#assistantsBody .assist-try"), "start")
    ui.check("Try it live offers every tool", len(ui.find("#assistTryTool option")) == 7)
    query = ui.one('#assistTryFields input[data-arg="query"]')
    ui.check("hub_search comes with an example query", bool(query.get_attribute("value")))
    ui.js("arguments[0].click()", ui.one('[data-action="assistant-try"]'))
    steps = wait_for(lambda: ui.find("#assistTryResult .assist-try-step"), 60) or []
    text = ui.js("return (document.querySelector('#assistTryResult .assist-try-text') || {}).textContent || ''")
    ui.check("the tool call shows handshake, tool list, call and the text the assistant reads",
             len(steps) == 3 and "results for" in text, text[:60])
    ui.scroll_to(ui.one("#assistTryResult"), "start")
    ui.shot("assistants-try")


def check_other_tabs(ui):
    ui.tab("chat")
    ui.check(f"history: {ui.text('historyCount')} | nav badge {ui.text('navHistoryCount')}", True)
    ui.shot("history")
    ui.tab("questions")
    ui.shot("dataset")
    ui.check("33 dataset questions clickable", len(ui.find(".dataset-list li")) == 33)
    ui.tab("github")
    ui.shot("repository")
    ui.tab("about")
    ui.shot("about")


# ============================================================
# Phone (390x844 iframe)
# ============================================================

def check_phone(ui, hidden=()):
    width, height = PHONE
    ui.drv.switch_to.default_content()
    # The parent must be a page of the app's own origin (CSP frame-ancestors
    # 'self'): a static file shown as plain text, emptied to hold the iframe
    ui.open(BASE_URL + "/static/css/style.css")
    ui.js("""
        document.body.replaceChildren();
        document.body.style.margin = '0';
        const frame = document.createElement('iframe');
        frame.id = 'phone';
        frame.src = arguments[0];
        frame.style.cssText = `width:${arguments[1]}px;height:${arguments[2]}px;border:0;display:block`;
        document.body.appendChild(frame);""", BASE_URL + "/", width, height)
    frame = ui.drv.find_element(By.ID, "phone")
    ui.drv.switch_to.frame(frame)
    ui.install_logger()

    def shot(name):
        ui.drv.switch_to.default_content()
        ui.shot(name, element=ui.drv.find_element(By.ID, "phone"))
        ui.drv.switch_to.frame(ui.drv.find_element(By.ID, "phone"))

    def no_hscroll(label):
        size = ui.js(NO_HSCROLL_JS)
        ui.check(f"no horizontal scroll at {width}x{height}: {label}",
                 size["scroll"] <= size["inner"] and size["scroll"] <= size["client"],
                 f"scrollWidth {size['scroll']} <= innerWidth {size['inner']} (clientWidth {size['client']})")

    wait_for(ui.stats_loaded, 40)
    ui.check(f"phone viewport is {width}x{height}", ui.js("return [window.innerWidth, window.innerHeight]") == [width, height])
    model_right = ui.js("return document.getElementById('askModel').getBoundingClientRect().right")
    ui.check("Ask box pickers fit the phone width", model_right <= ui.js("return document.documentElement.clientWidth"),
             f"model picker right edge {model_right:.0f}px")
    no_hscroll("Ask")
    shot("mobile-home")

    ui.tab("codesearch")
    box = ui.drv.find_element(By.ID, "codeSearchInput")
    box.send_keys(SOURCEGRAPH_QUERY)
    box.send_keys(Keys.ENTER)
    # The Sourcegraph panel counts when it answers in time (cached by the server after the desktop run)
    wait_for(lambda: sourcegraph_outcome(ui), 20, interval=0.5)
    time.sleep(0.4)
    no_hscroll("Code Search with the Sourcegraph panel")
    ui.js("window.scrollTo(0, 0)")
    time.sleep(0.3)
    shot("mobile")

    # evidence cards + why panel on a phone: the refused off-topic question (cached, no LLM)
    ui.tab("home")
    box = ui.drv.find_element(By.ID, "searchInput")
    box.send_keys(OFF_TOPIC_QUESTION)
    box.send_keys(Keys.ENTER)
    items = wait_for(lambda: ui.find("#chatMessages .answer-stack .source-item"), 40) or []
    if items:
        ui.js("arguments[0].open = true", items[0])
        time.sleep(0.3)
        why = ui.find(".why-btn", items[0])
        if why:
            ui.js("arguments[0].click()", why[0])
            time.sleep(0.4)
    no_hscroll("Ask with evidence cards, code and the why panel")
    panel = ui.find("#chatMessages .why-panel")
    if panel:
        ui.scroll_to(panel[0], "center")
        shot("mobile-why")

    if "scenarios" not in hidden:
        ui.tab("scenarios")
        wait_for(lambda: ui.find("#scenarioPlayer .scenario-step"), 30)
        no_hscroll("Scenarios")
        shot("mobile-scenarios")
    ui.tab("concepts")
    if "concept-explanations" not in hidden:
        ui.js("arguments[0].click()", ui.one('#concepts [data-action="map-view"][data-view="graph"]'))
    wait_for(lambda: ui.find("#codeMapCanvas .cm-concept"), 30)
    no_hscroll("Concept Map connections")
    shot("mobile-codemap")

    for tab, label in (("chat", "History"), ("questions", "Test Dataset"), ("github", "Repository"),
                       ("assistants", "AI Assistants"), ("about", "About")):
        ui.tab(tab)
        if tab == "assistants":
            wait_for(lambda: ui.find("#assistantsBody .assist-tool"), 20)
            no_hscroll(label)
            shot("mobile-assistants")
            continue
        no_hscroll(label)

    ui.drv.switch_to.default_content()


# ============================================================
# Main
# ============================================================

def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("prefix", help="screenshot path prefix, e.g. docs/screenshots/ui")
    parser.add_argument("--no-ask", action="store_true", help="never call the LLM")
    args = parser.parse_args()

    directory = os.path.dirname(args.prefix)
    if directory:
        os.makedirs(directory, exist_ok=True)

    try:
        stats = fetch_json("/api/stats")
    except Exception as error:
        print(f"FAIL the app at {BASE_URL} did not answer /api/stats: {error}")
        return 1

    ui = UI(args.prefix)
    try:
        ui.open("about:blank")
        viewport = ui.set_viewport(*DESKTOP)
        print(f"INFO desktop viewport {viewport[0]}x{viewport[1]}, console capture: {'BiDi' if ui.bidi else 'injected'}", flush=True)
        ui.open(BASE_URL + "/")
        if ACCESS_TOKEN:
            # a public server: the LLM endpoints want the access token, which the page keeps in localStorage
            ui.js("localStorage.setItem('drih-access-token', arguments[0])", ACCESS_TOKEN)
            ui.open(BASE_URL + "/")

        check_home(ui, stats)
        check_repo_picker(ui, stats)
        check_code_search(ui, stats, ask=not args.no_ask)
        check_catalog(ui)
        check_evidence_cards(ui, stats, ask=not args.no_ask)
        hidden = set(stats.get("hidden_features") or [])
        check_hidden_features(ui, hidden)
        if "concept-explanations" in hidden:
            ui.skip("Concept Map explanations", "hidden by UI_HIDDEN_FEATURES")
        else:
            check_concepts(ui)
        check_code_map(ui, "concept-explanations" not in hidden)
        if "scenarios" in hidden:
            ui.skip("Scenarios tab", "hidden by UI_HIDDEN_FEATURES")
        else:
            check_scenarios(ui)
        check_catalog_example(ui)
        if "investigate" in hidden:
            ui.skip("Investigate tab", "hidden by UI_HIDDEN_FEATURES")
        else:
            check_investigate(ui)
        check_insights(ui)
        if args.no_ask:
            ui.skip("ask a question, citation badge, diagram, Explain click", "--no-ask")
        else:
            check_ask(ui)
        check_assistants(ui)
        check_other_tabs(ui)
        check_phone(ui, hidden)

        time.sleep(0.5)
        logs = [line for line in ui.page_logs() if "favicon" not in line]
        for line in logs:
            print("LOG", line[:300])
        errors = [line for line in logs if line.startswith(("pageerror", "console.error", "error"))]
        ui.check("no page errors in the console", not errors, f"{len(logs)} console lines, {len(errors)} errors")
    except Exception as error:  # a crash is a failed run, never a silent pass
        ui.check(f"check run finished without a crash ({type(error).__name__})", False, str(error).splitlines()[0][:200])
    finally:
        ui.drv.quit()

    print("ALL PASS" if not ui.failed else f"{len(ui.failed)} CHECK(S) FAILED: " + "; ".join(ui.failed))
    return 0 if not ui.failed else 1


if __name__ == "__main__":
    sys.exit(main())
