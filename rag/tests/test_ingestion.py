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

    def __init__(self):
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
    assert {m["type"] for m in metadatas} == {"method", "function", "file", "doc"}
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
    assert {m["repo"] for m in collection.get(include=["metadatas"])["metadatas"]} == {config.DEFAULT_REPO}


# ---- check_db -------------------------------------------------------------------

def test_summarize_collection_counts_per_repo_and_type():
    summary = check_db.summarize_collection(FakeCollection(make_rows()))

    assert summary["chunks"] == 6
    assert summary["by_repo"] == {"(untagged)": 1, "ushahidi": 2, "self": 3}
    assert summary["by_type"] == {"method": 3, "doc": 2, "function": 1}
    assert summary["commits"] == {"ushahidi": "", "self": "abc1234"}
