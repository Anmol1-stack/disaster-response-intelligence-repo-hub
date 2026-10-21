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

    assert client.effective_query("repo:x foo", 10) == "repo:x foo count:10 timeout:15s"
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
    assert "count%3A20" in seen["url"] and "timeout%3A" in seen["url"]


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
