"""local_search: Code Search over the hub's own index for repositories sourcegraph.com lacks."""

import local_search


def rows(*chunks):
    """ChromaDB-style rows from (id, document, metadata) tuples."""
    return {"ids": [c[0] for c in chunks], "documents": [c[1] for c in chunks], "metadatas": [c[2] for c in chunks]}


LOGIN = ("c1", "def login(self) -> dict:\n    \"\"\"Login URL.\"\"\"\n    return {}",
         {"source": "src/backend/app/users/auth.py", "start_line": 47, "type": "method", "class": "Auth", "method": "login"})
DOC = ("c2", "# Users\nCall login_required on every endpoint.",
       {"source": "docs/users.md", "start_line": 1, "type": "file"})
REQUIRED = ("c3", "async def login_required(request):\n    return user",
            {"source": "src/backend/app/users/user_deps.py", "start_line": 51, "type": "function"})


def test_identifiers_are_searched_before_keywords():
    assert local_search.search_terms("where is login_required defined")[0] == "login_required"
    assert "login" in local_search.search_terms("Auth::login handles what?")


def test_keywords_get_a_capitalised_variant_and_short_words_are_dropped():
    terms = local_search.search_terms("how are drone flight plans uploaded")
    assert "flight" in terms and "Flight" in terms
    assert len(terms) <= local_search.MAX_TERMS
    assert all(len(t) >= 3 for t in terms)


def test_results_have_real_line_numbers_and_github_links(monkeypatch):
    searched = []

    def get_rows(term):
        searched.append(term)
        return rows(LOGIN)

    data = local_search.search_index("where is the login method", "drone_tm", k=5, get_rows=get_rows)

    assert searched and data["engine"] == "index"
    first = data["results"][0]
    assert first["file"] == "src/backend/app/users/auth.py"
    assert first["start_line"] == 47 and first["content"].startswith("47: def login")
    assert first["repository"] == "github.com/hotosm/drone-tm"
    assert first["url"].startswith("https://github.com/hotosm/drone-tm/blob/") and first["url"].endswith("#L47")
    assert first["class"] == "Auth" and first["method"] == "login"


def test_definitions_rank_before_documents_and_more_terms_win():
    # one term: the method outranks the document that also mentions it
    data = local_search.search_index("login", "drone_tm", get_rows=lambda term: rows(DOC, LOGIN))
    assert [r["file"] for r in data["results"]] == ["src/backend/app/users/auth.py", "docs/users.md"]

    # two identifiers: a chunk that contains both ranks first
    by_term = {"login_required": rows(REQUIRED), "UserDeps": rows(LOGIN, REQUIRED)}
    data = local_search.search_index("login_required() in UserDeps", "drone_tm",
                                     get_rows=lambda term: by_term.get(term, rows()))
    assert data["results"][0]["file"] == "src/backend/app/users/user_deps.py"


def test_k_limits_results_and_sets_limit_hit():
    many = rows(*[(f"c{i}", "login here", {"source": f"f{i}.py", "start_line": 1, "type": "method"}) for i in range(4)])

    data = local_search.search_index("login", "field_tm", k=2, get_rows=lambda term: many)

    assert len(data["results"]) == 2 and data["match_count"] == 4 and data["limit_hit"] is True


def test_no_match_and_unpinned_repository():
    assert local_search.search_index("login", "self", get_rows=lambda term: {})["results"] == []
    name, commit = local_search.repository_name("self")
    assert commit == ""
    assert local_search.blob_url(name, commit, "rag/app.py", 3).endswith("/blob/HEAD/rag/app.py#L3")
