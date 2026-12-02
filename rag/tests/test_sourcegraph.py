from pathlib import Path

import pytest

import config
import sourcegraph
from sourcegraph import (
    SourcegraphClient,
    SourcegraphError,
    extract_identifiers,
    extract_phrases,
    formulate_query,
    formulate_query_llm,
    normalise_match,
    parse_sse,
    repo_filter,
    scope_filter,
    search_question,
    web_url,
)


FIXTURES = Path(__file__).parent / "fixtures" / "sourcegraph"

REPO = "repo:^github\\.com/ushahidi/platform$@" + config.USHAHIDI_COMMIT


def fixture(name):
    return (FIXTURES / name).read_text(encoding="utf-8")


class FakeClient(SourcegraphClient):
    """Serves the recorded sourcegraph.com responses instead of the network."""

    def __init__(self):
        super().__init__(base_url="https://sourcegraph.com", token="", timeout=1)
        self.queries = []

    def _fetch(self, query, display, pattern_type):
        self.queries.append(query)
        if "zzqq" in query or "nothing" in query:
            return fixture("empty.sse")
        if "type:symbol" in query:
            return fixture("symbol_verifyEntityLoaded.sse")
        if "type:path" in query:
            return fixture("path_twilio.sse")
        if "patterntype:regexp" in query:
            return fixture("regexp_isAllowed.sse")
        return fixture("content_verifyEntityLoaded.sse")


@pytest.fixture(autouse=True)
def clear_cache():
    sourcegraph._cache.clear()
    yield
    sourcegraph._cache.clear()


# ------------------------------------------------------------
# SSE parsing and normalisation
# ------------------------------------------------------------

def test_parse_sse_keeps_event_order_and_decodes_json():
    events = parse_sse("event: filters\ndata: [1, 2]\n\nevent: progress\ndata: {\"done\": true}\n\nevent: done\ndata: {}\n\n")

    assert [e for e, _ in events] == ["filters", "progress", "done"]
    assert events[0][1] == [1, 2]
    assert events[1][1] == {"done": True}


def test_parse_sse_joins_multiline_data_and_crlf():
    events = parse_sse("event: matches\r\ndata: [{\"a\":\r\ndata: 1}]\r\n\r\n")

    assert events == [("matches", [{"a": 1}])]


def test_content_match_lines_become_one_based():
    client = FakeClient()

    result = client.search(REPO + " verifyEntityLoaded", display=5)

    first = result["results"][0]

    assert first["file"] == "src/Ushahidi/Core/Usecase/Concerns/VerifyEntityLoaded.php"
    assert first["type"] == "content"
    # Sourcegraph reports lineNumber 21 for "trait VerifyEntityLoaded" (0-based)
    assert "22: trait VerifyEntityLoaded" in first["content"]
    assert first["start_line"] <= 22 <= first["end_line"]
    assert first["url"].startswith("https://sourcegraph.com/github.com/ushahidi/platform@78f81b4be6c9/-/blob/")
    assert result["match_count"] == 59
    assert result["limit_hit"] is True
    assert result["skipped"] == []          # only the display limit was hit
    assert "patternType=keyword" in result["url"]


def test_symbol_match_keeps_kind_container_and_link():
    client = FakeClient()

    result = client.search(REPO + " type:symbol verifyEntityLoaded", display=5)

    symbols = [r for r in result["results"] if r["type"].startswith("symbol:")]

    assert symbols, "symbol fixture produced no symbol results"
    first = symbols[0]
    assert first["type"] == "symbol:function"
    assert first["method"] == "verifyEntityLoaded"
    assert first["class"]  # container class, e.g. GetSetEntityTrait
    assert first["start_line"] == first["end_line"] >= 1
    assert first["url"].startswith("https://sourcegraph.com/github.com/ushahidi/platform@78f81b4/-/blob/")


def test_path_match():
    client = FakeClient()

    result = client.search(REPO + " type:path DataSource/Twilio", display=5)

    files = [r["file"] for r in result["results"]]

    assert "src/Ushahidi/DataSource/Twilio/TwilioController.php" in files
    assert all(r["type"] == "path" for r in result["results"])


def test_empty_result_is_not_an_error():
    client = FakeClient()

    result = client.search(REPO + " zzqqxxnomatch123", display=5)

    assert result["results"] == []
    assert result["match_count"] == 0


def test_truncated_stream_raises():
    client = FakeClient()
    client._fetch = lambda *a: "event: matches\ndata: []\n\n"

    with pytest.raises(SourcegraphError, match="done"):
        client.search(REPO + " x")


def test_search_results_are_cached():
    client = FakeClient()

    client.search(REPO + " verifyEntityLoaded")
    client.search(REPO + " verifyEntityLoaded")

    assert len(client.queries) == 1


def test_normalise_match_uses_chunk_matches_when_no_line_matches():
    match = {
        "type": "content", "path": "a.php", "repository": "github.com/x/y", "commit": "abc123abc123abc",
        "chunkMatches": [{"content": "foo\nbar\n", "contentStart": {"line": 9}, "ranges": []}],
    }

    [result] = normalise_match(match, "https://sg")

    assert result["start_line"] == 10 and result["end_line"] == 11
    assert result["content"] == "10: foo\n11: bar"
    assert result["url"] == "https://sg/github.com/x/y@abc123abc123/-/blob/a.php?L10"


def test_web_url_without_commit_or_line():
    assert web_url("https://sg", "github.com/x/y", "", "a.php") == "https://sg/github.com/x/y/-/blob/a.php"


def test_effective_query_adds_count_and_timeout_once():
    client = SourcegraphClient(base_url="https://sg", token="", timeout=20)

    # count: counts matching LINES, display counts FILES: the client asks for far more matches than files
    assert client.effective_query("repo:x foo", 10) == "repo:x foo count:500 timeout:15s"
    assert client.effective_query("repo:x foo", 800) == "repo:x foo count:800 timeout:15s"
    assert client.effective_query("repo:x foo count:all timeout:3s", 10) == "repo:x foo count:all timeout:3s"


def test_token_header_only_when_configured(monkeypatch):
    seen = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b"event: done\ndata: {}\n\n"

    def fake_urlopen(request, timeout):
        seen["auth"] = request.get_header("Authorization")
        seen["url"] = request.full_url
        return Response()

    monkeypatch.setattr(sourcegraph.urllib.request, "urlopen", fake_urlopen)

    SourcegraphClient(base_url="https://sg", token="").search("q1")
    assert seen["auth"] is None

    SourcegraphClient(base_url="https://sg", token="abc").search("q2")
    assert seen["auth"] == "token abc"
    assert "count%3A500" in seen["url"] and "display=500" in seen["url"] and "timeout%3A" in seen["url"]


# ------------------------------------------------------------
# Query formulation
# ------------------------------------------------------------

def test_repo_filter_is_pinned_to_the_indexed_commit():
    assert repo_filter() == REPO
    assert repo_filter("github.com/a/b", "") == "repo:^github\\.com/a/b$"


def test_identifier_extraction():
    assert extract_identifiers("What does EntityExists::exists() define?") == ["EntityExists", "exists"]
    assert extract_identifiers("Where is verifyEntityLoaded declared abstract?") == ["verifyEntityLoaded"]
    assert extract_identifiers("Show me the code for the UpdateUsecase class.") == ["UpdateUsecase"]
    assert extract_identifiers("How does the system check whether a user has Manage Posts permission?") == []
    assert extract_identifiers("What is in post_repository.php?") == []
    assert extract_identifiers("where is incoming SMS report parsed") == []


@pytest.mark.parametrize("question, intent, first_query_contains", [
    ("Where is the EntityExists contract defined?", "definition", "type:symbol EntityExists"),
    ("Which use cases call verifyEntityLoaded?", "usage", " verifyEntityLoaded"),
    ("Which classes implement the EntityExists contract?", "usage", " EntityExists"),
    ("Show me the code for the UpdateUsecase class.", "definition", "type:symbol UpdateUsecase"),
    ("How does the CreateSetPost usecase work?", "definition", "type:symbol CreateSetPost"),
    ("Where are the V5 API routes for posts defined?", "path", "type:path routes"),
    ("Where is an incoming SMS report parsed?", "keywords", "incoming sms report parsed"),
    ("Show me FetchDataSourceQueryHandler.php", "path", "type:path FetchDataSourceQueryHandler.php"),
])
def test_formulation_rules(question, intent, first_query_contains):
    formulation = formulate_query(question)

    assert formulation["intent"] == intent
    assert formulation["queries"][0].startswith(REPO + " " + scope_filter() + " ")
    assert first_query_contains in formulation["queries"][0], formulation["queries"]


def test_scope_filter_matches_the_indexed_directories():
    assert scope_filter() == "file:^(app|bootstrap|config|docs|routes|src)/"


def test_scope_filter_uses_the_searched_repository_folders():
    # before 2026-11-02 every repository got Ushahidi's folders, which left the Tasking Manager's backend/ out
    assert scope_filter("github.com/hotosm/tasking-manager") == "file:^(backend|docs)/"
    assert scope_filter("github.com/hotosm/drone-tm") == "file:^(docs|src/backend)/"
    assert scope_filter("github.com/someone/unknown") == scope_filter()


def test_a_repository_sourcegraph_does_not_index_gets_a_clear_warning():
    class UnknownRepository(CountingClient):
        def search(self, query, display=20, pattern_type="keyword"):
            reply = super().search(query, display, pattern_type)
            reply["alerts"] = ["No repositories found"]
            return reply

    result = search_question("where is lock_task", k=5, client=UnknownRepository(), repo="github.com/hotosm/drone-tm")

    assert result["results"] == []
    assert "sourcegraph.com does not index github.com/hotosm/drone-tm" in result["warning"]


def test_capitalised_phrases_become_exact_searches():
    assert extract_phrases("How does the system check whether a user has Manage Posts permission?") == ["Manage Posts"]
    assert extract_phrases("Show me the code") == []

    formulation = formulate_query("How does the system check whether a user has Manage Posts permission?")

    assert formulation["intent"] == "keywords"
    assert formulation["queries"][0].endswith('"Manage Posts"')
    assert formulation["queries"][1].endswith("check user manage posts")


def test_generic_words_are_not_search_terms():
    keywords = formulate_query("Which repository method is used to load an entity before verification?")["keywords"]

    assert "method" not in keywords
    assert keywords[:3] == ["repository", "load", "entity"]


def test_usage_questions_do_not_start_with_symbol_search():
    queries = formulate_query("Which use cases call verifyEntityLoaded?")["queries"]

    assert "type:symbol" not in queries[0]
    assert any("type:symbol" in q for q in queries)   # still offered as a fallback


def test_file_mentioned_with_identifier_restricts_the_search():
    formulation = formulate_query("Where is exists() defined in EntityExists.php?")

    assert formulation["file"] == "EntityExists.php"
    assert "file:EntityExists\\.php" in formulation["queries"][0]
    assert "type:symbol" in formulation["queries"][0]


def test_keyword_queries_relax_step_by_step():
    queries = formulate_query("how does the system validate input data before creating a post")["queries"]

    assert queries[0].endswith("validate input data creating")
    assert queries[1].endswith("validate input")
    assert queries[2].endswith("validate")


def test_llm_formulation_enforces_repo_filter():
    assert formulate_query_llm("q", lambda prompt: "type:symbol Foo") == REPO + " type:symbol Foo"
    assert formulate_query_llm("q", lambda prompt: f"```\n{REPO} Bar\n```").endswith("Bar")
    assert formulate_query_llm("q", lambda prompt: "") is None


def test_search_question_falls_back_to_the_next_query():
    client = FakeClient()
    # First query is engineered to hit the empty fixture, the second succeeds
    monkey = {"queries": [REPO + " nothing", REPO + " verifyEntityLoaded"]}
    original = sourcegraph.formulate_query
    sourcegraph.formulate_query = lambda *a, **k: {"intent": "definition", "identifiers": [], "keywords": [], "file": None, "queries": monkey["queries"]}
    try:
        result = search_question("anything", k=5, client=client)
    finally:
        sourcegraph.formulate_query = original

    assert [a["query"] for a in result["attempts"]] == monkey["queries"]
    assert result["query"] == monkey["queries"][1]
    assert result["results"] and result["warning"] is None


def test_search_question_reports_when_everything_is_empty():
    client = FakeClient()

    result = search_question("zzqq nothing", k=5, client=client)

    assert result["results"] == []
    assert "nothing" in result["warning"]


def test_search_question_tries_llm_query_first():
    client = FakeClient()

    result = search_question("Where is verifyEntityLoaded defined?", k=5, client=client,
                             llm_complete=lambda prompt: "type:symbol verifyEntityLoaded")

    assert result["attempts"][0]["query"] == REPO + " type:symbol verifyEntityLoaded"


# ------------------------------------------------------------
# Request amplification: queries per question and the cache are bounded
# ------------------------------------------------------------

class CountingClient:
    """Counts the Sourcegraph requests a question costs; every query comes back empty."""

    def __init__(self):
        self.queries = []

    def search(self, query, display=20, pattern_type="keyword"):
        self.queries.append(query)
        return {"query": query, "results": [], "match_count": 0, "duration_ms": 1, "limit_hit": False,
                "skipped": [], "alerts": [], "url": "https://sg/search"}


SHORT_WORDS = [letter + letter.lower() for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"]

# 500 characters of distinct Capitalised Word pairs ("Aa Bb, Aa Cc, ..."): before
# the caps that was one exact-phrase query each, 71 queries run one after another
PAIRS_QUESTION = ("where is " + ", ".join(f"{a} {b}" for a in SHORT_WORDS for b in SHORT_WORDS if a != b))[:500]


def test_a_question_of_many_phrases_formulates_a_short_list():
    assert len(PAIRS_QUESTION) == 500 and len(extract_phrases(PAIRS_QUESTION)) == 70   # the amplification input

    formulation = formulate_query(PAIRS_QUESTION)
    client = CountingClient()
    search_question(PAIRS_QUESTION, k=5, client=client)

    assert formulation["phrases"] == ["Aa Bb", "Aa Cc"]                  # MAX_PHRASES = 2
    assert len(formulation["queries"]) == 3                              # 2 phrases + the question itself
    assert client.queries == formulation["queries"]


def test_no_question_costs_more_than_max_attempts_requests(monkeypatch):
    # whatever the formulation returns (72 queries, as before the caps), at most 4 are sent
    many = [f"{REPO} zzqq{number}" for number in range(72)]
    monkeypatch.setattr(sourcegraph, "formulate_query", lambda *a, **k: {"queries": many})
    client = CountingClient()

    result = search_question("anything", k=5, client=client)

    assert sourcegraph.MAX_ATTEMPTS == 4
    assert client.queries == many[:4]
    assert [a["query"] for a in result["attempts"]] == many[:4]
    assert "68 more were not tried" in result["warning"] and "SOURCEGRAPH_MAX_ATTEMPTS=4" in result["warning"]


def test_formulated_queries_are_capped(monkeypatch):
    monkeypatch.setattr(sourcegraph, "MAX_PHRASES", 50)       # lift the phrase cap: the list cap still holds

    assert len(formulate_query(PAIRS_QUESTION)["queries"]) == sourcegraph.MAX_QUERIES == 8


def test_max_attempts_can_be_lowered_per_call_and_counts_the_llm_query():
    client = CountingClient()

    search_question("how does the system validate input data before creating a post", k=5, client=client,
                    llm_complete=lambda prompt: "type:symbol validate", max_attempts=2)

    assert len(client.queries) == 2
    assert client.queries[0].endswith("type:symbol validate")  # the LLM query is attempt 1


def test_max_attempts_setting(monkeypatch, capsys):
    monkeypatch.delattr(config, "SOURCEGRAPH_MAX_ATTEMPTS", raising=False)

    monkeypatch.setenv("SOURCEGRAPH_MAX_ATTEMPTS", "2")
    assert sourcegraph._setting_int("SOURCEGRAPH_MAX_ATTEMPTS", 4, minimum=1) == 2

    monkeypatch.setenv("SOURCEGRAPH_MAX_ATTEMPTS", "")
    assert sourcegraph._setting_int("SOURCEGRAPH_MAX_ATTEMPTS", 4, minimum=1) == 4

    for bad in ("0", "-3", "lots"):
        monkeypatch.setenv("SOURCEGRAPH_MAX_ATTEMPTS", bad)
        assert sourcegraph._setting_int("SOURCEGRAPH_MAX_ATTEMPTS", 4, minimum=1) == 4
    assert "SOURCEGRAPH_MAX_ATTEMPTS" in capsys.readouterr().out


def test_benchmark_style_questions_keep_every_fallback():
    # the caps never cut what the 33 benchmark questions need (at most 4 queries, 3 attempts)
    formulation = formulate_query("How does the system check whether a user has Manage Posts permission?")

    assert len(formulation["queries"]) == 4
    assert formulation["queries"][0].endswith('"Manage Posts"')


def test_cache_is_a_bounded_lru():
    cache = sourcegraph._ResultCache(max_entries=3, ttl=60)

    for key in "abc":
        cache.set(key, key.upper())
    assert cache.get("a") == "A"                     # "a" is now the most recently used
    cache.set("d", "D")

    assert len(cache) == 3
    assert cache.get("b") is None                    # the least recently used went first
    assert [cache.get(key) for key in "acd"] == ["A", "C", "D"]


def test_cache_entries_expire():
    cache = sourcegraph._ResultCache(max_entries=3, ttl=-1)
    cache.set("a", "A")

    assert cache.get("a") is None and len(cache) == 0


def test_module_cache_holds_at_most_cache_max_entries(monkeypatch):
    client = FakeClient()

    for number in range(sourcegraph.CACHE_MAX_ENTRIES + 20):
        client.search(f"{REPO} zzqq{number}", display=5)

    assert len(sourcegraph._cache) == sourcegraph.CACHE_MAX_ENTRIES == 256


def test_cache_is_thread_safe():
    import threading

    cache = sourcegraph._ResultCache(max_entries=50, ttl=60)
    errors = []

    def worker(offset):
        try:
            for number in range(500):
                cache.set((offset, number % 70), number)
                cache.get((offset, (number * 7) % 70))
        except Exception as error:  # an unguarded OrderedDict raises under concurrent mutation
            errors.append(error)

    threads = [threading.Thread(target=worker, args=(offset,)) for offset in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == [] and len(cache) == 50


# ------------------------------------------------------------
# A stream cut off mid-response is a SourcegraphError (API 502), not a crash
# ------------------------------------------------------------

def fake_urlopen_reading(read):
    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return read()

    return lambda request, timeout: Response()


def test_incomplete_read_becomes_a_sourcegraph_error(monkeypatch):
    import http.client

    def cut_off():
        raise http.client.IncompleteRead(b"event: matches\ndata: [", 4096)

    monkeypatch.setattr(sourcegraph.urllib.request, "urlopen", fake_urlopen_reading(cut_off))

    with pytest.raises(SourcegraphError, match="cut off"):
        SourcegraphClient(base_url="https://sg", token="").search("q")

    with pytest.raises(SourcegraphError):
        search_question("Where is verifyEntityLoaded defined?", k=5,
                        client=SourcegraphClient(base_url="https://sg", token=""))


def test_dropped_connection_and_bad_url_become_sourcegraph_errors(monkeypatch):
    import http.client

    def dropped():
        raise http.client.RemoteDisconnected("Remote end closed connection without response")

    monkeypatch.setattr(sourcegraph.urllib.request, "urlopen", fake_urlopen_reading(dropped))

    with pytest.raises(SourcegraphError):
        SourcegraphClient(base_url="https://sg", token="").search("q")

    monkeypatch.undo()
    with pytest.raises(SourcegraphError):
        SourcegraphClient(base_url="sourcegraph.example", token="").search("q")   # no scheme: ValueError inside urllib


def test_blank_sourcegraph_url_means_the_public_instance(monkeypatch):
    monkeypatch.setattr(config, "SOURCEGRAPH_URL", "")

    assert SourcegraphClient(token="").base_url == "https://sourcegraph.com"


# ------------------------------------------------------------
# limit_hit: the client's own count: limit is reported as shard-match-limit
# ------------------------------------------------------------

def progress_stream(match_count, *reasons):
    import json as json_module

    skipped = [{"reason": reason, "title": reason, "severity": "info"} for reason in reasons]
    progress = json_module.dumps({"done": True, "matchCount": match_count, "durationMs": 5, "skipped": skipped})
    return f"event: progress\ndata: {progress}\n\nevent: done\ndata: {{}}\n\n"


@pytest.mark.parametrize("match_count, reasons, limit_hit, skipped", [
    (500, ["shard-match-limit"], True, []),                        # the client's own count:500 reached
    (500, ["document-match-limit"], True, []),
    (530, ["shard-match-limit"], True, []),
    (10, ["shard-match-limit"], False, ["shard-match-limit"]),     # fewer than count: genuinely partial
    (500, ["shard-match-limit", "shard-timeout"], True, ["shard-timeout"]),
    (2, ["shard-timeout"], False, ["shard-timeout"]),
    (59, ["display"], True, []),                                   # the recorded fixtures' reason
    (0, [], False, []),
])
def test_limit_hit_and_skipped_reasons(match_count, reasons, limit_hit, skipped):
    client = FakeClient()
    client._fetch = lambda *a: progress_stream(match_count, *reasons)

    result = client.search(f"{REPO} q{match_count}{''.join(reasons)}", display=10)

    assert result["limit_hit"] is limit_hit
    assert result["skipped"] == skipped


# ------------------------------------------------------------
# Identifiers: code-shaped names survive the English stopword list
# ------------------------------------------------------------

@pytest.mark.parametrize("question, identifiers", [
    ("Who calls Post::find()?", ["Post", "find"]),
    ("What does list() return in PostRepository?", ["list", "PostRepository"]),
    ("What does $this->repo->find() return?", ["repo", "find"]),
    ("Where is self::show defined?", ["show"]),
    ("What does e.g. the importer do?", []),
    ("i.e. where are routes?", []),
    ("Where is x->value set?", ["value"]),
])
def test_identifier_stopwords_apply_only_to_bare_words(question, identifiers):
    assert extract_identifiers(question) == identifiers


def test_one_letter_parts_never_become_symbol_queries():
    formulation = formulate_query("What does e.g. the importer do?")

    assert formulation["identifiers"] == []
    assert formulation["intent"] == "keywords"
    assert not any("type:symbol" in query for query in formulation["queries"])
    assert formulation["queries"][0].endswith(" importer")


def test_called_name_that_is_an_english_word_is_searched():
    formulation = formulate_query("Who calls Post::find()?")

    assert formulation["intent"] == "usage"
    assert formulation["queries"][0].endswith(" Post find")


def test_ten_results_means_ten_files_not_ten_matching_lines():
    """The 2026-10-27 bug: display=10 and count:10 both stopped at 10 matching LINES, often 1-2 files. Now 500 lines, 10 files kept."""
    client = FakeClient()
    sent = []
    client._fetch = lambda query, display, pattern_type: sent.append((query, display)) or progress_stream(0)

    client.search(f"{REPO} post permission", display=10)

    query, display = sent[0]
    sent_query = client.effective_query(query, display)      # what _fetch puts on the wire
    assert display == 500 and "count:500" in sent_query and "count:10 " not in sent_query


def test_limit_hit_when_more_files_than_shown():
    client = FakeClient()
    result = client.search(f"{REPO} file:^app post", display=1)    # the recorded fixture returns several files
    assert len(result["results"]) == 1 and result["limit_hit"] is True


class CannedClient:
    """Returns one fixed search answer for every query."""

    def __init__(self, answer):
        self.answer = answer

    def search(self, query, display=10):
        return dict(self.answer, query=query)


def canned(**overrides):
    base = {"results": [], "match_count": 0, "duration_ms": 5, "limit_hit": False, "skipped": [], "alerts": [],
            "url": "https://sourcegraph.com/search"}
    return CannedClient(dict(base, **overrides))


def test_search_question_flags_an_unknown_repository_and_a_timeout():
    unknown = search_question("login", client=canned(alerts=["No repositories found"]), max_attempts=1)
    assert unknown["unknown_repo"] is True and unknown["timed_out"] is False

    slow = search_question("login", client=canned(skipped=["shard-timeout"]), max_attempts=1)
    assert slow["timed_out"] is True and slow["unknown_repo"] is False

    found = search_question("login", client=canned(results=[{"file": "a"}], skipped=["shard-timeout"]), max_attempts=1)
    assert found["timed_out"] is False and found["unknown_repo"] is False
