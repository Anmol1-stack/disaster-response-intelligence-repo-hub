"""
Sourcegraph integration (course topic: "Set up Sourcegraph for semantic
code navigation and query formulation").

Two halves:

1. Query formulation - turn a developer's plain-English question into a
   Sourcegraph query (symbol / content / path search, repo pinned to the
   indexed commit). Rule-based, so it costs nothing; an LLM variant exists
   for the evaluation (`formulate_query_llm`).

2. A small client for the Sourcegraph Stream Search API
   (GET /.api/search/stream, server-sent events). The public instance
   https://sourcegraph.com indexes github.com/ushahidi/platform and answers
   without an account; SOURCEGRAPH_URL / SOURCEGRAPH_TOKEN switch to a
   self-hosted instance or add a token for higher rate limits.

Results are normalised to the same shape as the RAG evidence ("file",
"start_line", "end_line", "class", "method", "type", "content") plus a
deep link ("url"), so the UI and the evaluation can compare both systems
side by side.

Line numbers: Sourcegraph reports content matches 0-based and symbol
matches 1-based; everything returned here is 1-based.
"""

import http.client
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict

import config


class SourcegraphError(RuntimeError):
    """The Sourcegraph instance could not be reached or refused the request."""


USER_AGENT = "disaster-response-intelligence-repo-hub/1.0 (+https://github.com/Anmol1-stack/disaster-response-intelligence-repo-hub)"

DEFAULT_URL = "https://sourcegraph.com"

# Cached search results so the UI does not hammer the public instance when
# a user re-runs the same question: at most CACHE_MAX_ENTRIES results,
# each kept CACHE_TTL_SECONDS, least recently used dropped first
CACHE_TTL_SECONDS = 300

CACHE_MAX_ENTRIES = 256


def _setting_int(name, default, minimum):
    """A whole-number setting from config.py, else the environment; a bad value falls back to `default`."""

    raw = getattr(config, name, None)

    if raw is None:

        raw = os.environ.get(name, "")

    if str(raw).strip() == "":

        return default

    try:

        value = int(str(raw).strip())

    except ValueError:

        value = None

    if value is None or value < minimum:

        print(f"{name} must be a whole number >= {minimum} (got {raw!r}); using {default}.")

        return default

    return value


# Queries actually sent per question (SOURCEGRAPH_MAX_ATTEMPTS, default
# 4): one /api/sourcegraph request makes at most this many Sourcegraph
# requests, whatever the question looks like. The 33 benchmark questions
# formulate at most 4 queries and never needed more than 3 attempts.
MAX_ATTEMPTS = _setting_int("SOURCEGRAPH_MAX_ATTEMPTS", 4, minimum=1)

# Upper bounds on the formulation itself: queries in the list, and
# Capitalised Phrases turned into exact-phrase queries
MAX_QUERIES = 8

MAX_PHRASES = 2


class _ResultCache:
    """
    Search results by key for `ttl` seconds, at most `max_entries` of them
    (least recently used dropped first). Thread-safe: the API serves
    requests from several worker threads.
    """

    def __init__(self, max_entries=CACHE_MAX_ENTRIES, ttl=None):

        self.max_entries = max_entries

        self.ttl = ttl

        self._data = OrderedDict()

        self._lock = threading.Lock()

    def get(self, key):

        now = time.monotonic()

        with self._lock:

            item = self._data.get(key)

            if item is None:

                return None

            if item[0] <= now:

                del self._data[key]

                return None

            self._data.move_to_end(key)

            return item[1]

    def set(self, key, value):

        ttl = CACHE_TTL_SECONDS if self.ttl is None else self.ttl

        with self._lock:

            self._data[key] = (time.monotonic() + ttl, value)

            self._data.move_to_end(key)

            while len(self._data) > self.max_entries:

                self._data.popitem(last=False)

    def clear(self):

        with self._lock:

            self._data.clear()

    def __len__(self):

        with self._lock:

            return len(self._data)


_cache = _ResultCache()


# ============================================================
# 1. Query formulation
# ============================================================

STOPWORDS = {
    "a", "an", "the", "is", "are", "was", "were", "be", "been", "being",
    "how", "what", "where", "when", "why", "which", "who", "whom",
    "does", "do", "did", "can", "could", "would", "should", "will",
    "this", "that", "these", "those", "it", "its", "there", "their",
    "to", "of", "in", "on", "for", "from", "with", "and", "or", "as", "by",
    "at", "into", "about", "me", "my", "we", "our", "you", "your",
    "show", "explain", "tell", "give", "find", "list", "describe",
    "system", "code", "logic", "part", "parts", "thing", "things",
    "happens", "happen", "after", "before", "actually", "really",
    "please", "also", "any", "all", "some", "if", "then", "than",
    "whether", "has", "have", "had", "having", "tries", "try", "trying",
    "cannot", "without", "within", "between", "another", "other", "not", "no",
    "method", "methods", "function", "functions", "way", "ways", "work", "works",
}

# Two or more Capitalised words in a row ("Manage Posts") are usually a
# literal phrase from the domain, worth an exact search
PHRASE_PATTERN = re.compile(r"\b[A-Z][a-z]+(?:\s+[A-Z][a-z]+)+\b")

# Words that mean "I want the definition / declaration". The strong ones
# win over usage words ("where is X declared and who calls it" -> symbol
# search); the weak ones only count when no usage word is present.
STRONG_DEFINITION_WORDS = {
    "defined", "define", "definition", "definitions", "declared", "declare",
    "declaration", "declarations", "structured", "structure", "signature",
}

WEAK_DEFINITION_WORDS = {
    "implementation", "implementations", "implemented", "contract",
    "interface", "class", "trait", "source",
}

DEFINITION_WORDS = STRONG_DEFINITION_WORDS | WEAK_DEFINITION_WORDS

# Words that mean "I want the places that use / call it"
USAGE_WORDS = {
    "call", "calls", "called", "caller", "callers", "calling",
    "use", "uses", "used", "using", "usage", "usages",
    "reference", "references", "referenced",
    "implement", "implements", "implementing",
    "injected", "inject", "depends", "dependencies", "dependency",
    "invoked", "invoke", "invokes", "triggered", "triggers",
}

# Words that point at a file or directory rather than a symbol
PATH_WORDS = {"route", "routes", "routing", "config", "configuration", "migration", "migrations", "file", "files", "folder", "directory"}

FILE_PATTERN = re.compile(r"\b[\w./-]+\.(?:php|md|py|js|ts|json|ya?ml|xml|env|txt)\b", re.IGNORECASE)

# Foo::bar, Foo->bar, Foo.bar, bar()
QUALIFIED_PATTERN = re.compile(r"\b([A-Za-z_]\w*)(?:::|->|\.)([A-Za-z_]\w*)\b")

CALL_PATTERN = re.compile(r"\b([A-Za-z_]\w*)\(\)")

UPPER_CAMEL_PATTERN = re.compile(r"\b[A-Z][a-z0-9]+(?:[A-Z][a-z0-9]*)+\b")

LOWER_CAMEL_PATTERN = re.compile(r"\b[a-z]+(?:[A-Z][a-z0-9]*)+\b")

SNAKE_PATTERN = re.compile(r"\b[a-z]+(?:_[a-z0-9]+)+\b")

WORD_PATTERN = re.compile(r"[A-Za-z][A-Za-z0-9]+")


def scope_dirs(repo=None):
    """
    The folders the hub indexes for a Sourcegraph repository name
    ("github.com/hotosm/drone-tm"): that repository's include_dirs and
    doc_dirs from config.REPOS ("." left out: a path regex cannot name the
    root's own files). Ushahidi's folders for the default (repo None) or a
    name config.REPOS does not know.
    """

    for info in config.REPOS.values() if repo else ():
        name = re.sub(r"^https?://", "", str(info.get("url") or "")).rstrip("/").removesuffix(".git")
        if name and name == repo:
            dirs = (set(info.get("include_dirs") or ()) | set(info.get("doc_dirs") or ())) - {"."}
            if dirs:
                return sorted(dirs)
    return sorted(set(config.INCLUDE_DIRS) | set(config.DOC_DIRS))


def scope_filter(repo=None):
    """
    `file:^(app|...|src)/` - the same directories the vector database
    indexes for that repository, so Sourcegraph and the RAG retrieval search
    the same corpus (and vendor files, lock files and tests stay out of the
    way). Before 2026-11-02 every repository got Ushahidi's folders, which
    left the Tasking Manager's backend/ out.
    """

    return "file:^(" + "|".join(re.escape(d) for d in scope_dirs(repo)) + ")/"


def extract_phrases(question):
    """Capitalised multi-word phrases that do not start the sentence."""

    phrases = []

    for match in PHRASE_PATTERN.finditer(question):

        if match.start() == 0:

            continue

        phrases.append(match.group(0))

    return phrases


def repo_filter(repo=None, rev=None):
    """`repo:^github\\.com/ushahidi/platform$@<commit>` for the indexed repository."""

    repo = repo or config.SOURCEGRAPH_REPO

    rev = rev if rev is not None else config.SOURCEGRAPH_REV

    pattern = "^" + re.escape(repo) + "$"

    return f"repo:{pattern}@{rev}" if rev else f"repo:{pattern}"


# Owners that name the current object or class, not a symbol to search:
# "$this->repo", "self::find", "parent::__construct"
RECEIVER_WORDS = {"this", "self", "parent", "static", "cls", "super"}


def extract_identifiers(question):
    """
    Code identifiers mentioned in the question, most specific first and
    without duplicates: Class::method pairs, `name()` calls, CamelCase
    names and snake_case names.

    The English stopword list only filters bare words: a name written as
    code (`Post::find()`, `list()`) is kept even when it is also an English
    word. One-letter parts are dropped, so "e.g." or "i.e." never become
    identifiers, and so are receivers such as `$this` / `self`.
    """

    found = []

    def add(name, bare=False):

        if not name or len(name) < 2 or name in found:

            return

        if bare and name.lower() in STOPWORDS:

            return

        found.append(name)

    text = FILE_PATTERN.sub(" ", question)

    for owner, member in QUALIFIED_PATTERN.findall(text):

        if owner.lower() not in RECEIVER_WORDS:

            add(owner)

        add(member)

    for name in CALL_PATTERN.findall(text):

        add(name)

    for pattern in (UPPER_CAMEL_PATTERN, LOWER_CAMEL_PATTERN, SNAKE_PATTERN):

        for name in pattern.findall(text):

            add(name, bare=True)

    return found


def extract_keywords(question, limit=4):
    """Significant plain words of the question, in order, at most `limit`."""

    keywords = []

    for word in WORD_PATTERN.findall(question):

        lowered = word.lower()

        if lowered in STOPWORDS or lowered in DEFINITION_WORDS or lowered in USAGE_WORDS:

            continue

        if len(lowered) < 3 or lowered in keywords:

            continue

        keywords.append(lowered)

    return keywords[:limit]


def detect_intent(question, identifiers, file_name):

    words = {w.lower() for w in WORD_PATTERN.findall(FILE_PATTERN.sub(" ", question))}

    if file_name and not identifiers and not (words - STOPWORDS):

        return "path"

    if identifiers and words & STRONG_DEFINITION_WORDS:

        return "definition"

    if identifiers and words & USAGE_WORDS:

        return "usage"

    if identifiers and words & WEAK_DEFINITION_WORDS:

        return "definition"

    if words & PATH_WORDS and not identifiers:

        return "path"

    if identifiers:

        return "definition"

    return "keywords"


def _query(parts, repo=None, rev=None, scoped=True):

    filters = [repo_filter(repo, rev)]

    if scoped:

        filters.append(scope_filter(repo))

    return " ".join(filters + [p for p in parts if p])


def _file_filter(file_name):

    return "file:" + re.escape(file_name.rsplit("/", 1)[-1])


def formulate_query(question, repo=None, rev=None):
    """
    Translate a question into an ordered list of Sourcegraph queries. The
    first one is the most specific; the caller falls back to the next
    when a query returns nothing.

    Returns {"intent", "identifiers", "keywords", "phrases", "file", "queries"}.
    """

    file_match = FILE_PATTERN.search(question)

    file_name = file_match.group(0) if file_match else None

    identifiers = extract_identifiers(question)

    keywords = extract_keywords(question)

    # A question full of Capitalised Word pairs would otherwise turn into
    # one exact-phrase query per pair (72 queries for 500 characters)
    phrases = extract_phrases(question)[:MAX_PHRASES]

    intent = detect_intent(question, identifiers, file_name)

    def q(*parts):

        return _query(parts, repo, rev)

    queries = []

    if intent == "path":

        if file_name:

            queries.append(q("type:path", file_name.rsplit("/", 1)[-1]))

        else:

            # "where are the routes for posts" -> files under routes/ mentioning posts
            path_words = [w for w in keywords if w in PATH_WORDS]

            other_words = [w for w in keywords if w not in PATH_WORDS]

            # Files whose path contains the word first (routes/api.php,
            # Modules/V5/routes/api.php ...): there are few of them, so the
            # answer is usually in the top 10. Content search inside those
            # paths is the fallback.
            for word in path_words:

                queries.append(q("type:path", word))

                queries.append(q(f"file:{word}", " ".join(other_words[:2])))

    elif intent == "definition":

        primary = identifiers[0]

        file_filter = _file_filter(file_name) if file_name else ""

        queries.append(q("type:symbol", file_filter, primary))

        queries.append(q(file_filter, " ".join(identifiers[:2])))

        if len(identifiers) > 1:

            queries.append(q(file_filter, primary))

    elif intent == "usage":

        file_filter = _file_filter(file_name) if file_name else ""

        queries.append(q(file_filter, " ".join(identifiers[:2])))

        if len(identifiers) > 1:

            queries.append(q(file_filter, identifiers[0]))

        queries.append(q("type:symbol", identifiers[0]))

    if not queries:

        # An exact phrase from the question ("Manage Posts") beats loose keywords
        for phrase in phrases:

            queries.append(q(f'"{phrase}"'))

        # Plain keyword search: every word must appear (keyword pattern type)
        if keywords:

            queries.append(q(" ".join(keywords)))

            if len(keywords) > 2:

                queries.append(q(" ".join(keywords[:2])))

            if len(keywords) > 1:

                queries.append(q(keywords[0]))

        else:

            queries.append(q(question.strip()))

    # De-duplicate while keeping order
    unique = []

    for query in queries:

        if query not in unique:

            unique.append(query)

    return {
        "intent": intent,
        "identifiers": identifiers,
        "keywords": keywords,
        "phrases": phrases,
        "file": file_name,
        # search_question runs at most MAX_ATTEMPTS of these
        "queries": unique[:MAX_QUERIES],
    }


QUERY_COOKBOOK = """
Sourcegraph query cookbook (keyword pattern type, filters are AND-ed):
  type:symbol Name             definitions of a class/function/method/trait
  Name                         every line mentioning Name (references, callers)
  type:path Name               files whose path contains Name
  file:routes/ posts           content search restricted to a path regex
  lang:php                     only PHP files;   file:^src/      path regex scope
  "exact phrase"               literal phrase;   patterntype:regexp foo\\s+bar
  select:file                  one result per file
The repository filter must stay exactly as given.
"""


def formulate_query_llm(question, complete, repo=None, rev=None):
    """
    Ask an LLM for one Sourcegraph query. `complete(prompt) -> str` is
    injected so this module never imports the LLM layer itself. The
    repository filter is enforced afterwards whatever the model wrote.
    """

    base = repo_filter(repo, rev)

    prompt = (
        "Translate the developer question into ONE Sourcegraph search query.\n"
        f"{QUERY_COOKBOOK}\n"
        f"Always start with: {base}\n"
        "Return only the query, on a single line, no explanation.\n\n"
        f"QUESTION: {question}\nQUERY:"
    )

    lines = []

    for line in (complete(prompt) or "").splitlines():

        line = line.strip().strip("`").strip()

        if line.upper().startswith("QUERY:"):

            line = line[len("QUERY:"):].strip()

        if line:

            lines.append(line)

    query = lines[-1] if lines else ""

    if not query:

        return None

    if base not in query:

        query = f"{base} {query}"

    return query


# ============================================================
# 2. Stream Search API client
# ============================================================

def parse_sse(text):
    """
    Parse a server-sent-events body into [(event, data_json), ...].
    `data:` lines of one event are joined with newlines before JSON decoding;
    when the joined text is not valid JSON (for example two separate JSON
    objects on two data lines), the raw text is returned instead of a value.
    An event without data lines has data None.
    """

    events = []

    event = None

    data_lines = []

    def flush():

        nonlocal event, data_lines

        if event is not None:

            raw = "\n".join(data_lines)

            try:

                data = json.loads(raw) if raw else None

            except ValueError:

                data = raw

            events.append((event, data))

        event = None

        data_lines = []

    for line in text.replace("\r\n", "\n").split("\n"):

        if line == "":

            flush()

        elif line.startswith("event:"):

            event = line[len("event:"):].strip()

        elif line.startswith("data:"):

            data_lines.append(line[len("data:"):].lstrip())

        # comments (":...") and unknown fields are ignored

    flush()

    return events


def web_url(base_url, repository, commit, path, line=None):

    rev = f"@{commit[:12]}" if commit else ""

    url = f"{base_url}/{repository}{rev}/-/blob/{path}"

    return f"{url}?L{line}" if line else url


def normalise_match(match, base_url):
    """One Sourcegraph match -> list of evidence-shaped results (1-based lines)."""

    kind = match.get("type")

    repository = match.get("repository", "")

    commit = match.get("commit", "")

    path = match.get("path", "")

    if kind == "symbol":

        results = []

        for symbol in match.get("symbols", []):

            line = symbol.get("line")

            container = symbol.get("containerName") or ""

            results.append({
                "file": path,
                "repository": repository,
                "start_line": line,
                "end_line": line,
                "class": container.rsplit("\\", 1)[-1] if container else "",
                "method": symbol.get("name", ""),
                "type": f"symbol:{(symbol.get('kind') or '').lower()}",
                "content": f"{symbol.get('kind', '')} {container + '::' if container else ''}{symbol.get('name', '')}".strip(),
                "url": base_url + symbol["url"] if symbol.get("url", "").startswith("/") else web_url(base_url, repository, commit, path, line),
            })

        return results

    if kind == "path":

        return [{
            "file": path,
            "repository": repository,
            "start_line": 1,
            "end_line": 1,
            "class": "",
            "method": "",
            "type": "path",
            "content": path,
            "url": web_url(base_url, repository, commit, path),
        }]

    if kind == "content":

        lines = sorted(
            (lm.get("lineNumber", 0) + 1, lm.get("line", ""))
            for lm in match.get("lineMatches", [])
        )

        if not lines:

            for chunk in match.get("chunkMatches", []):

                first = chunk.get("contentStart", {}).get("line", 0) + 1

                for offset, text in enumerate(chunk.get("content", "").rstrip("\n").split("\n")):

                    lines.append((first + offset, text))

        if not lines:

            lines = [(1, "")]

        return [{
            "file": path,
            "repository": repository,
            "start_line": lines[0][0],
            "end_line": lines[-1][0],
            "class": "",
            "method": "",
            "type": "content",
            "matches": len(lines),
            "content": "\n".join(f"{number}: {text}" for number, text in lines),
            "url": web_url(base_url, repository, commit, path, lines[0][0]),
        }]

    # repo / commit / diff matches are not used by this project
    return []


# Skip reasons that only say "Sourcegraph stopped at a match limit". "display":
# more results than `display` exist. "shard-match-limit" /
# "document-match-limit": the `count:` limit this client adds
# (effective_query, count_limit) was reached; Sourcegraph never reports "display" for
# it. With at least that many matches it is the same "more results
# exist" signal (limit_hit), not a partial search. Every other reason
# (shard-timeout, ...) means results may be missing and stays in `skipped`.
DISPLAY_LIMIT_REASONS = {"display"}

COUNT_LIMIT_REASONS = {"shard-match-limit", "document-match-limit"}


def limit_and_skipped(progress, count):
    """(limit_hit, skipped reasons) from the last `progress` event; `count` is the count: limit the query carried."""

    reasons = {
        entry.get("reason")
        for entry in (progress.get("skipped") or [])
        if isinstance(entry, dict) and entry.get("reason")
    }

    match_count = progress.get("matchCount")

    count_limit = bool(reasons & COUNT_LIMIT_REASONS) and isinstance(match_count, int) and match_count >= count

    limit_hit = bool(reasons & DISPLAY_LIMIT_REASONS) or count_limit

    skipped = reasons - DISPLAY_LIMIT_REASONS - (COUNT_LIMIT_REASONS if count_limit else set())

    return limit_hit, sorted(skipped)


class SourcegraphClient:

    def __init__(self, base_url=None, token=None, timeout=None):

        # An empty SOURCEGRAPH_URL (e.g. passed through blank by compose) means the default instance
        self.base_url = (base_url or config.SOURCEGRAPH_URL or DEFAULT_URL).rstrip("/")

        self.token = token if token is not None else config.SOURCEGRAPH_TOKEN

        self.timeout = timeout or config.SOURCEGRAPH_TIMEOUT

        self.match_count = config.SOURCEGRAPH_MATCH_COUNT

    # --------------------------------------------------------
    # HTTP
    # --------------------------------------------------------

    def count_limit(self, display):
        """The `count:` and stream `display` this client sends: matches (lines), so at least `display` files' worth (SOURCEGRAPH_MATCH_COUNT)."""

        return max(int(display), int(self.match_count or 0))

    def effective_query(self, query, display):
        """
        Add server-side limits unless the caller set them: `count:` stops the
        search once enough matches exist and `timeout:` returns partial
        results instead of hanging when the public instance is busy.
        `display` counts results (files); `count:` counts matches (lines),
        hence count_limit().
        """

        extras = []

        if not re.search(r"\bcount:", query):

            extras.append(f"count:{self.count_limit(display)}")

        if not re.search(r"\btimeout:", query):

            extras.append(f"timeout:{max(5, self.timeout - 5)}s")

        return " ".join([query] + extras)

    def _fetch(self, query, display, pattern_type):

        params = urllib.parse.urlencode({
            "q": self.effective_query(query, display),
            "v": "V3",
            "t": pattern_type,
            "display": str(display),
        })

        try:

            request = urllib.request.Request(
                f"{self.base_url}/.api/search/stream?{params}",
                headers={
                    "Accept": "text/event-stream",
                    "User-Agent": USER_AGENT,
                    **({"Authorization": f"token {self.token}"} if self.token else {}),
                },
            )

            with urllib.request.urlopen(request, timeout=self.timeout) as response:

                return response.read().decode("utf-8", errors="replace")

        except urllib.error.HTTPError as error:

            if error.code == 429:

                raise SourcegraphError(
                    f"{self.base_url} is rate limiting anonymous searches (HTTP 429); "
                    "wait a minute or set SOURCEGRAPH_TOKEN."
                ) from error

            raise SourcegraphError(f"Sourcegraph returned HTTP {error.code} for the search") from error

        except (urllib.error.URLError, OSError) as error:

            raise SourcegraphError(f"Could not reach {self.base_url}: {error}") from error

        except http.client.HTTPException as error:

            # IncompleteRead and friends: the event stream was cut off mid-response
            raise SourcegraphError(
                f"The response from {self.base_url} was cut off ({type(error).__name__}); try again."
            ) from error

        except ValueError as error:

            # a malformed SOURCEGRAPH_URL, or a response that cannot be decoded
            raise SourcegraphError(f"Could not read a Sourcegraph response from {self.base_url!r}: {error}") from error

    # --------------------------------------------------------
    # Search
    # --------------------------------------------------------

    def search(self, query, display=20, pattern_type="keyword"):
        """
        Run one query. Returns {"query", "results", "match_count",
        "duration_ms", "limit_hit", "alerts", "url"} where `results` are
        evidence-shaped dicts in Sourcegraph's ranking order.
        """

        cache_key = (self.base_url, query, display, pattern_type)

        cached = _cache.get(cache_key)

        if cached is not None:

            return cached

        started = time.perf_counter()

        # display counts files for the caller, but Sourcegraph's display and
        # count: count matching lines: fetch count_limit lines, keep `display` files
        events = parse_sse(self._fetch(query, self.count_limit(display), pattern_type))

        if not any(event == "done" for event, _ in events):

            raise SourcegraphError("Sourcegraph stream ended without a 'done' event (truncated response)")

        results = []

        progress = {}

        alerts = []

        for event, data in events:

            if event == "matches" and isinstance(data, list):

                for match in data:

                    results.extend(normalise_match(match, self.base_url))

            elif event == "progress" and isinstance(data, dict):

                progress = data

            elif event == "alert" and isinstance(data, dict):

                alerts.append(data.get("title") or data.get("description") or str(data))

        limit_hit, skipped = limit_and_skipped(progress, self.count_limit(display))

        # more files matched than are shown
        limit_hit = limit_hit or len(results) > display

        result = {
            "query": query,
            "results": results[:display],
            "match_count": progress.get("matchCount", len(results)),
            "duration_ms": progress.get("durationMs", round((time.perf_counter() - started) * 1000)),
            # more matches exist than were asked for (display or count: limit)
            "limit_hit": limit_hit,
            # e.g. "shard-timeout" when the server hit the timeout: reasons
            # why results may be missing, useful to judge a throttled public
            # instance (match-limit reasons are folded into limit_hit)
            "skipped": skipped,
            "alerts": alerts,
            "url": f"{self.base_url}/search?{urllib.parse.urlencode({'q': query, 'patternType': pattern_type})}",
        }

        _cache.set(cache_key, result)

        return result


_client = None


def get_client():

    global _client

    if _client is None:

        _client = SourcegraphClient()

    return _client


def search_question(question, k=10, client=None, repo=None, rev=None, llm_complete=None, max_attempts=None):
    """
    Formulate queries for a question and run them until one returns
    results, at most `max_attempts` of them (default MAX_ATTEMPTS, env
    SOURCEGRAPH_MAX_ATTEMPTS). With `llm_complete`, the LLM-written query
    is tried first and counts as one attempt.

    Returns {"question", "formulation", "attempts", "query", "results",
    "match_count", "duration_ms", "limit_hit", "skipped", "url", "warning"}.
    """

    client = client or get_client()

    formulation = formulate_query(question, repo, rev)

    queries = list(formulation["queries"])

    if llm_complete is not None:

        llm_query = formulate_query_llm(question, llm_complete, repo, rev)

        if llm_query and llm_query not in queries:

            queries.insert(0, llm_query)

    limit = max(1, MAX_ATTEMPTS if max_attempts is None else int(max_attempts))

    untried = len(queries[limit:])

    attempts = []

    last = None

    for query in queries[:limit]:

        last = client.search(query, display=k)

        attempts.append({"query": query, "match_count": last["match_count"]})

        if last["results"]:

            break

    if last is None:

        raise SourcegraphError("No query could be formulated")

    warning = None

    unknown_repo = any("no repositories found" in str(alert).lower() for alert in last.get("alerts") or [])

    if not last["results"] and unknown_repo:

        warning = (f"sourcegraph.com does not index {repo or 'this repository'} (it answered \"No repositories found\"), "
                   "so Code Search cannot cover this code base there; Ask and the hub's own search still do.")

    elif not last["results"] and untried:

        warning = (f"Sourcegraph found nothing for the first {len(attempts)} queries "
                   f"({untried} more were not tried, SOURCEGRAPH_MAX_ATTEMPTS={limit}); try different identifiers.")

    elif not last["results"]:

        warning = "Sourcegraph found nothing for these queries; try different identifiers."

    elif last.get("alerts"):

        warning = "; ".join(last["alerts"])

    return {
        "question": question,
        "formulation": formulation,
        "attempts": attempts,
        "query": last["query"],
        "results": last["results"][:k],
        "match_count": last["match_count"],
        "duration_ms": last["duration_ms"],
        "limit_hit": last["limit_hit"],
        "skipped": last.get("skipped", []),
        "url": last["url"],
        "warning": warning,
        # sourcegraph.com does not have this repository: the API falls back to the hub's own index (local_search)
        "unknown_repo": bool(unknown_repo and not last["results"]),
        # nothing found because sourcegraph.com gave up (an unindexed old commit is searched live): the API also
        # falls back to the hub's own index then
        "timed_out": bool(not last["results"] and any("timeout" in str(r).lower() for r in last.get("skipped") or [])),
    }
