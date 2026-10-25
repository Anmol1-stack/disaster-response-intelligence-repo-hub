"""
Per-repository ingestion, the legacy-row backfill (tools/tag_repo.py) and
check_db.summarize_collection, all against the in-memory FakeCollection
(no Chroma, no torch): the real-database behaviour is covered by
tests/test_integration.py inside the Docker image.
"""

import subprocess

import pytest

import check_db
import config
import ingestion
from tests.fakes import FakeCollection, make_rows
from tools import tag_repo


class FakeModel:
    """Deterministic 3-d "embeddings": one hot per text length modulo 3, L2-normalised."""

    def __init__(self, name=None):
        # ingestion.get_model(name): the embedding model the collection records
        self.name = name
        self.texts = []

    def encode(self, texts, batch_size=32, show_progress_bar=False, normalize_embeddings=True):
        self.texts.extend(texts)
        return [[1.0 if i == len(text) % 3 else 0.0 for i in range(3)] for text in texts]


class FakeClient:
    def __init__(self, collection=None):
        self.collection = collection
        self.created_with = None
        self.deleted = []

    def get_or_create_collection(self, name, metadata=None):
        if self.collection is None:
            self.collection = FakeCollection([], metadata=metadata, name=name)
            self.created_with = metadata
        return self.collection

    def list_collections(self):
        return [config.COLLECTION_NAME] if self.collection is not None else []

    def delete_collection(self, name):
        self.deleted.append(name)
        self.collection = None


@pytest.fixture
def py_repo_config(sample_py_repo, monkeypatch):
    repos = {
        "self": {
            "path": sample_py_repo,
            "url": "https://example.test/self",
            "commit": "deadbee",
            "languages": ["python", "markdown"],
            "include_dirs": {"pkg"},
            "doc_dirs": {"docs", "."},
            "exclude_dirs": {"tests/generated"},
        },
        "ushahidi": {
            "path": sample_py_repo.parent / "sample_repo",
            "url": "https://github.com/ushahidi/platform",
            "commit": config.USHAHIDI_COMMIT,
            "languages": ["php", "markdown"],
            "include_dirs": {"src", "routes"},
            "doc_dirs": {"src"},
            "exclude_dirs": set(),
        },
    }
    monkeypatch.setattr(config, "REPOS", repos)
    return repos


# ---- resolve_commit ----------------------------------------------------------

def test_resolve_commit_pinned_head_and_missing_git(monkeypatch, tmp_path):
    assert ingestion.resolve_commit({"commit": "abc", "path": tmp_path}) == "abc"

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout="e0eaf32\n", stderr=""))
    assert ingestion.resolve_commit({"commit": "HEAD", "path": tmp_path}) == "e0eaf32"

    def fail(*a, **k):
        raise subprocess.CalledProcessError(128, "git")

    monkeypatch.setattr(subprocess, "run", fail)
    assert ingestion.resolve_commit({"commit": "HEAD", "path": tmp_path}) == "unknown"


# ---- ingest_repo ---------------------------------------------------------------

def test_ingest_repo_adds_one_repo_and_is_idempotent(py_repo_config):
    client = FakeClient()
    model = FakeModel()
    messages = []

    summary = ingestion.ingest_repo("self", client=client, model=model, progress=messages.append)

    collection = client.collection
    assert client.created_with["hnsw:space"] == "cosine"
    assert summary["repo"] == "self" and summary["commit"] == "deadbee" and summary["replaced"] == 0
    assert summary["code_files"] == 5 and summary["doc_files"] == 2            # pkg/*.py (no tests/generated), README + docs
    assert summary["chunks"] == collection.count() == summary["total"]
    assert all(chunk_id.startswith("self:") for chunk_id in collection.rows)
    assert sorted(collection.rows)[0] == "self:0"
    metadatas = collection.get(include=["metadatas"])["metadatas"]
    assert {m["repo"] for m in metadatas} == {"self"} and {m["commit"] for m in metadatas} == {"deadbee"}
    # module = code between definitions, class = class bodies outside methods (2026-10-22)
    assert {m["type"] for m in metadatas} == {"method", "function", "file", "doc", "module", "class"}
    assert "README.md" in {m["source"] for m in metadatas}
    assert not any("generated" in m["source"] for m in metadatas)
    # Embeddings come from the embedding text (with the File:/Namespace: header), documents are the raw content
    assert any(text.startswith("File: pkg/dispatcher.py") for text in model.texts)
    assert any(doc.startswith("def dispatch") or "def dispatch" in doc for doc in collection.get(include=["documents"])["documents"])
    assert any("stored" in message for message in messages)

    again = ingestion.ingest_repo("self", client=client, model=model, progress=lambda *_: None)

    assert again["replaced"] == summary["chunks"]
    assert again["chunks"] == summary["chunks"] and collection.count() == summary["chunks"]


def test_ingest_repo_leaves_the_other_repo_untouched(py_repo_config):
    client = FakeClient(FakeCollection(make_rows()))
    before = {chunk_id for chunk_id in client.collection.rows if not chunk_id.startswith("self:")}

    summary = ingestion.ingest_repo("self", client=client, model=FakeModel(), progress=lambda *_: None)

    assert summary["replaced"] == 3                                          # the three old self:* rows
    after = client.collection.rows
    assert before <= set(after)
    assert after["0"][1]["source"] == "src/PostRepository.php"               # legacy row intact
    assert sum(1 for m in client.collection.get(include=["metadatas"])["metadatas"] if m.get("repo") == "self") == summary["chunks"]


def test_ingest_repo_batches_adds(py_repo_config, monkeypatch):
    monkeypatch.setattr(ingestion, "BATCH_SIZE", 4)
    client = FakeClient()
    calls = []
    original_add = FakeCollection.add

    def counting_add(self, ids, embeddings, documents, metadatas):
        calls.append(len(ids))
        return original_add(self, ids, embeddings, documents, metadatas)

    monkeypatch.setattr(FakeCollection, "add", counting_add)

    summary = ingestion.ingest_repo("self", client=client, model=FakeModel(), progress=lambda *_: None)

    assert sum(calls) == summary["chunks"] and max(calls) <= 4 and len(calls) > 1


def test_ingest_repo_errors(py_repo_config, tmp_path):
    config.REPOS["self"]["path"] = tmp_path / "missing"
    with pytest.raises(FileNotFoundError):
        ingestion.ingest_repo("self", client=FakeClient(), model=FakeModel(), progress=lambda *_: None)

    empty = tmp_path / "empty"
    (empty / "pkg").mkdir(parents=True)
    config.REPOS["self"]["path"] = empty
    with pytest.raises(ValueError):
        ingestion.ingest_repo("self", client=FakeClient(), model=FakeModel(), progress=lambda *_: None)


# ---- main (argparse) -----------------------------------------------------------

def test_main_default_ingests_every_available_repo(py_repo_config, monkeypatch, capsys):
    client = FakeClient()
    monkeypatch.setattr(ingestion, "get_client", lambda: client)
    monkeypatch.setattr(ingestion, "get_model", FakeModel)

    summaries = ingestion.main([])

    assert [s["repo"] for s in summaries] == ["self", "ushahidi"]
    assert client.collection.count() == sum(s["chunks"] for s in summaries)
    assert client.deleted == []
    assert "INGESTION COMPLETE" in capsys.readouterr().out


def test_main_repo_flag_rebuild_and_errors(py_repo_config, monkeypatch, tmp_path):
    client = FakeClient(FakeCollection(make_rows()))
    monkeypatch.setattr(ingestion, "get_client", lambda: client)
    monkeypatch.setattr(ingestion, "get_model", FakeModel)

    summaries = ingestion.main(["--repo", "self"])
    assert [s["repo"] for s in summaries] == ["self"]
    assert "0" in client.collection.rows                                      # legacy ushahidi rows kept

    summaries = ingestion.main(["--rebuild", "--repo", "self"])
    assert client.deleted == [config.COLLECTION_NAME] and "0" not in client.collection.rows
    assert client.collection.count() == summaries[0]["chunks"]

    with pytest.raises(SystemExit) as exit_info:
        ingestion.main(["--repo", "nope"])
    assert exit_info.value.code == 2

    config.REPOS["ushahidi"]["path"] = tmp_path / "missing"
    with pytest.raises(SystemExit) as exit_info:
        ingestion.main(["--repo", "ushahidi"])
    assert exit_info.value.code == 1

    config.REPOS["self"]["path"] = tmp_path / "missing-too"
    with pytest.raises(SystemExit) as exit_info:
        ingestion.main([])
    assert exit_info.value.code == 1


def test_available_repos_lists_existing_paths(py_repo_config, tmp_path):
    assert ingestion.available_repos() == ["self", "ushahidi"]
    config.REPOS["ushahidi"]["path"] = tmp_path / "nope"
    assert ingestion.available_repos() == ["self"]


# ---- tools/tag_repo ---------------------------------------------------------------

def test_tag_legacy_rows_sets_repo_and_commit_in_batches_idempotently():
    collection = FakeCollection(make_rows())
    messages = []

    result = tag_repo.tag_legacy_rows(collection, repo="ushahidi", commit="78f81b4b", batch_size=1, progress=messages.append)

    assert result == {"total": 6, "untagged_before": 1, "updated": 1, "untagged_after": 0}
    assert collection.updates == [["0"]]
    tagged = collection.get(ids=["0"])["metadatas"][0]
    assert tagged["repo"] == "ushahidi" and tagged["commit"] == "78f81b4b"
    assert tagged["source"] == "src/PostRepository.php"                       # other keys kept
    assert collection.get(ids=["self:0"])["metadatas"][0]["repo"] == "self"   # tagged rows untouched

    again = tag_repo.tag_legacy_rows(collection, progress=lambda *_: None)
    assert again["updated"] == 0 and collection.updates == [["0"]]


def test_tag_legacy_rows_dry_run_writes_nothing():
    rows = make_rows()
    for row in rows:
        row["metadata"].pop("repo", None)
    collection = FakeCollection(rows)

    result = tag_repo.tag_legacy_rows(collection, dry_run=True, progress=lambda *_: None)

    assert result == {"total": 6, "untagged_before": 6, "updated": 0, "untagged_after": 6}
    assert collection.updates == []


def test_tag_legacy_rows_batches_of_500_by_default():
    rows = [{"id": str(i), "document": "x", "metadata": {"source": "a.php", "type": "method"}} for i in range(1200)]
    collection = FakeCollection(rows)

    result = tag_repo.tag_legacy_rows(collection, progress=lambda *_: None)

    assert result["updated"] == 1200 and [len(batch) for batch in collection.updates] == [500, 500, 200]
    assert {m["repo"] for m in collection.get(include=["metadatas"])["metadatas"]} == {config.LEGACY_REPO}


def test_tag_legacy_rows_stamps_the_legacy_repo_not_the_api_default(monkeypatch):
    """With DEFAULT_REPO=self a backfill must still call the old Ushahidi rows "ushahidi"."""
    monkeypatch.setattr(config, "DEFAULT_REPO", "self")
    collection = FakeCollection(make_rows())

    tag_repo.tag_legacy_rows(collection, progress=lambda *_: None)

    assert config.LEGACY_REPO == "ushahidi"
    assert collection.get(ids=["0"])["metadatas"][0]["repo"] == "ushahidi"
    assert collection.get(ids=["0"])["metadatas"][0]["commit"] == config.USHAHIDI_COMMIT


def test_tag_legacy_rows_on_a_tagged_collection_reads_once_and_writes_nothing():
    rows = [r for r in make_rows() if r["metadata"].get("repo")]
    collection = FakeCollection(rows)
    reads = []
    original_get = collection.get

    def counting_get(**kwargs):
        reads.append(kwargs)
        return original_get(**kwargs)

    collection.get = counting_get

    result = tag_repo.tag_legacy_rows(collection, progress=lambda *_: None)

    assert result == {"total": 5, "untagged_before": 0, "updated": 0, "untagged_after": 0}
    assert len(reads) == 1 and collection.updates == []


# ---- legacy collections without "repo" keys (2026-10-22) ---------------------------

def legacy_rows():
    """A collection as built before 2026-10-21: plain numeric ids, no "repo" / "commit" keys."""
    rows = []
    for index, source in enumerate(["src/Ushahidi/Contracts/EntityExists.php", "routes/api.php", "src/Ushahidi/DataSource/data-flows.md"]):
        rows.append({"id": str(index), "document": f"legacy {source}", "embedding": [1.0, 0.0, 0.0],
                     "metadata": {"source": source, "filename": source.rsplit("/", 1)[-1], "type": "method",
                                  "abstract": False, "start_line": 1, "end_line": 2}})
    return rows


def test_where_filter_never_matches_a_missing_repo_key():
    """The Chroma rule behind the bug: the FakeCollection evaluates where-clauses like Chroma."""
    collection = FakeCollection(legacy_rows())

    assert collection.get(where={"repo": "ushahidi"}, include=[])["ids"] == []
    assert collection.count() == 3


def test_reingesting_ushahidi_replaces_untagged_legacy_rows_instead_of_duplicating(py_repo_config):
    client = FakeClient(FakeCollection(legacy_rows()))
    messages = []

    summary = ingestion.ingest_repo("ushahidi", client=client, model=FakeModel(), progress=messages.append)

    rows = client.collection.rows
    assert summary["legacy_tagged"] == 3 and summary["replaced"] == 3
    assert not {"0", "1", "2"} & set(rows)                                   # old rows gone
    assert all(chunk_id.startswith("ushahidi:") for chunk_id in rows)
    assert len(rows) == summary["chunks"] == summary["total"]                 # no duplicates
    assert any("Tagged 3 legacy chunk(s)" in message for message in messages)

    again = ingestion.ingest_repo("ushahidi", client=client, model=FakeModel(), progress=lambda *_: None)
    assert again["legacy_tagged"] == 0 and again["replaced"] == summary["chunks"] and client.collection.count() == summary["chunks"]


def test_ingesting_another_repo_tags_and_keeps_the_legacy_rows(py_repo_config):
    client = FakeClient(FakeCollection(legacy_rows()))

    summary = ingestion.ingest_repo("self", client=client, model=FakeModel(), progress=lambda *_: None)

    assert summary["legacy_tagged"] == 3 and summary["replaced"] == 0
    tagged = client.collection.get(where={"repo": config.LEGACY_REPO}, include=["metadatas"])
    assert tagged["ids"] == ["0", "1", "2"]
    assert {m["commit"] for m in tagged["metadatas"]} == {config.USHAHIDI_COMMIT}
    assert client.collection.count() == 3 + summary["chunks"]


def test_delete_repo_rows_lets_a_failing_lookup_stop_the_ingestion(py_repo_config):
    """A swallowed lookup error skipped the delete and re-added the same <repo>:<n> ids."""

    class BrokenLookup(FakeCollection):
        def get(self, ids=None, where=None, include=None, limit=None, offset=0):
            if where is not None:
                raise RuntimeError("database is locked")
            return super().get(ids=ids, where=where, include=include, limit=limit, offset=offset)

    collection = BrokenLookup([{**row, "metadata": {**row["metadata"], "repo": "self"}} for row in legacy_rows()])
    client = FakeClient(collection)

    with pytest.raises(RuntimeError, match="database is locked"):
        ingestion.ingest_repo("self", client=client, model=FakeModel(), progress=lambda *_: None)

    assert sorted(collection.rows) == ["0", "1", "2"] and collection.deleted == []   # nothing added or removed
    assert ingestion.delete_repo_rows(FakeCollection([]), "self") == 0                # nothing to delete is fine


def test_main_all_flag_and_its_conflict_with_repo(py_repo_config, monkeypatch, tmp_path, capsys):
    client = FakeClient()
    monkeypatch.setattr(ingestion, "get_client", lambda: client)
    monkeypatch.setattr(ingestion, "get_model", FakeModel)

    assert [s["repo"] for s in ingestion.main(["--all"])] == ["self", "ushahidi"]

    with pytest.raises(SystemExit) as exit_info:
        ingestion.main(["--all", "--repo", "self"])
    assert exit_info.value.code == 2

    config.REPOS["ushahidi"]["path"] = tmp_path / "missing"
    capsys.readouterr()
    assert [s["repo"] for s in ingestion.main(["--all"])] == ["self"]
    assert "Not on disk, skipped: ushahidi" in capsys.readouterr().out


def test_main_without_any_repository_on_disk_does_not_depend_on_default_repo(py_repo_config, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(config, "DEFAULT_REPO", "not-configured")
    for repo in config.REPOS.values():
        repo["path"] = tmp_path / "missing"

    with pytest.raises(SystemExit) as exit_info:
        ingestion.main([])

    assert exit_info.value.code == 1
    out = capsys.readouterr().out
    assert "No configured repository found on disk" in out and "self:" in out and "ushahidi:" in out


# ---- check_db -------------------------------------------------------------------

def test_summarize_collection_counts_per_repo_and_type():
    summary = check_db.summarize_collection(FakeCollection(make_rows()))

    assert summary["chunks"] == 6
    assert summary["by_repo"] == {"(untagged)": 1, "ushahidi": 2, "self": 3}
    assert summary["by_type"] == {"method": 3, "doc": 2, "function": 1}
    assert summary["commits"] == {"ushahidi": "", "self": "abc1234"}



def test_re_ingestion_uses_the_model_the_collection_was_built_with(monkeypatch):
    # a fine-tuned collection must never get rows embedded by the base model
    class Client:
        def get_collection(self, name):
            return type("C", (), {"metadata": {"embedding_model": "models/bge-ushahidi-ft"}})()

    class Missing:
        def get_collection(self, name):
            raise ValueError("no such collection")

    assert ingestion.recorded_model(Client()) == "models/bge-ushahidi-ft"
    assert ingestion.recorded_model(Missing()) == ingestion.config.EMBEDDING_MODEL


def test_embedding_model_path_resolves_local_models_next_to_the_database(monkeypatch, tmp_path):
    monkeypatch.setattr(ingestion.config, "CHROMA_PATH", tmp_path / "chroma_db")
    assert ingestion.config.embedding_model_path("models/bge-ushahidi-ft") == str(tmp_path / "models/bge-ushahidi-ft")
    assert ingestion.config.embedding_model_path("BAAI/bge-base-en-v1.5") == "BAAI/bge-base-en-v1.5"
    assert ingestion.config.embedding_model_path(None) == ingestion.config.EMBEDDING_MODEL
