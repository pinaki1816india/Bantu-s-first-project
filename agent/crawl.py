#!/usr/bin/env python3
"""Web crawling for Nantu (Pinaki approved Dec 31, 2026).

Brain-guided phase (Pinaki Dec 31, 2026): when the runner supplies
a decide() callback, Llama oversees the crawl -- code shows only
numbered, guardrail-filtered candidate links plus a page snippet
(and, via the runner, past crawl experiences retrieved from RAG),
Llama chooses open/search-again/stop, code validates and executes.
Login/checkout/action links are never shown. A nonsense choice
falls back to deterministic scoring, openly noted in the trace.

Read-only multi-page crawling with Playwright: open a starting page
(or a search page built from a query), read it, follow relevant
links, scroll, and return the title, URL and visible text of every
page actually read, with sources.

Hard limits of phase one, enforced here in code, not just on paper:
- NO sign-in: login/auth URLs are refused before they are fetched,
  and a page showing a password field is not read or followed.
- NO forms: nothing is ever typed or submitted. Only <a href> links
  are followed; buttons and submit controls are never clicked.
- NO buying/posting: action links (logout, delete, checkout, buy,
  subscribe, follow, ...) are never followed.
- Bounded: max pages, max depth and a time deadline come from
  nantu.properties (crawl_*), re-read per task, fail-closed.
- Honest: blocked pages (403/429/captcha/access-denied) and refused
  pages are reported as such. Unread content is never invented.

Privileges live in nantu.properties, never in the task: a task may
ask for fewer pages/depth than the properties allow, never more.
"""
import ipaddress
import re
import time
from urllib.parse import quote_plus, urljoin, urlparse

# URL path segments that mean "this is a sign-in wall" in phase one.
LOGIN_SEGMENTS = {"login", "signin", "sign-in", "auth", "oauth",
                  "oauth2", "sso", "session", "sessions"}
# Link text / path words for actions phase one must never take.
ACTION_WORDS = ("logout", "log-out", "signout", "sign-out", "delete",
                "checkout", "check-out", "buy", "purchase", "subscribe",
                "unsubscribe", "follow", "unfollow", "like", "upvote",
                "downvote", "add-to-cart", "add_to_cart", "register",
                "signup", "sign-up", "join-now")
DOWNLOAD_EXTS = (".zip", ".pdf", ".exe", ".dmg", ".pkg", ".msi",
                 ".mp4", ".mov", ".mp3", ".wav", ".jpg", ".jpeg",
                 ".png", ".gif", ".webp", ".doc", ".docx", ".xls",
                 ".xlsx", ".ppt", ".pptx", ".tar", ".gz")
BLOCK_MARKERS = ("verify you are human", "are you a robot", "captcha",
                 "unusual traffic", "access denied",
                 "checking your browser", "enable javascript and cookies")
STOPWORDS = {"the", "a", "an", "and", "or", "of", "to", "in", "on",
             "for", "with", "is", "are", "was", "were", "what", "how",
             "why", "when", "where", "who", "tell", "me", "about",
             "check", "search", "find", "look", "latest", "news",
             "today", "please", "can", "you", "nantu", "pinaki"}


def _prop_int(props, key, default, lo, hi):
    try:
        return max(lo, min(hi, int(props.get(key, default))))
    except (TypeError, ValueError):
        return default


def crawl_settings(props):
    """Return (settings, error). Fail closed: anything missing or
    asking for a phase-one-forbidden power means no crawl at all."""
    if str(props.get("crawl_enabled", "false")).strip().lower() != "true":
        return None, "crawl_enabled is not true in nantu.properties"
    for key in ("crawl_allow_forms", "crawl_allow_signin"):
        if str(props.get(key, "false")).strip().lower() == "true":
            return None, (f"{key}=true is not implemented in phase one; "
                          "refusing rather than pretending")
    return {
        "max_pages": _prop_int(props, "crawl_max_pages", 5, 1, 10),
        "max_depth": _prop_int(props, "crawl_max_depth", 3, 0, 4),
        "branch": _prop_int(props, "crawl_branch_factor", 3, 1, 5),
        "page_chars": _prop_int(props, "crawl_page_chars", 3500, 500, 8000),
        "delay_seconds": _prop_int(props, "crawl_delay_seconds", 1, 0, 10),
    }, None


def _host_blocked(host):
    """Never crawl this machine or the home network, even though
    browse_allowed_sites=* (Dec 26, 2026) allows any public site."""
    host = (host or "").lower().rstrip(".")
    if not host or host == "localhost" or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False  # a public hostname; DNS tricks are a known residual
    return (ip.is_private or ip.is_loopback or ip.is_link_local
            or ip.is_multicast or ip.is_reserved or ip.is_unspecified)


def _site_allowed(host, props):
    allowed = [x.strip().lower() for x in
               str(props.get("browse_allowed_sites", "")).split(",")
               if x.strip()]
    if "*" in allowed:
        return True
    return any(host == a or host.endswith("." + a) for a in allowed)


def is_login_url(url):
    path = urlparse(url).path.lower()
    segments = [s for s in re.split(r"[/_.\-]", path) if s]
    if any(s in LOGIN_SEGMENTS for s in segments):
        return True
    return bool(re.search(r"/(accounts?|users?)/(login|signin)", path))


def validate_url(url, props):
    """Return (clean_url, error). Only public http(s), no embedded
    credentials, no login walls, site must pass browse_allowed_sites."""
    url = str(url or "").strip()
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return None, f"not a public http(s) URL: {url!r}"
    if parsed.username or parsed.password:
        return None, "URLs with embedded credentials are refused"
    host = parsed.hostname.lower()
    if _host_blocked(host):
        return None, f"refusing to crawl a local/private address: {host}"
    if not _site_allowed(host, props):
        return None, f"site not in browse_allowed_sites: {host!r}"
    if is_login_url(url):
        return None, f"login page refused (phase one: no sign-in): {url}"
    return url, None


def goal_terms(goal):
    words = re.findall(r"[a-z0-9]+", str(goal or "").lower())
    return [w for w in words if len(w) > 2 and w not in STOPWORDS]


def link_reject_reason(href, text):
    """Why this link must not be followed, or None if it may be."""
    low_href = href.lower()
    if low_href.startswith(("javascript:", "mailto:", "tel:", "data:",
                            "blob:", "about:", "chrome:")):
        return "non-web link"
    path = urlparse(href).path.lower()
    if path.endswith(DOWNLOAD_EXTS):
        return "download link"
    if is_login_url(href):
        return "login link"
    haystack = path + " " + re.sub(r"[^a-z0-9]+", "-", text.lower())
    if any(w in haystack for w in ACTION_WORDS):
        return "action link (phase one is read-only)"
    return None


def score_link(href, text, terms, start_host, from_search):
    """Deterministic relevance: goal words in link text/URL first,
    real article/result links over site furniture."""
    score = 0
    low_text = text.lower()
    low_href = href.lower()
    matched = 0
    for term in terms:
        hit = False
        if term in low_text:
            score += 3; hit = True
        if term in low_href:
            score += 2; hit = True
        matched += hit
    if terms and matched == 0:
        score -= 8  # off-topic furniture on a results page
    score += matched * 2  # multi-term relevance beats one-word hits
    if "/vi-" in low_href or "/video" in low_href:
        score -= 3  # article text over video pages for reading
    host = urlparse(href).hostname or ""
    if from_search and host and host != start_host:
        score += 4  # a search page's job is to leave it
    if host == start_host:
        score += 1
    if len(text.strip()) >= 25:
        score += 2  # headline-length text beats nav labels
    if re.search(r"/(tag|tags|category|categories|author|page)/", low_href):
        score -= 3
    if re.search(r"(privacy|terms|cookie|about-us|contact|advertis)",
                 low_href):
        score -= 4
    return score


def choose_links(links, goal, start_host, from_search, branch, props,
                 seen):
    """Pick up to `branch` links to follow, best first. Pure and
    deterministic; the Llama brain may re-rank elsewhere, but this
    fallback always works and never follows a rejected link."""
    terms = goal_terms(goal)
    scored = []
    for link in links or []:
        href = str(link.get("href", "")).strip()
        text = str(link.get("text", "")).strip()
        if not href or href in seen:
            continue
        clean, err = validate_url(href, props)
        if err or link_reject_reason(clean, text):
            continue
        matched = sum(1 for term in terms
                      if term in text.lower() or term in clean.lower())
        scored.append((score_link(clean, text, terms, start_host,
                                  from_search), clean, text, matched))
    if from_search and len(terms) >= 2:
        # A results page is full of one-word coincidences; prefer
        # links matching at least two goal words when enough exist.
        strong = [s for s in scored if s[3] >= 2]
        if len(strong) >= branch:
            scored = strong
    scored.sort(key=lambda item: (-item[0], item[1]))
    picked, used_hosts = [], {}
    for score, href, text, _matched in scored:
        if len(picked) >= branch:
            break
        host = urlparse(href).hostname or ""
        if from_search and used_hosts.get(host, 0) >= 2:
            continue  # spread across sources on a search page
        used_hosts[host] = used_hosts.get(host, 0) + 1
        picked.append({"href": href, "text": text, "score": score})
    return picked


NEWS_WORDS = re.compile(
    r"\b(news|latest|headlines?|breaking)\b|latest development",
    re.IGNORECASE)


def wants_news(query, goal=""):
    """News/latest questions start from Bing News, not plain web
    search (Dec 31, 2026: plain search for 'latest development
    India Maldives' followed Bing AI/Images/Maps and read no
    articles; news search read real articles). A task that sets
    news explicitly always wins over this default."""
    return bool(NEWS_WORDS.search(f"{query} {goal}"))


def search_url(query, news=False):
    q = quote_plus(str(query).strip())
    if news:
        return f"https://www.bing.com/news/search?q={q}"
    return f"https://www.bing.com/search?q={q}"


def looks_blocked(status, title, text):
    if status in (401, 403, 429):
        return f"HTTP {status}"
    haystack = (str(title) + " " + str(text)[:2000]).lower()
    for marker in BLOCK_MARKERS:
        if marker in haystack:
            return f"block page ({marker!r})"
    return None


def crawl_pages(start_url, goal, props, settings, fetch, deadline,
                from_search=False, sleep=time.sleep):
    """Breadth-first crawl. `fetch(url) -> dict` with keys status,
    title, text, links [{href,text}], has_password. Kept separate
    from Playwright so the loop is testable with fixtures."""
    pages, notes = [], []
    seen = {start_url}
    queue = [(start_url, 0)]
    start_host = urlparse(start_url).hostname or ""
    while queue and len(pages) < settings["max_pages"]:
        if time.time() > deadline:
            notes.append("stopped: time limit reached")
            break
        url, depth = queue.pop(0)
        clean, err = validate_url(url, props)
        if err:
            notes.append(f"refused {url} — {err}")
            continue
        try:
            got = fetch(clean)
        except Exception as exc:
            notes.append(f"could not read {clean} — {exc}")
            continue
        final_url = str(got.get("url") or clean)
        _, ferr = validate_url(final_url, props)
        if ferr or got.get("has_password"):
            notes.append(f"refused {final_url} — sign-in wall "
                         "(phase one: no sign-in); page not read")
            continue
        title = str(got.get("title", "")).strip()
        text = re.sub(r"\n{3,}", "\n\n",
                      str(got.get("text", "")).strip())
        blocked = looks_blocked(got.get("status"), title, text)
        if blocked:
            notes.append(f"blocked at {final_url} — {blocked}; "
                         "content not read, not guessed")
            continue
        if not text:
            notes.append(f"no readable text at {final_url}")
            continue
        pages.append({"url": final_url, "title": title,
                      "depth": depth,
                      "text": text[:settings["page_chars"]]})
        seen.add(final_url)
        if depth >= settings["max_depth"] \
                or len(pages) >= settings["max_pages"]:
            continue
        picked = choose_links(got.get("links"), goal, start_host,
                              from_search and depth == 0,
                              settings["branch"], props, seen)
        for link in picked:
            seen.add(link["href"])
            queue.append((link["href"], depth + 1))
        if queue and settings["delay_seconds"]:
            sleep(settings["delay_seconds"])
    return pages, notes


def candidate_links(links, goal, start_host, from_search, props, seen,
                    limit=8):
    """Safe, numbered candidates for the brain: same guardrail
    filter as choose_links, wider list, deterministic order.
    Rejected links (login/action/download) are NEVER shown."""
    return choose_links(links, goal, start_host, from_search,
                        max(1, min(10, limit)), props, seen)


def _fetch_page(fetch, url, props, notes):
    clean, err = validate_url(url, props)
    if err:
        notes.append(f"refused {url} — {err}")
        return None
    try:
        got = fetch(clean)
    except Exception as exc:
        notes.append(f"could not read {clean} — {exc}")
        return None
    final_url = str(got.get("url") or clean)
    _, ferr = validate_url(final_url, props)
    if ferr or got.get("has_password"):
        notes.append(f"refused {final_url} — sign-in wall "
                     "(phase one: no sign-in); page not read")
        return None
    title = str(got.get("title", "")).strip()
    text = re.sub(r"\n{3,}", "\n\n", str(got.get("text", "")).strip())
    blocked = looks_blocked(got.get("status"), title, text)
    if blocked:
        notes.append(f"blocked at {final_url} — {blocked}; "
                     "content not read, not guessed")
        return None
    if not text:
        notes.append(f"no readable text at {final_url}")
        return None
    return {"url": final_url, "title": title, "text": text,
            "links": got.get("links") or []}


def crawl_pages_brain(start_url, goal, props, settings, fetch, deadline,
                      decide, from_search=False, sleep=time.sleep,
                      trace=None):
    """Brain-guided crawl (Pinaki Dec 31, 2026). decide(state) ->
    {"action": "open", "link": n} | {"action": "search",
    "query": q} | {"action": "stop"} | None. Code validates every
    choice; invalid/nonsense -> deterministic fallback (best scored
    candidate), noted in trace. Page/depth limits unchanged."""
    pages, notes = [], []
    trace = trace if trace is not None else []
    seen = {start_url}
    start_host = urlparse(start_url).hostname or ""
    url, depth, search_page = start_url, 0, from_search
    steps = 0
    searches = 0
    pending = []
    max_steps = settings["max_pages"] * 2 + 2
    while len(pages) < settings["max_pages"] and steps <= max_steps:
        if time.time() > deadline:
            notes.append("stopped: time limit reached")
            break
        got = _fetch_page(fetch, url, props, notes)
        if got is None:
            trace.append(f"unreadable: {url}")
            if pending and len(pages) < settings["max_pages"]:
                nxt = pending.pop(0)
                trace.append(f"trying next candidate: {nxt['href']}")
                url = nxt["href"]
                seen.add(url)
                continue
            break
        seen.add(got["url"])
        pages.append({"url": got["url"], "title": got["title"],
                      "depth": depth,
                      "text": got["text"][:settings["page_chars"]]})
        trace.append(f"read depth={depth} {got['url']} "
                     f"title={got['title'][:80]!r}")
        steps += 1
        if len(pages) >= settings["max_pages"] \
                or depth >= settings["max_depth"]:
            break
        cands = candidate_links(got["links"], goal, start_host,
                                search_page and depth == 0, props, seen)
        if not cands:
            trace.append("no safe candidate links; stopping")
            break
        state = {"goal": goal, "url": got["url"], "title": got["title"],
                 "snippet": got["text"][:1200],
                 "links": [{"n": i + 1, "text": c["text"][:120],
                            "href": c["href"], "score": c["score"]}
                           for i, c in enumerate(cands)],
                 "pages_read": len(pages),
                 "history": [pg["url"] for pg in pages]}
        choice = None
        try:
            choice = decide(state)
        except Exception as exc:
            trace.append(f"brain decide failed ({exc}); fallback")
        action = str((choice or {}).get("action", "")).lower()
        if action == "stop":
            trace.append("brain chose stop (enough read)")
            break
        if action == "search":
            q = str(choice.get("query", "")).strip()[:200]
            if cands and cands[0]["score"] >= 8:
                trace.append("brain search-again refused (relevant "
                             "article links exist); fallback opens best")
            elif searches >= 1:
                # Live test Dec 31: 3B looped search-again 4x and
                # never opened an article. One re-search max; after
                # that code opens the best candidate instead.
                trace.append("brain search-again refused (already "
                             "used once); deterministic fallback")
            elif q:
                searches += 1
                url = search_url(q, news=wants_news(q, goal))
                depth, search_page = 0, True
                seen.add(url)
                trace.append(f"brain chose search-again: {q!r}")
                if settings["delay_seconds"]:
                    sleep(settings["delay_seconds"])
                continue
            else:
                trace.append("brain search choice empty; fallback")
        elif action == "open":
            try:
                n = int(choice.get("link"))
            except (TypeError, ValueError):
                n = 0
            if 1 <= n <= len(cands):
                picked = cands[n - 1]
                trace.append(
                    f"brain chose link {n} (score {picked['score']}): "
                    f"{picked['text'][:80]!r} -> {picked['href']}")
                url, depth = picked["href"], depth + 1
                pending = [c for c in cands if c is not picked]
                seen.add(url)
                if settings["delay_seconds"]:
                    sleep(settings["delay_seconds"])
                continue
            trace.append(f"brain link choice {choice.get('link')!r} "
                         "invalid; deterministic fallback")
        else:
            trace.append(f"brain choice {choice!r} unusable; "
                         "deterministic fallback")
        picked = cands[0]
        pending = cands[1:]
        trace.append(f"fallback opened best scored link: "
                     f"{picked['text'][:80]!r} -> {picked['href']}")
        url, depth = picked["href"], depth + 1
        seen.add(url)
        if settings["delay_seconds"]:
            sleep(settings["delay_seconds"])
    return pages, notes


def format_result(goal, start_url, pages, notes, trace=None):
    lines = [f"CRAWL GOAL: {goal}", f"START: {start_url}",
             f"PAGES READ: {len(pages)}", ""]
    for i, page in enumerate(pages, 1):
        lines += [f"--- PAGE {i} (depth {page['depth']}) ---",
                  f"TITLE: {page['title']}", f"URL: {page['url']}",
                  "", page["text"], ""]
    if trace:
        lines.append("BRAIN TRACE (Llama choices, code-validated):")
        lines += [f"- {t}" for t in trace]
        lines.append("")
    if notes:
        lines.append("NOTES (refused/blocked/unread — never guessed):")
        lines += [f"- {note}" for note in notes]
    return "\n".join(lines) + "\n"


def _playwright_fetch_factory(page, per_page_timeout_ms):
    def fetch(url):
        response = page.goto(url, timeout=per_page_timeout_ms,
                             wait_until="domcontentloaded")
        page.wait_for_timeout(1200)
        for _ in range(2):  # scroll: load lazy content, read-only
            page.mouse.wheel(0, 2400)
            page.wait_for_timeout(600)
        links = page.eval_on_selector_all(
            "a[href]",
            """els => els.slice(0, 400).map(a => ({
                href: a.href,
                text: (a.innerText || a.textContent || '')
                      .replace(/\\s+/g, ' ').trim().slice(0, 200)}))""")
        has_password = page.locator(
            "input[type='password']").count() > 0
        return {"status": response.status if response else None,
                "url": page.url, "title": page.title(),
                "text": page.inner_text("body"), "links": links,
                "has_password": has_password}
    return fetch


def crawl(task, props, timeout, decide=None, trace_out=None):
    """Runner entry point. Task fields: url OR query (+news=true),
    goal (what to look for; defaults to query), max_pages/max_depth
    (may only narrow the properties limits), timeout_seconds."""
    settings, err = crawl_settings(props)
    if err:
        return "failed", None, "", "", err
    # A task may narrow, never widen, the properties limits.
    for key, prop in (("max_pages", "max_pages"),
                      ("max_depth", "max_depth")):
        if task.get(key) is not None:
            try:
                settings[prop] = max(0 if prop == "max_depth" else 1,
                                     min(settings[prop],
                                         int(task[key])))
            except (TypeError, ValueError):
                return "failed", None, "", "", f"bad {key} in task"
    query = str(task.get("query", "")).strip()
    goal = str(task.get("goal", "")).strip() or query
    from_search = False
    if task.get("url"):
        start_url = str(task["url"]).strip()
    elif query:
        news = task.get("news")
        if news is None:
            news = wants_news(query, goal)
        start_url = search_url(query, news=bool(news))
        from_search = True
        if not goal:
            goal = query
    else:
        return "failed", None, "", "", "crawl task needs url or query"
    if not goal:
        goal = start_url
    clean, err = validate_url(start_url, props)
    if err:
        return "failed", None, "", "", err
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return "failed", None, "", "", "playwright not installed"
    deadline = time.time() + max(10, timeout - 5)
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            context = browser.new_context()  # fresh profile, no sign-in
            page = context.new_page()
            fetch = _playwright_fetch_factory(
                page, per_page_timeout_ms=20_000)
            trace = []
            if decide is not None:
                pages, notes = crawl_pages_brain(
                    clean, goal, props, settings, fetch, deadline,
                    decide, from_search=from_search, trace=trace)
            else:
                pages, notes = crawl_pages(
                    clean, goal, props, settings, fetch, deadline,
                    from_search=from_search)
            if trace_out is not None:
                trace_out.update({"trace": trace, "goal": goal,
                                  "start_url": clean,
                                  "pages": [{"url": pg["url"],
                                             "title": pg["title"]}
                                            for pg in pages],
                                  "notes": notes})
            browser.close()
    except Exception as exc:
        return "failed", None, "", "", f"crawl failed: {exc}"
    out = format_result(goal, clean, pages, notes,
                        trace=trace if decide is not None else None)
    if not pages:
        return ("failed", None, out, "",
                "crawl read no pages (see NOTES); nothing invented")
    return "done", 0, out, "", None
