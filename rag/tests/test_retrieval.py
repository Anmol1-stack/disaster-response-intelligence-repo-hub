import pytest
import retrieval
from retrieval import (
    apply_llm_order,
    build_result,
    detect_filename,
    extract_question_words,
    hybrid_rank,
    normalize_identifier,
)


def metadata(**overrides):
    base = {
        "source": "src/Example.php",
        "filename": "Example.php",
        "namespace": "Ushahidi\\Core",
        "class": "",
        "class_kind": "class",
        "method": "",
        "type": "method",
        "abstract": False,
        "start_line": 1,
        "end_line": 10,
        "calls": "",
        "parameter_types": "",
        "assignments": "",
    }
    base.update(overrides)
    return base


def test_normalize_identifier():
    assert normalize_identifier("FetchDataSourceQueryHandler") == [
        "fetch", "data", "source", "query", "handler",
    ]
    assert normalize_identifier("getSource") == ["get", "source"]
    assert normalize_identifier("SMSSyncController") == ["sms", "sync", "controller"]
    assert normalize_identifier("contact_search-fields") == ["contact", "search", "fields"]
    assert normalize_identifier("Ushahidi\\Core\\Usecase") == ["ushahidi", "core", "usecase"]
    assert normalize_identifier(None) == []


def test_question_words_split_identifiers_and_drop_stopwords():
    words = extract_question_words("Where is verifyEntityLoaded implemented?")

    assert "verifyentityloaded" in words
    assert {"verify", "entity", "loaded", "implemented"} <= words
    assert "where" not in words and "is" not in words


def test_detect_filename():
    assert detect_filename("Show me FetchDataSourceQueryHandler.php") == "FetchDataSourceQueryHandler.php"
    assert detect_filename("where is the map pin logic") is None


def test_exact_identifier_beats_slightly_closer_vector():
    words = extract_question_words("Show me the code for the UpdateUsecase class.")

    unrelated = build_result("...", metadata(source="a.php", **{"class": "X"}, method="other"), 0.20, 1, words)
    exact = build_result(
        "...", metadata(source="UpdateUsecase.php", filename="UpdateUsecase.php", **{"class": "UpdateUsecase"}, method="interact"),
        0.24, 2, words,
    )

    ranked = hybrid_rank([unrelated, exact])

    assert ranked[0]["source"] == "UpdateUsecase.php"
    assert exact["exact_identifier_score"] >= 1


def test_semantic_similarity_still_matters_without_lexical_evidence():
    words = extract_question_words("how are incoming text messages stored")

    far = build_result("...", metadata(source="far.php"), 0.60, 2, words)
    near = build_result("...", metadata(source="near.php"), 0.30, 1, words)

    assert hybrid_rank([far, near])[0]["source"] == "near.php"


def test_implementation_preferred_over_declaration():
    words = extract_question_words("verify entity loaded")

    declaration = build_result("...", metadata(source="decl.php", abstract=True, method="verifyEntityLoaded"), 0.30, 1, words)
    implementation = build_result("...", metadata(source="impl.php", abstract=False, method="verifyEntityLoaded"), 0.30, 2, words)

    assert implementation["implementation_score"] == 1
    assert declaration["implementation_score"] == 0
    assert hybrid_rank([declaration, implementation])[0]["source"] == "impl.php"


def test_apply_llm_order_never_drops_results():
    results = [{"id": i} for i in range(1, 6)]

    # Duplicates, out-of-range numbers and missing positions
    reordered = apply_llm_order(results, [3, 3, 9, 1, 0])

    assert [r["id"] for r in reordered] == [3, 1, 2, 4, 5]


def test_apply_llm_order_with_empty_order_keeps_hybrid_order():
    results = [{"id": i} for i in range(1, 4)]
    assert apply_llm_order(results, []) == results


# ---- lexical (BM25) candidates ----------------------------------------

def test_tokenize_splits_identifiers_and_stems_consistently():
    assert retrieval.tokenize("PostAuthorizer checks permissions") == ["post", "authorizer", "check", "permission"]
    assert retrieval.stem("created") == retrieval.stem("creates") == retrieval.stem("creating") == retrieval.stem("create")
    assert retrieval.tokenize("the is of") == []            # stopwords only


def test_lexical_index_ranks_rare_matching_terms_first():
    index = retrieval.LexicalIndex(
        ["a", "b", "c"],
        [
            "class PostPolicy { function create() { return $this->hasPermission('Manage Posts'); } }",
            "class PostRepository { function get($id) { return $this->db->find($id); } }",
            "class Acl { function hasPermission($user, $permission) { return in_array($permission, $user->permissions); } }",
        ],
    )

    hits = index.search("Where is the permission to create a post checked?", k=2)

    assert [chunk_id for chunk_id, _ in hits] == ["a", "c"]
    assert all(score > 0 for _, score in hits)
    assert index.search("nothing matches zzz") == []


def test_cosine_distance():
    assert retrieval.cosine_distance([1, 0], [1, 0]) == pytest.approx(0.0)
    assert retrieval.cosine_distance([1, 0], [0, 1]) == pytest.approx(1.0)
    assert retrieval.cosine_distance([0, 0], [1, 1]) == 1.0


def test_search_adds_lexical_candidates_the_vector_search_missed(monkeypatch):
    """A chunk the vector search never returns can still reach the hybrid list."""

    class FakeCollection:
        def __init__(self):
            self.docs = {
                "v1": ("File: src/A.php\nClass: A\nMethod: run\n\nreturn 1;", {"source": "src/A.php", "filename": "A.php", "class": "A", "method": "run", "type": "method"}, [1.0, 0.0]),
                "lex": ("File: src/PostPolicy.php\nClass: PostPolicy\nMethod: create\n\nhasPermission('Manage Posts')", {"source": "src/PostPolicy.php", "filename": "PostPolicy.php", "class": "PostPolicy", "method": "create", "type": "method"}, [0.9, 0.4358899]),
            }

        def count(self):
            return 2

        def query(self, query_embeddings, n_results, where=None):
            return {"ids": [["v1"]], "documents": [[self.docs["v1"][0]]], "metadatas": [[self.docs["v1"][1]]], "distances": [[0.1]]}

        def get(self, ids=None, include=None):
            ids = ids or list(self.docs)
            return {
                "ids": ids,
                "documents": [self.docs[i][0] for i in ids],
                "metadatas": [self.docs[i][1] for i in ids],
                "embeddings": [self.docs[i][2] for i in ids],
            }

    monkeypatch.setattr(retrieval.config, "LEXICAL_CANDIDATES", 15)

    retriever = retrieval.Retriever.__new__(retrieval.Retriever)
    retriever.collection = FakeCollection()
    retriever.lexical = retrieval.LexicalIndex(["v1", "lex"], [retriever.collection.docs["v1"][0], retriever.collection.docs["lex"][0]])
    retriever.embed_question = lambda question: [1.0, 0.0]

    result = retriever.search("Where is the permission to create a post checked?", use_llm=False)

    assert [r["id"] for r in result["semantic"]] == ["v1"]                  # vector list untouched
    assert {r["id"] for r in result["hybrid"]} == {"v1", "lex"}            # keyword hit merged in
    lexical = next(r for r in result["hybrid"] if r["id"] == "lex")
    assert lexical["lexical"] is True and lexical["semantic_rank"] == retrieval.CANDIDATES + 1
    assert lexical["distance"] == pytest.approx(0.1, abs=1e-6)              # real cosine distance
    assert result["hybrid"][0]["id"] == "lex"                               # equal distance: identifier bonuses win


def test_lexical_candidates_are_off_by_default(monkeypatch):
    monkeypatch.setattr(retrieval.config, "LEXICAL_CANDIDATES", 0)

    class Collection:
        def query(self, **kwargs):
            return {"ids": [["v1"]], "documents": [["x"]], "metadatas": [[{"source": "a.php"}]], "distances": [[0.2]]}

        def get(self, **kwargs):
            raise AssertionError("the keyword index must not be used when disabled")

    retriever = retrieval.Retriever.__new__(retrieval.Retriever)
    retriever.collection = Collection()
    retriever.lexical = None
    retriever.embed_question = lambda question: [1.0]

    assert [r["id"] for r in retriever.search("anything", use_llm=False)["hybrid"]] == ["v1"]


# ---- multi-repo / ablation plumbing (2026-10-21) ------------------------

def test_detect_filename_and_strip_extension_are_language_aware():
    assert detect_filename("what does retrieval.py do") == "retrieval.py"
    assert detect_filename("open README.md and script.js") == "README.md"
    assert retrieval.strip_extension("Retriever.php") == "Retriever"
    assert retrieval.strip_extension("retrieval.py") == "retrieval"
    assert retrieval.strip_extension("Makefile") == "Makefile"

    words = extract_question_words("where is retrieval implemented")
    scored = retrieval.score_candidate(words, "def search(): pass", {"filename": "retrieval.py", "class": "", "method": "", "type": "function", "abstract": False}, 0.3)
    assert scored["exact_identifier_score"] == 1            # "retrieval" from retrieval.py


def test_build_where_combines_filters_with_and():
    assert retrieval.build_where() is None
    assert retrieval.build_where(repo="self") == {"repo": "self"}
    assert retrieval.build_where(include_docs=False) == {"type": {"$ne": "doc"}}
    assert retrieval.build_where(filename="a.php", repo="ushahidi", include_docs=False) == {
        "$and": [{"filename": "a.php"}, {"repo": "ushahidi"}, {"type": {"$ne": "doc"}}],
    }


def test_search_repo_filter_and_include_docs(fake_retriever):
    everything = fake_retriever.search("post repository", use_llm=False)
    assert {r["repo"] for r in everything["semantic"]} == {"ushahidi", "self"}
    assert everything["semantic"][0]["repo"] == "ushahidi"             # legacy row without key -> default repo
    assert everything["llm_used"] is False and everything["llm_model"] is None
    assert {"retrieval_ms", "rerank_ms", "embed_ms", "query_ms"} <= set(everything["timings"])

    only_self = fake_retriever.search("post repository", use_llm=False, repo="self")
    assert {r["repo"] for r in only_self["semantic"]} == {"self"}
    assert all(r["id"].startswith("self:") for r in only_self["semantic"])

    no_docs = fake_retriever.search("post repository", use_llm=False, include_docs=False)
    assert all(r["type"] != "doc" for r in no_docs["semantic"])
    assert len(no_docs["semantic"]) == 4

    # Row "0" is a legacy chunk without a "repo" key: a where-filter can never
    # match a missing key (hence tools/tag_repo.py), so only "2" qualifies here
    both = fake_retriever.search("post repository", use_llm=False, repo="ushahidi", include_docs=False)
    assert [r["id"] for r in both["semantic"]] == ["2"]


def test_search_filename_filter_is_combined_with_repo(fake_retriever):
    result = fake_retriever.search("what is in PostRepository.php", use_llm=False, repo="ushahidi")
    assert {r["source"] for r in result["semantic"]} == {"src/PostRepository.php"}

    # A filename that does not exist in the repo falls back to the whole repo
    fallback = fake_retriever.search("what is in Missing.php", use_llm=False, repo="self")
    assert {r["repo"] for r in fallback["semantic"]} == {"self"}


def test_search_candidates_and_query_instruction_plumbing(fake_retriever):
    two = fake_retriever.search("anything", use_llm=False, candidates=2)
    assert len(two["semantic"]) == 2
    assert [r["semantic_rank"] for r in two["semantic"]] == [1, 2]

    fake_retriever.search("plain", use_llm=False, use_query_instruction=False)
    assert fake_retriever.embeddings[-1] == ("plain", False)

    fake_retriever.search("default", use_llm=False)
    assert fake_retriever.embeddings[-1] == ("default", None)


def test_search_forwards_model_to_rerank_and_reports_llm_model(fake_retriever, monkeypatch):
    import sys
    import types

    calls = []
    fake_llm = types.ModuleType("llm")

    def rerank(question, results, model=None, allow_local=False):
        calls.append((question, len(results), model))
        return [2, 1]

    fake_llm.rerank = rerank
    fake_llm.last_model = lambda: "openai/gpt-oss-20b"
    monkeypatch.setitem(sys.modules, "llm", fake_llm)

    result = fake_retriever.search("post repository", use_llm=True, model="openai/gpt-oss-20b", rerank_top_k=3)

    assert calls == [("post repository", 3, "openai/gpt-oss-20b")]
    assert result["llm_used"] is True
    assert result["llm_model"] == "openai/gpt-oss-20b"
    assert result["final"][0] == result["hybrid"][1]                 # reordered top-3, rest appended
    assert result["final"][3:] == result["hybrid"][3:]


def test_search_without_model_calls_legacy_rerank_signature(fake_retriever, monkeypatch):
    import sys
    import types

    fake_llm = types.ModuleType("llm")
    fake_llm.rerank = lambda question, results: None               # old two-argument signature, no last_model
    monkeypatch.setitem(sys.modules, "llm", fake_llm)

    result = fake_retriever.search("post repository", use_llm=True)
    assert result["llm_used"] is False and result["llm_model"] is None


def test_get_chunk_returns_full_result_or_none(fake_retriever):
    chunk = fake_retriever.get_chunk("self:0")

    assert chunk["id"] == "self:0" and chunk["repo"] == "self" and chunk["source"] == "rag/retrieval.py"
    assert chunk["content"].startswith("def search")
    assert chunk["score"] == 0 and chunk["similarity"] == 0 and chunk["identifier_matches"] == []
    assert {"class", "class_kind", "method", "type", "start_line", "end_line", "exact_identifier_score",
            "code_matches", "structural_matches", "implementation_score", "semantic_rank", "distance"} <= set(chunk)
    assert fake_retriever.get_chunk("nope") is None
    assert fake_retriever.get_chunk(None) is None


def test_find_chunk_prefers_the_narrowest_covering_chunk(fake_retriever):
    assert fake_retriever.find_chunk("ushahidi", "src/PostRepository.php", 25)["id"] == "2"
    assert fake_retriever.find_chunk(None, "src/PostRepository.php", 12)["id"] == "0"
    # Nothing covers line 38 in rag/retrieval.py (5-30, 40-42): the closest start wins
    assert fake_retriever.find_chunk("self", "rag/retrieval.py", 38)["id"] == "self:2"
    assert fake_retriever.find_chunk("self", "rag/retrieval.py", 2)["id"] == "self:0"
    # A bare file name works too, and the repo filter is honoured
    assert fake_retriever.find_chunk("self", "retrieval.py", 41)["id"] == "self:2"
    assert fake_retriever.find_chunk("ushahidi", "rag/retrieval.py", 5) is None
    assert fake_retriever.find_chunk("self", "", 5) is None


def test_stats_reports_repos_store_and_weights(fake_retriever, monkeypatch):
    monkeypatch.setattr(retrieval.config, "DEFAULT_REPO", "ushahidi")
    stats = fake_retriever.stats()

    assert stats["chunks"] == 6
    assert stats["vector_store"] == "chroma"
    assert stats["weights"] == retrieval.WEIGHTS
    assert stats["default_repo"] == "ushahidi"
    assert stats["repos"]["ushahidi"]["chunks"] == 3                   # includes the untagged legacy row
    assert stats["repos"]["ushahidi"]["commit"] == "78f81b4b"
    assert stats["repos"]["ushahidi"]["url"] == "https://github.com/ushahidi/platform"
    assert stats["repos"]["self"] == {
        "chunks": 3, "commit": "abc1234", "url": retrieval.config.REPOS["self"]["url"],
        "languages": ["python", "markdown"], "path": str(retrieval.config.REPOS["self"]["path"]),
    }
    assert stats["by_type"] == {"method": 3, "doc": 2, "function": 1}


def test_use_store_switches_to_faiss_and_back(fake_retriever):
    pytest.importorskip("faiss")

    fake_retriever.use_store("faiss")
    assert fake_retriever.vector_store == "faiss" and fake_retriever.store is fake_retriever._faiss
    faiss_result = fake_retriever.search("post repository", use_llm=False, repo="self", include_docs=False)
    assert [r["id"] for r in faiss_result["semantic"]] == ["self:0", "self:2"]
    assert fake_retriever.stats()["vector_store"] == "faiss"

    fake_retriever.use_store("chroma")
    assert fake_retriever.store is None
    chroma_result = fake_retriever.search("post repository", use_llm=False, repo="self", include_docs=False)
    assert [r["id"] for r in chroma_result["semantic"]] == [r["id"] for r in faiss_result["semantic"]]
    assert fake_retriever._faiss is not None                        # cached, built once

    with pytest.raises(ValueError):
        fake_retriever.use_store("pinecone")


def test_lexical_candidates_respect_repo_and_docs_filters(fake_retriever, monkeypatch):
    monkeypatch.setattr(retrieval.config, "LEXICAL_CANDIDATES", 5)
    rows = fake_retriever.collection.get(include=["documents"])
    fake_retriever.lexical = retrieval.LexicalIndex(rows["ids"], rows["documents"])

    result = fake_retriever.search("README hub", use_llm=False, repo="ushahidi", candidates=1, include_docs=False)
    assert all(r["repo"] == "ushahidi" and r["type"] != "doc" for r in result["hybrid"])
    extras = [r for r in result["hybrid"] if r.get("lexical")]
    assert all(r["semantic_rank"] > 1 for r in extras)
