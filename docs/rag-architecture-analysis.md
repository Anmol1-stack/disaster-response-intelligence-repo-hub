# RAG architecture and its accuracy implications

Course topics: *analysing RAG architectures and their accuracy implications*,
*RAG with LangChain / ChromaDB / FAISS*, *LLM-powered code understanding across
repositories*, *building and refining a code Q&A bot* (CO1, CO3).

| | |
|---|---|
| Code | `rag/php_extractor.py`, `rag/py_extractor.py`, `rag/chunking.py`, `rag/ingestion.py`, `rag/retrieval.py`, `rag/vectorstore.py`, `rag/llm.py`, `rag/generator.py`, `rag/rag_api.py`, `rag/config.py` |
| Benchmark | `rag/eval/questions.json`: 33 questions (10 architecture and contracts, 10 posts and use cases, 10 security and permissions, 3 crisis onboarding), each with the Ushahidi files that contain the answer, checked against the pinned commit |
| Evidence | `reports/rag-ablation-2026-10-21.md` / `.json` / `-run.log`, `reports/eval/2026-10-21-2140-semantic-hybrid.json`, `reports/eval/2026-10-07-*.json`, `reports/eval/full-rerank25-run.log`, `reports/session-2026-10-07/README.md`, `reports/ingestion-2026-10-07.log`, `reports/ingestion-self-2026-10-21.log`, `reports/sourcegraph-vs-rag-2026-10-21.md` |

Metrics: for each question, the rank of the first retrieved chunk whose file is
one of the relevant files, within the top 10. **MRR@10** is the mean of 1/rank
(0 when not found), **Hit@k** the share of questions with a correct file in the
top k. With 33 questions, one question is worth 3.0 percentage points of Hit@k,
and moving one question from rank 1 to rank 2 changes MRR@10 by 0.015.

## 1. Summary

| what | number | source |
|---|---|---|
| index | 7,519 chunks since 2026-10-22: Ushahidi 5,698 (commit `78f81b4b`) + this project 1,821 (commit `365e0cf`, with module and class units); the measurements in this document used the 2026-10-21 index of 6,361 chunks (this project: 663, commit `a79c605`) | `GET /api/stats`, `reports/ingestion-self-2026-10-21.log`, `reports/ingestion-self-2026-10-22.log` |
| retrieval served by the API (Chroma, 30 candidates, repo filter `ushahidi`) | semantic MRR@10 0.587, **hybrid MRR@10 0.614**, Hit@1 51.5%, Hit@5 75.8%, 0.07 s per question | `reports/eval/2026-10-21-2140-semantic-hybrid.json` |
| with LLM reranking of the top 25 (Groq `qwen/qwen3.8-27b`, repo filter `ushahidi`, 2026-10-21) | **MRR@10 0.853**, Hit@1 78.8%, Hit@3 87.9%, Hit@5 97.0%; 23 s per question | `reports/eval/2026-10-21-model-qwen-qwen3-8-27b.json` |
| other reranking models, same retrieval | `openai/gpt-oss-120b` 0.845, `openai/gpt-oss-20b` 0.840 (Hit@1 81.8% each, Hit@5 87.9% / 84.8%) | `reports/model-rerank-comparison-2026-10-21.md` |
| exact FAISS vs approximate Chroma HNSW | hybrid MRR@10 0.571 vs 0.586 (one question moved); query 3 ms vs 5 ms; FAISS built in 583 ms | `reports/rag-ablation-2026-10-21.md` |
| repository filter | hybrid MRR@10 0.614 filtered vs 0.586 across both repositories | same |
| weakest area | permission questions: 3 of 10 not in the hybrid top 10 | `reports/eval/2026-10-21-2140-semantic-hybrid.json` |

## 2. Pipeline

```mermaid
flowchart TD
    subgraph ING["Ingestion: python ingestion.py, one repository at a time"]
        U["Ushahidi checkout at 78f81b4<br/>src, app, config, routes, bootstrap<br/>+ markdown in docs, src"] --> PX["php_extractor.py<br/>tree-sitter-php units"]
        S["This repository (self)<br/>rag, deploy, scripts<br/>+ markdown in docs, reports, root"] --> PY["py_extractor.py<br/>tree-sitter-python units"]
        U --> MD["markdown files"]
        S --> MD
        PX --> CH["chunking.py<br/>units over 60 lines: 60-line windows, 10-line overlap<br/>markdown: split by heading, 1,800-char pieces"]
        PY --> CH
        MD --> CH
        CH --> EMB["BAAI/bge-base-en-v1.5, 768 dimensions, normalised<br/>embedded text = structural header + code"]
        EMB --> DB[("ChromaDB collection ushahidi_code<br/>cosine HNSW, 7,519 chunks<br/>metadata: repo, commit, file, lines, class, method, calls")]
    end
    subgraph QRY["Query: retrieval.py, rag_api.py, generator.py"]
        Q["question"] --> QE["BGE query vector<br/>with the query instruction prefix"]
        QE --> VS["vector search, 30 candidates<br/>Chroma HNSW or FAISS IndexFlatIP<br/>filters: repo (default ushahidi), file named in the question"]
        DB --> VS
        VS --> HY["hybrid score<br/>similarity + identifier, code, structural, implementation bonuses"]
        HY -->|Code Search stops here| CS["GET /api/search"]
        HY --> RR["LLM rerank of the hybrid top 25<br/>prompt rerank@v1, Groq keys only"]
        RR --> GEN["top 3 chunks to the answer prompt<br/>answer@v3 (conversation block when there is history)"]
        GEN --> OUT["JSON answer + citation check + backup diagram<br/>top 5 evidence chunks with a why-this-result breakdown"]
    end
```

| stage | code | settings (`config.py` / module constants) | measured |
|---|---|---|---|
| extraction | `php_extractor.py`, `py_extractor.py` | tree-sitter units per method or function | Ushahidi: 1,417 PHP + 92 markdown files; self: 40 code + 12 markdown files |
| chunking | `chunking.py` | `MAX_CHUNK_LINES = 60`, `CHUNK_OVERLAP_LINES = 10`, `MAX_DOC_CHARS = 1800` | 4,860 method, 484 function, 201 file, 816 doc chunks |
| embedding | `ingestion.py` | `BAAI/bge-base-en-v1.5`, batch 32, `normalize_embeddings=True` | Ushahidi about 35 min on the VM's CPU; self 3 min |
| storage | `ingestion.py` | one collection, `hnsw:space = cosine`, ids `<repo>:<n>`, batches of 500 | |
| vector search | `retrieval.Retriever.semantic_search` | `CANDIDATES = 30`, `VECTOR_STORE = chroma` | 5 ms mean query (Chroma) |
| hybrid scoring | `retrieval.score_candidate` | `retrieval.WEIGHTS` | MRR@10 0.587 → 0.614 |
| LLM reranking | `llm.rerank` | `RERANK_TOP_K = 25`, `RERANK_PREVIEW_CHARS = 320` | MRR@10 0.853 (2026-10-21) |
| generation | `generator.generate_answer` | `rag_api.ANSWER_CONTEXT_K = 3`, `EVIDENCE_K = 5` | see `docs/prompt-engineering.md` |

## 3. Ingestion and chunking

**Units from the syntax tree, not from character counts.**
`php_extractor.extract_php_units` walks the tree-sitter-php syntax tree and makes
one unit per method (inside classes, interfaces, traits, enums and anonymous
classes) or standalone function, with namespace, class and class kind, line
range, whether it is abstract (no body or an `abstract` modifier), the calls it
makes (`$obj->method`, `Class::method`), parameter types and assignments. A file
without any function (route files, config arrays) becomes a single `file` unit so
it is still searchable. `py_extractor.extract_python_units` produces the same
unit shape for Python: functions and methods (decorated ones included, closures
stay inside their function), abstract when marked `@abstractmethod` or when the
body is only `pass`, `...` or `raise NotImplementedError`; the dotted module path
fills the namespace field.

**Windows for long units.** BGE reads at most 512 tokens (roughly 2,000
characters of code, `chunking.py` comment), so units over 60 lines are split
into 60-line windows that overlap by 10 lines (a new window every 50 lines). The
end of a long method is still searchable instead of being cut off.

**Markdown by heading.** Documentation is split at every heading, and long
sections into pieces of at most 1,800 characters. The heading is stored as the
chunk's "method" so it shows up in results.

**What is embedded vs what is stored.** The vector is computed from an enriched
text: file path, namespace, class kind and class, method, type, the calls,
parameter types and property assignments, then the code
(`chunking.build_embedding_text`); markdown gets
`Documentation: <path> / Section: <heading>`. The stored document, which users
and the LLM see, is the raw code. The structural header is meant to let a
question about "which repository method loads an entity" match a chunk whose
code never spells that out; its effect has not been ablated (section 10).

**Per-repository ingestion.** Every chunk carries `repo` and `commit`.
`python ingestion.py --repo self` deletes only that repository's rows and adds
the new ones; running it twice leaves the same count (663 replaced, 6,361 total
in `reports/ingestion-self-2026-10-21.log`). Only `--rebuild` drops the whole
collection (about 35 minutes for Ushahidi on the VM). The 5,698 Ushahidi rows
built before the `repo` key existed were tagged in place by
`tools/tag_repo.py`, metadata only; a second run changed nothing
(`reports/tag-repo-2026-10-21.log`).

## 4. Embeddings

`BAAI/bge-base-en-v1.5` (768 dimensions) runs locally on the CPU (baked into the
Docker image, `HF_HUB_OFFLINE=1`). Vectors are L2-normalised, so cosine
similarity equals the inner product. BGE was trained with an instruction prefix
on the query side only: the question is embedded as
`"Represent this sentence for searching relevant passages: " + question`, the
documents without it (`config.QUERY_INSTRUCTION`).

Measured effect of the prefix (ablation, all repositories): without it, semantic
MRR@10 rises from 0.425 to 0.478 but hybrid MRR@10 falls from 0.586 to 0.566 and
Hit@3 from 66.7% to 57.6% (4 questions up, 7 down). The plain question embeds
closer to code that quotes the same words, but the resulting candidate set gives
the identifier bonuses less to work with. The prefix stays on because the hybrid
ranking is what users see.

## 5. Vector stores: ChromaDB (HNSW) vs FAISS (exact)

`rag/vectorstore.py` builds a FAISS `IndexFlatIP` from the **same embeddings**
Chroma already stores (`collection.get(include=["embeddings"])`), so the two
stores are compared on identical vectors without re-embedding for 35 minutes.
Because the vectors are normalised, `1 - inner product` is exactly Chroma's
cosine distance. `FaissStore` mimics the part of the Chroma API that
`retrieval.py` uses (`query`, `get`, `count`, where-filters with equality,
`$ne`, `$in`, `$and`, `$or`, ...): a filtered query searches 8 times as many
vectors and falls back to brute force when too few pass the filter.

| | ChromaDB (default) | FAISS |
|---|---|---|
| index | HNSW, approximate, persistent on disk | `IndexFlatIP`, exact, in memory |
| build | during ingestion (embedding-bound) | from Chroma's stored vectors at start-up: 6,361 x 768 in **583 ms** |
| semantic MRR@10 (all repos) | 0.425 | 0.417 |
| hybrid MRR@10 (all repos) | **0.586** | 0.571 (question #32 moved from rank 1 to 2) |
| hybrid Hit@1 / Hit@3 / Hit@5 | 48.5% / 66.7% / 69.7% | 45.5% / 66.7% / 69.7% |
| mean vector query | 5 ms | 3 ms |
| mean time per question | 0.06 s | 0.05 s |
| memory | managed by Chroma | about 19.5 MB of float32 vectors (6,361 x 768 x 4 bytes, computed, not measured) plus documents and metadata |
| select with | `VECTOR_STORE=chroma` | `VECTOR_STORE=faiss`, `evaluate.py --store faiss` |

Reading:

- The only difference is approximate vs exact nearest-neighbour search. On 6,361
  vectors the HNSW approximation changed the 30-candidate set at the margin, and
  after hybrid re-scoring that moved one question by one rank, in favour of
  Chroma. "Exact" neighbours are not automatically a better final ranking,
  because the hybrid stage reorders them; a one-question difference is within
  the benchmark's resolution.
- Latency does not decide anything at this size: embedding the question
  dominates (`embed_ms` 45 of `retrieval_ms` 61 in a live `/api/search` call on
  2026-10-21) and every configuration stays far below the brief's 60-second
  target.
- Chroma stays the default for persistence and metadata filtering; FAISS serves
  as the correctness check of the HNSW index. FAISS's approximate index types,
  which matter for much larger corpora, were not tested.

## 6. Hybrid scoring (`retrieval.WEIGHTS`)

```text
score = similarity                                   (1 - cosine distance)
      + 0.10 x exact_identifier_score                (identifiers fully spelled out in the question)
      + 0.03 x |identifier_matches|                  (question words in file, class, method, namespace names)
      + 0.01 x |code_matches|                        (question words of 3+ letters in the code)
      + 0.01 x |structural_matches|                  (... in the calls, parameter types, assignments)
      + 0.02 x implementation_score                  (1 for a concrete, non-abstract method or function)
ties: smaller cosine distance first
```

Question words are the question's words minus stopwords, plus the parts of any
identifier in it ("FetchDataSourceQuery" → fetch, data, source, query). An
identifier counts as an exact match when every one of its words appears in the
question, so "update usecase" matches `UpdateUsecase`; it is checked for the
file name, the class and the method.

Why these terms and sizes (the design intent; only the combined effect is
measured):

- Similarity (0 to 1) stays the base; the bonuses are nudges, because the top
  candidates are often very close (question 25's answer chunk and its neighbour
  differ by 0.002 in score, `README.md`).
- Developers name things: a class or method spelled out in the question is the
  strongest signal, so the exact-identifier bonus (0.10) is the largest.
- "Where is X implemented" should return the method with a body, not the
  interface or abstract declaration with the same name (+0.02).
- Words in the code and in the call/parameter metadata are weak evidence (0.01
  each).
- The weights were tuned on this benchmark (`retrieval.py` comment: "re-run it
  after changing these"). There is no held-out question set, so some
  overfitting to these 33 questions cannot be ruled out.

Measured: with the repository filter, hybrid scoring lifts MRR@10 from 0.587 to
0.614 and Hit@1 from 48.5% to 51.5% (`reports/eval/2026-10-21-2140-semantic-hybrid.json`). Across both
repositories it lifts MRR@10 from 0.425 to 0.586 and Hit@1 from 27.3% to 48.5%:
the identifier bonuses make the ranking far more robust to the documentation
noise described in section 8.

Tried and rejected on 2026-10-07 (`reports/session-2026-10-07/README.md`):

| alternative | result | decision |
|---|---|---|
| five scoring variants (de-duplicate the file/class bonus, down-weight one-word identifiers, other exact-match weights) | best variant MRR@10 0.621 vs 0.614, but question 33 fell from rank 3 to 10 | weights unchanged |
| BM25 keyword candidates merged into the vector candidates | hybrid MRR@10 0.614 → 0.605; question 24 left the top 10, questions 27 and 29 slipped one rank | kept behind `LEXICAL_CANDIDATES=0` (off) |

## 7. LLM reranking depth

The reranker can only reorder what the hybrid stage hands it. On 2026-10-07 the
answers to the permission questions sat at hybrid ranks 14 to 24 (rank probe:
q23 17, q25 17, q28 24, q30 14), out of reach of a 10-candidate reranker. The
window was widened to 25 candidates with shorter previews to keep one request at
about 3K tokens:

| configuration (33 questions, `qwen/qwen3.8-27b`) | MRR@10 | Hit@1 | Hit@3 | Hit@5 |
|---|---|---|---|---|
| hybrid only | 0.610 | 51.5% | 66.7% | 75.8% |
| rerank 10 candidates x 600 chars | 0.803 | 75.8% | 81.8% | 84.8% |
| rerank 25 candidates x 320 chars (current) | **0.842** | **78.8%** | **84.8%** | **90.9%** |

Sources: `reports/eval/2026-10-07-semantic-hybrid-llm.json`,
`reports/eval/2026-10-07-full-rerank25.json`. In the 25-candidate run q23 went
to rank 1, q28 to 6 and q30 to 1; q25 stayed outside the top 10. Question by
question (counted from the two files), 6 questions improved and 4 got worse
(q8 1 → 5, q21 1 → 2, q25 4 → missing, q29 1 → 6): the gain is net, not
uniform. The run averaged 19.5 s per question (a reasoning model over 25
candidates, on a CPU shared with an image build). Live answers took 2.5 to 5 s
that day (`README.md`). One run per setting; the reranker is not deterministic
across calls (a later live call for q23 ranked another file first).

Safety properties of this stage (`retrieval.apply_llm_order`): positions the
model forgets keep their hybrid order at the end, out-of-range and duplicate
numbers are ignored, and candidates beyond the top 25 follow unchanged. When no
Groq key is available the hybrid order is used; the local CPU model never
reranks.

## 8. Multi-repository index

One collection holds both repositories: `ushahidi` (5,698 chunks, PHP and
markdown, commit `78f81b4b`) and `self`, this project (1,821 chunks since 2026-10-22, 663 when measured; Python and
markdown from `rag/`, `deploy/`, `scripts/`, `docs/`, `reports/` and the root,
commit `a79c605`). `config.REPOS` defines each repository's folders and
exclusions (`.venv`, `chroma_db`, `tests/generated`, `tests/fixtures`, slides,
screenshots, the session logs and the nested `ushahidi/` checkout are never
indexed). Search, ask and the UI take a `repo` parameter: a repository name, or
`all`.

**Why the API filters to `ushahidi` by default** (`config.DEFAULT_REPO`,
`rag_api.effective_repo`): after the second repository was indexed, searching
both lowered Ushahidi accuracy.

| ablation configuration | semantic MRR@10 | hybrid MRR@10 | hybrid Hit@1 | questions that improve vs baseline |
|---|---|---|---|---|
| both repositories (baseline) | 0.425 | 0.586 | 48.5% | |
| no markdown chunks at all | 0.597 | 0.614 | 51.5% | 4, 6, 18, 21, 25 |
| repository filter `ushahidi` | 0.587 | 0.614 | 51.5% | 4, 6, 18, 21, 25 |

Exactly the same five questions improve with either change, so (the ablation
report's reading) the chunks that displaced Ushahidi code were markdown chunks
of the second repository: this project's own Markdown reports, such as
`reports/sourcegraph-vs-rag-2026-10-21.md` and `reports/eval/latest.md`, quote
the benchmark questions word for word. The filter removes that noise and keeps
Ushahidi's documentation searchable. Its cost is a slower filtered vector query
(17 ms vs 5 ms), still far below one second.

Consequence for maintainers: these documentation files quote benchmark questions
too. Re-indexing `self` adds them to the index, which only matters for searches
with `repo=all`; keep the default filter for Ushahidi questions, and do not read
an `all`-repository evaluation as the served accuracy.

## 9. Ablation results

All runs: 33 questions, top 10, no LLM, collection of 6,361 chunks, on the dev
VM (`reports/rag-ablation-2026-10-21.md`). The baseline searches both
repositories; the last row is what the API serves.

| configuration | store | semantic MRR@10 | hybrid MRR@10 | hybrid Hit@1 | hybrid Hit@3 | hybrid Hit@5 | vector query | s/question | reading |
|---|---|---|---|---|---|---|---|---|---|
| baseline: Chroma, 30 candidates, docs, instruction, all repos | chroma | 0.425 | 0.586 | 48.5% | 66.7% | 69.7% | 5 ms | 0.06 | reference |
| store = FAISS | faiss | 0.417 | 0.571 | 45.5% | 66.7% | 69.7% | 3 ms | 0.05 | exact search moved one question (#32, 1 → 2); faster query, no end-to-end difference |
| 10 candidates | chroma | 0.425 | 0.596 | 51.5% | 60.6% | 72.7% | 5 ms | 0.06 | MRR up (fewer far-away chunks collect bonuses), but 2 questions leave the top 10 and Hit@3 drops 6.1 pp |
| 50 candidates | chroma | 0.425 | 0.582 | 48.5% | 66.7% | 69.7% | 11 ms | 0.07 | no gain: 3 questions moved down (q18 9 → 10, q24 9 → not found, q26 7 → 8), none up: more far-away candidates can collect identifier bonuses and overtake the right chunk |
| no markdown chunks | chroma | 0.597 | 0.614 | 51.5% | 66.7% | 75.8% | 15 ms | 0.06 | documentation (here: this project's reports) competes with code |
| no query instruction | chroma | 0.478 | 0.566 | 48.5% | 57.6% | 69.7% | 6 ms | 0.05 | semantic up, hybrid down: the instruction stays on |
| repo = ushahidi (API default) | chroma | 0.587 | 0.614 | 51.5% | 66.7% | 75.8% | 17 ms | 0.07 | same five questions improve as without markdown, docs kept |

Slowest single question in any configuration: 0.12 s, far below the 60 s target,
so the choice between these settings is made on accuracy. The project's chosen
setting is Chroma, 30 candidates, documentation kept, instruction on, repository
filter on by default (the `repo = ushahidi` row).

## 10. Accuracy implications in one table

| design choice | measured effect | decision |
|---|---|---|
| tree-sitter units + structural embedding text | not ablated (the index would need a 35-minute rebuild) | kept |
| hybrid identifier scoring | MRR@10 +0.027 (filtered), +0.161 (unfiltered) | on |
| BGE query instruction | hybrid MRR@10 0.586 vs 0.566 without | on |
| 30 vector candidates | 10: +0.010 MRR but 2 questions lost; 50: -0.004 | 30 |
| FAISS exact search | -0.015 MRR (one question), 2 ms faster | Chroma default, FAISS selectable |
| repository filter | +0.028 MRR, +3.0 pp Hit@1 | on by default |
| LLM rerank, 25 x 320 | MRR@10 0.853 vs 0.614 hybrid (2026-10-21; 0.842 vs 0.610 on 2026-10-07) | on when a Groq key is available |
| BM25 candidates | -0.009 MRR | off |

## 11. Known failure modes

1. **Permission questions** (category "Security & Permissions"). The questions
   say "permission", "role", "unauthorized"; the code says `PostPolicy`,
   `PostAuthorizer`, `isAllowed`. In the served configuration q23, q28 and q30
   are not in the hybrid top 10 and q25 is at rank 10 (`reports/eval/2026-10-21-2140-semantic-hybrid.json`).
   The relevant chunks are among the 30 vector candidates but lose to chunks
   that collect the exact-identifier bonus twice (file and class name), such as
   `Create.php::checkRequiredStages` (rank probe, session report). The 25-wide
   LLM reranker recovers q23, q28 and q30; Sourcegraph's exact search finds q23
   at rank 1 and q25 at rank 2 (`reports/sourcegraph-vs-rag-2026-10-21.md`).
2. **"Who calls X" questions.** For q8 ("Which use cases call
   verifyEntityLoaded?") the ground truth is eight calling use cases. By the
   scoring rules, the definition and the abstract declarations are *named*
   `verifyEntityLoaded`, so they collect the exact-identifier bonus, while the
   callers only mention the name in their code and calls (0.01 per word).
   Measured: hybrid rank 8; LLM rerank 1 in the 10-candidate run and 5 in the
   25-candidate run; Sourcegraph not in the top 10. The per-chunk `calls`
   metadata could answer this directly through a call graph; that is not
   implemented.
3. **Near ties.** q25's answer chunk sits at hybrid rank 10 or 11 depending on
   tiny run-to-run differences (scores 0.7775 vs 0.7756), which is why the same
   code measured hybrid MRR@10 0.614 in one run and 0.610 in another
   (`README.md`).
4. **Reranker non-determinism**, despite temperature 0 (section 7).
5. **Cross-repository noise** when searching `all` (section 8).
6. **Stale snapshot.** The index describes Ushahidi at `78f81b4b` and this
   project at `a79c605`; the project's code has moved on since, so answers about
   it can be out of date until `python ingestion.py --repo self` is re-run.

## 12. What to try next (not implemented, not measured)

| idea | target | how to measure |
|---|---|---|
| fuse Sourcegraph hits into the RAG candidates (reciprocal rank fusion) | q23, q25 (found by Sourcegraph, missed by RAG) | a new `evaluate.py` option, compared with `--no-llm` on all 33 questions |
| domain query expansion (permission → policy, authorizer, isAllowed) | permission questions | `evaluate.py --no-llm --repo ushahidi`, before and after |
| call-graph retrieval from the stored `calls` metadata | "who calls X" questions such as q8 | same |
| a held-out question set before any further weight tuning | overfitting risk of section 6 | split `questions.json`, tune on one part, report the other |
| a benchmark for the `self` repository and for cross-repository questions | multi-repo claims | new questions file with ground truth in this repository |
| code-specific or cross-encoder models | semantic recall | needs model downloads and a 35-minute re-embedding: blocked on the dev VM |

## 13. Reproducing the numbers

`evaluate.py` and `tools/rag_ablation.py` need ChromaDB and the embedding model,
which are installed in the Docker image, not in the host's virtual environment.
From the repository root on the dev VM (image `disaster-response-rag:phase6`, the
same command as in the `rag_ablation.py` docstring):

```bash
# run a command in the image against the real vector database; results land in reports/
hub() {
  docker run --rm --entrypoint "" -w /app/rag \
    -v "$PWD/rag:/app/rag" -v "$PWD/rag/chroma_db:/data/chroma_db" -v "$PWD/reports:/app/reports" \
    disaster-response-rag:phase6 "$@"
}

hub python evaluate.py --no-llm --repo ushahidi --label "served configuration"   # → reports/eval/<stamp>-semantic-hybrid.json + latest.md
hub python evaluate.py --no-llm --store faiss --repo ushahidi --label "faiss"
hub python tools/rag_ablation.py                                                 # → reports/rag-ablation-<date>.md + .json
```

(The pattern was checked on 2026-10-21 with `hub python evaluate.py --help`; the
numbers in this document come from the saved reports, not from a new run.)

With LLM reranking (Groq tokens: one full run uses most of one key's daily
budget; the keys reach the container through `--env-file`):

```bash
docker run --rm --entrypoint "" -w /app/rag --env-file .env \
  -v "$PWD/rag:/app/rag" -v "$PWD/rag/chroma_db:/data/chroma_db" -v "$PWD/reports:/app/reports" \
  disaster-response-rag:phase6 python evaluate.py --repo ushahidi --questions 23,25,28,30 --pause 25 --label "rerank check"
```

The same evaluation once per Groq model (identical retrieval, only the
reranking model changes) is scripted in `scripts/model_evals.sh`, which writes
`reports/model-rerank-comparison-<date>.md`. Run on 2026-10-21 (33 questions,
no failed reranks): `qwen/qwen3.8-27b` 0.853 (Hit@5 97.0%), `openai/gpt-oss-120b`
0.845 (87.9%), `openai/gpt-oss-20b` 0.840 (84.8%); the GPT-OSS models put the right
file first more often (Hit@1 81.8% vs 78.8%) but sometimes push it out of the top
10, so `qwen/qwen3.8-27b` stays the default.

`evaluate.py` flags: `--no-llm`, `--questions`, `--pause`, `--store chroma|faiss`,
`--candidates`, `--rerank-top-k`, `--no-query-instruction`, `--no-docs`,
`--repo`, `--model`, `--label`, `--output`. Without `--repo` it searches the API's
default repository (`config.DEFAULT_REPO`, `ushahidi`), like the API; `--repo all`
searches every repository (since 2026-10-22; earlier runs without `--repo` searched
all repositories and are labelled as such).

## 14. Where LangChain, ChromaDB and FAISS fit

- **ChromaDB** is the persistent vector store and metadata filter engine
  (default).
- **FAISS** is the exact-search comparison store, built from the same vectors.
- **LangChain** is used for the Groq chat client (`langchain-groq`'s `ChatGroq`
  in `llm.make_groq_client`). Retrieval, scoring, prompting and parsing are plain
  Python on purpose: every stage is a function that can be measured on the
  benchmark and unit-tested without the ML stack (`requirements-dev.txt` has no
  torch, ChromaDB or LangChain). A LangChain retriever or chain abstraction is
  not used.
