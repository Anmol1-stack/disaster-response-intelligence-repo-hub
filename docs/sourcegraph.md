# Sourcegraph: exact code search next to the RAG retrieval

Course topics: *setting up Sourcegraph for semantic code navigation and query
formulation*, *applications of Sourcegraph*, *analysing RAG architectures and
their accuracy implications* (CO1, CO2).

| | |
|---|---|
| Code | `rag/sourcegraph.py` (stream-API client + query formulation), `rag/app.py` (`GET /api/sourcegraph`), `rag/frontend/` (Code Search panel), `rag/tools/sourcegraph_eval.py` (benchmark) |
| Settings | `rag/config.py`: `SOURCEGRAPH_URL`, `SOURCEGRAPH_TOKEN`, `SOURCEGRAPH_REPO`, `SOURCEGRAPH_REV`, `SOURCEGRAPH_TIMEOUT` |
| Evidence | `reports/sourcegraph-vs-rag-2026-10-21.md` and `.json` (33 benchmark questions against the live sourcegraph.com) |
| Tests | `rag/tests/test_sourcegraph.py`, `rag/tests/test_sourcegraph_eval.py`; recorded responses in `rag/tests/fixtures/sourcegraph/*.sse`, so unit tests never touch the network |
| Self-hosting | `deploy/sourcegraph.md`, `docker-compose.sourcegraph.yml` (prepared, **not run** on the dev VM) |

## 1. What Sourcegraph does in this project

The hub has two independent ways to find code:

- **RAG retrieval** (`rag/retrieval.py`): the question is embedded and matched
  against the local vector index, then re-scored with identifier bonuses. It
  finds code by *meaning*.
- **Sourcegraph**: exact keyword, symbol and path search over the same
  repository at the same commit. It finds code by its *literal text*.

Sourcegraph is used in three places:

1. **Code Search tab**: Sourcegraph search with the formulated query (section 6).
   Until 2026-10-27 the tab also showed the local index in a second column;
   that column left the page (the local search still serves Ask and
   `GET /api/search`), so the two engines are compared by the benchmark
   (section 4), not on screen.
2. **`GET /api/sourcegraph`**: question in, formulated queries and normalised
   results out (section 6).
3. **`tools/sourcegraph_eval.py`**: runs the 33 benchmark questions through
   Sourcegraph and compares the ranks with the RAG retrieval (sections 5 and 8).

By default the client talks to the public instance `https://sourcegraph.com`,
which answers the search API without an account and indexes
`github.com/ushahidi/platform` at the commit the vector database is pinned to
(`78f81b4be6c9aa7cc0a49d6b9d53cf744f45d382`, see `reports/phase6-plan-2026-10-21.md`).
No Sourcegraph installation is needed. A self-hosted instance did not fit on the
dev VM (section 9).

## 2. From a question to Sourcegraph results

```text
question
   │  formulate_query()          intent + identifiers / keywords / phrases
   │                             → ordered list of queries, most specific first
   │  (formulate_query_llm()     only with tools/sourcegraph_eval.py --llm: tried first)
   ▼
search_question()  ── for each query ──►  SourcegraphClient.search()
   │                                        GET {SOURCEGRAPH_URL}/.api/search/stream   (server-sent events)
   │                                        parse_sse() → normalise_match()  (1-based lines, deep links)
   │  stops at the first query that returns at least one result,
   │  and after SOURCEGRAPH_MAX_ATTEMPTS (4) queries at the latest
   ▼
{question, formulation, attempts, query, results[], match_count, duration_ms, limit_hit, skipped, url, warning}
```

## 3. The stream-API client (`rag/sourcegraph.py`)

### 3.1 Request

```text
GET {SOURCEGRAPH_URL}/.api/search/stream?q=<query>&v=V3&t=keyword&display=<k>
Accept: text/event-stream
User-Agent: disaster-response-intelligence-repo-hub/1.0 (+https://github.com/Anmol1-stack/disaster-response-intelligence-repo-hub)
Authorization: token <SOURCEGRAPH_TOKEN>        (only when the variable is set)
```

`SourcegraphClient.effective_query()` appends two server-side limits unless the
query already contains them:

- `count:<k>`: Sourcegraph stops searching once it has enough matches.
- `timeout:<SOURCEGRAPH_TIMEOUT - 5>s` (at least 5 s): a busy instance returns
  partial results instead of hanging.

With the defaults (`k = 10`, `SOURCEGRAPH_TIMEOUT = 20`), question #1 of the
benchmark is sent as:

```text
repo:^github\.com/ushahidi/platform$@78f81b4be6c9aa7cc0a49d6b9d53cf744f45d382 file:^(app|bootstrap|config|docs|routes|src)/ type:symbol EntityExists count:10 timeout:15s
```

The HTTP timeout of the request itself is `SOURCEGRAPH_TIMEOUT` (20 s).

### 3.2 Server-sent events

`parse_sse()` turns the response body into `[(event, data), ...]`:

- events are separated by a blank line; `\r\n` is normalised to `\n`;
- `event:` sets the event name, every `data:` line is collected and the lines of
  one event are joined with `\n` before JSON decoding (undecodable data is kept
  as a string);
- comment lines (`:...`) and unknown fields are ignored.

The client reads the whole stream, then parses it. The events it uses:

| event | used for |
|---|---|
| `matches` | list of matches, normalised into results (next section) |
| `progress` | `matchCount`, `durationMs` and `skipped[]` (the last progress event wins) |
| `alert` | `title` or `description`, surfaced as a warning |
| `done` | must be present, otherwise the response counts as truncated and raises an error |
| `filters`, anything else | ignored |

### 3.3 Normalised results and line numbers

Every match becomes a dict with the same keys as the RAG evidence (`file`,
`start_line`, `end_line`, `class`, `method`, `type`, `content`) plus
`repository` and a deep link `url`. The UI can therefore render both engines
with one function, and "Explain" works on a Sourcegraph hit.

Sourcegraph reports content matches **0-based** and symbol matches **1-based**;
everything the client returns is 1-based:

| match type | Sourcegraph field | conversion | result |
|---|---|---|---|
| content | `lineMatches[].lineNumber` (0-based) | `+ 1` | one result per file; `start_line` / `end_line` = first / last matching line; `content` = `"N: text"` lines; `matches` = number of lines |
| content (newer shape) | `chunkMatches[].contentStart.line` (0-based) | `+ 1`, then one line per row of the chunk | same as above |
| symbol | `symbols[].line` (1-based) | unchanged | one result per symbol; `class` = last segment of `containerName`; `type` = `symbol:<kind>` |
| path | none | line 1 | one result per file, `type` = `path` |
| repo / commit / diff | none | dropped | not used by this project |

Example from the recorded fixture: Sourcegraph reports `trait VerifyEntityLoaded`
at `lineNumber` 21; the client shows it as line 22
(`test_content_match_lines_become_one_based`). Deep links have the form
`https://sourcegraph.com/github.com/ushahidi/platform@78f81b4be6c9/-/blob/<path>?L<line>`.

One `search()` call returns:

| key | meaning |
|---|---|
| `query` | the query as given (without the added `count:` / `timeout:`) |
| `results` | at most `display` results, in Sourcegraph's order |
| `match_count` | `progress.matchCount` (capped by `count:`) |
| `duration_ms` | server time from `progress.durationMs`, else wall clock |
| `limit_hit` | `true` when more matches exist than were asked for: skip reason `display`, or `shard-match-limit` / `document-match-limit` with `match_count` ≥ `display`. The latter is how Sourcegraph reports the client's own `count:<display>` limit; it never says `display` for it |
| `skipped` | the remaining skip reasons, i.e. results may really be missing: e.g. `shard-timeout`, or `shard-match-limit` with fewer matches than asked for |
| `alerts` | alert titles |
| `url` | the same query in the Sourcegraph web UI |

### 3.4 Cache

Results are cached in memory for **5 minutes** (`CACHE_TTL_SECONDS = 300`), keyed
by instance, query, display count and pattern type, so re-running a question
does not hit the public instance again. The cache is per process, thread-safe
(the API serves requests from several worker threads) and bounded: at most
`CACHE_MAX_ENTRIES = 256` results, the least recently used dropped first. In the
saved benchmark run, question #2 formulated the same query as #1 and took 0.0 s.

### 3.5 Errors

All failures raise `SourcegraphError`; the API turns it into HTTP **502** with
`{"error": "<message>"}`.

| condition | message |
|---|---|
| HTTP 429 | `<instance> is rate limiting anonymous searches (HTTP 429); wait a minute or set SOURCEGRAPH_TOKEN.` |
| other HTTP error | `Sourcegraph returned HTTP <code> for the search` |
| network error or socket timeout | `Could not reach <instance>: <error>` |
| connection cut off mid-response (`http.client.IncompleteRead` and other `HTTPException`s) | `The response from <instance> was cut off (<error type>); try again.` |
| malformed `SOURCEGRAPH_URL` or unreadable response (`ValueError`) | `Could not read a Sourcegraph response from '<instance>': <error>` |
| stream without a `done` event | `Sourcegraph stream ended without a 'done' event (truncated response)` |

### 3.6 Settings

Set them in the environment or in the project's `.env` (gitignored; values
already in the environment win).

| variable | default | meaning |
|---|---|---|
| `SOURCEGRAPH_URL` | `https://sourcegraph.com` | instance base URL; `http://localhost:7080` for the self-hosted setup (blank = the default) |
| `SOURCEGRAPH_TOKEN` | empty | access token, sent as `Authorization: token <value>` only when set |
| `SOURCEGRAPH_REPO` | `github.com/ushahidi/platform` | repository name on the instance |
| `SOURCEGRAPH_REV` | the pinned Ushahidi commit | revision in the repository filter; an empty value searches the default branch |
| `SOURCEGRAPH_TIMEOUT` | `20` | HTTP timeout in seconds; the query's `timeout:` is 5 s shorter |
| `SOURCEGRAPH_MAX_ATTEMPTS` | `4` | most queries sent for one question (section 4.3); a value below 1 or not a number falls back to 4 |

`GET /api/stats` reports the instance, repository and revision in use
(`"sourcegraph": {"url", "repo", "rev"}`).

## 4. Natural-language query formulation

`formulate_query(question)` is rule-based: it costs nothing, needs no LLM and is
fully unit-tested. It returns
`{"intent", "identifiers", "keywords", "phrases", "file", "queries"}`.

### 4.1 What is extracted

- **File name**: any `*.php`, `*.md`, `*.py`, `*.js`, `*.ts`, `*.json`,
  `*.yml`/`*.yaml`, `*.xml`, `*.env`, `*.txt` token. It is removed from the text
  before identifiers are extracted.
- **Identifiers**, most specific first, without duplicates: both parts of
  `Owner::member`, `owner->member` and `owner.member`; `name()` calls;
  `UpperCamelCase`, `lowerCamelCase` and `snake_case` words. The stopword list
  only filters bare words: a name written as code is kept even when it is an
  English word (`Who calls Post::find()?` → `Post`, `find`). One-letter parts
  are dropped (`e.g.` and `i.e.` are not identifiers), and so are receivers
  (`$this->repo` → `repo`; `self::`, `parent::`, `static::`).
- **Keywords**: at most 4 plain words of 3 or more letters, in question order,
  excluding 106 stopwords ("how", "system", "code", "method", ...) and the
  definition/usage words below.
- **Phrases**: two or more Capitalised Words in a row that do not start the
  sentence, e.g. `Manage Posts`. The first two (`MAX_PHRASES`) become
  exact-phrase searches.

### 4.2 Intent detection (first matching rule wins)

| # | condition | intent |
|---|---|---|
| 1 | a file name and no other significant word | `path` |
| 2 | an identifier and a strong definition word (*defined, define, definition, declared, declaration, structure(d), signature*) | `definition` |
| 3 | an identifier and a usage word (*call(s/ed/er/ers/ing), use(s/d), usage, reference(s/d), implement(s/ing), inject(ed), depends, dependency/dependencies, invoke(d/s), triggered, triggers*) | `usage` |
| 4 | an identifier and a weak definition word (*implementation(s), implemented, contract, interface, class, trait, source*) | `definition` |
| 5 | a path word (*route(s), routing, config(uration), migration(s), file(s), folder, directory*) and no identifier | `path` |
| 6 | any identifier | `definition` |
| 7 | otherwise | `keywords` |

Strong definition words beat usage words, so "where is X declared and who calls
it" becomes a symbol search; weak ones only count when no usage word is present.

### 4.3 Queries per intent, in fallback order

Every query starts with two filters:

- **Repository filter** `repo:^github\.com/ushahidi/platform$@78f81b4...`
  (`repo_filter()`): pins the search to the commit the vector database was
  built from, so the results line up with the local index and the ground truth.
- **Scope filter** `file:^(app|bootstrap|config|docs|routes|src)/`
  (`scope_filter()`): exactly the directories the vector database indexes
  (`config.INCLUDE_DIRS` and `config.DOC_DIRS`), so both engines search the same
  corpus and vendor or test files stay out.

| intent | queries tried in this order (after the two filters) |
|---|---|
| definition | `type:symbol [file:F] ID1` → `[file:F] ID1 ID2` → `[file:F] ID1` (when there are 2+ identifiers) |
| usage | `[file:F] ID1 ID2` → `[file:F] ID1` (2+ identifiers) → `type:symbol ID1` |
| path, file named | `type:path FILE` |
| path, path word | for each path word: `type:path WORD` → `file:WORD KW KW` |
| keywords (or no query produced above) | `"Phrase"` for each phrase → `KW1 KW2 KW3 KW4` → `KW1 KW2` → `KW1` (the question itself if there is no keyword) |

`[file:F]` is added when the question names a file. Keyword-pattern queries AND
their terms, so each fallback relaxes the previous query. `search_question()`
runs the list in order and stops at the first query with a result; every attempt
and its match count is returned and shown in the UI.

Bounds, so one request can never fan out into many Sourcegraph searches: the
list holds at most `MAX_QUERIES = 8` queries, and `search_question()` sends at
most `SOURCEGRAPH_MAX_ATTEMPTS` (default 4) of them, the LLM-written query
included. When those all come back empty, the warning says how many queries
were not tried. Before these bounds a 500-character question made of
Capitalised Word pairs ("Aa Bb, Aa Cc, ...") formulated 71 queries, each run
one after another with a 20 s timeout. The 33 benchmark questions formulate at
most 4 queries and never needed more than 3 attempts, so their results do not
change.

### 4.4 LLM variant: `formulate_query_llm` and prompt `query_formulation@v1`

`formulate_query_llm(question, complete)` asks a model for one query. The prompt
is a short task instruction plus a cookbook of query operators
(`sourcegraph.QUERY_COOKBOOK`):

```text
Translate the developer question into ONE Sourcegraph search query.

Sourcegraph query cookbook (keyword pattern type, filters are AND-ed):
  type:symbol Name             definitions of a class/function/method/trait
  Name                         every line mentioning Name (references, callers)
  type:path Name               files whose path contains Name
  file:routes/ posts           content search restricted to a path regex
  ...
The repository filter must stay exactly as given.

Always start with: repo:^github\.com/ushahidi/platform$@78f81b4...
Return only the query, on a single line, no explanation.

QUESTION: <question>
QUERY:
```

The reply is parsed defensively: the last non-empty line is used, backticks and a
leading `QUERY:` are stripped, and the repository filter is prepended if the
model dropped it, so an LLM query can never search outside the pinned
repository. `complete()` is passed in as a function, so `sourcegraph.py` never
imports the LLM layer. The same text is registered in `rag/prompts.py` as
`query_formulation@v1` (listed by `GET /api/stats`), and
`test_query_formulation_registers_the_sourcegraph_cookbook_verbatim` keeps the
two copies identical.

Where it is used: only `tools/sourcegraph_eval.py --llm`, which tries the LLM
query before the rule-based ones. `GET /api/sourcegraph` is rule-based only, so
a search never spends LLM tokens. **Not measured yet**: the saved report was
produced without `--llm`. To measure it (about one Groq call per question):

```bash
cd rag && python tools/sourcegraph_eval.py --llm --output ../reports/sourcegraph-vs-rag-llm-<date>.md
```

### 4.5 Eight real examples from the benchmark

Queries are shown after the repository and scope filters. "Tried" and "winning
query" come from `reports/sourcegraph-vs-rag-2026-10-21.md`; the fallback lists
were reproduced offline with `formulate_query()`. Ranks: position of the first
correct file in the top 10, `-` = not found.

| # | question | intent and extracted terms | queries in fallback order | tried | Sourcegraph | RAG hybrid |
|---|---|---|---|---|---|---|
| 1 | Where is the EntityExists contract defined? | definition; identifier `EntityExists` | **`type:symbol EntityExists`** → `EntityExists` | 1 | 1 | 1 |
| 10 | What happens if the exists() method returns false? | definition; identifier `exists` (from `exists()`) | **`type:symbol exists`** → `exists` | 1 | 1 | 5 |
| 8 | Which use cases call verifyEntityLoaded? | usage; identifier `verifyEntityLoaded` | **`verifyEntityLoaded`** → `type:symbol verifyEntityLoaded` | 1 | - | 8 |
| 4 | What exception is thrown when an entity cannot be found? | keywords `exception, thrown, entity, found` | `exception thrown entity found` → **`exception thrown`** → `exception` | 2 | - | 1 |
| 21 | How does the system prevent an unauthorized user from creating a post? | keywords `prevent, unauthorized, user, creating` | `prevent unauthorized user creating` → `prevent unauthorized` → **`prevent`** | 3 | - | 5 |
| 23 | Where is the permission to create a post checked? | keywords `permission, create, post, checked` | **`permission create post checked`** → `permission create` → `permission` | 1 | 1 | - |
| 25 | How does the system check whether a user has Manage Posts permission? | keywords `check, user, manage, posts`; phrase `Manage Posts` | **`"Manage Posts"`** → `check user manage posts` → `check user` → `check` | 1 | 2 | - |
| 33 | Where are the V5 API routes for posts defined? | path (path word `routes`, no identifier); keywords `api, routes, posts` | **`type:path routes`** → `file:routes api posts` | 1 | 4 | 3 |

What the examples show:

- **Named identifiers**: symbol search is precise. #1 and #10 land at rank 1;
  for #10 the hybrid RAG ranking only reaches rank 5.
- **"Who calls X"**: a content search for the name returns the definition and
  its docblock first (the top hit of #8 is `VerifyEntityLoaded.php:7`), and none
  of the eight calling use cases made the top 10. Sourcegraph has no notion of
  "caller" in a keyword query.
- **Relaxation is positional**: dropping words from the end kept the first word
  of #21, `prevent`, whose top hit is `config/session.php:176`. Dropping the most
  common words first might be a better order (not implemented, not measured).
- **Exact words win where embeddings fail**: #23 (`PostAuthorizer.php` at rank 1)
  and #25 (exact phrase "Manage Posts", rank 2) are questions the RAG hybrid
  ranking misses entirely.

## 5. Measured comparison with the RAG retrieval

Source: `reports/sourcegraph-vs-rag-2026-10-21.md` (run 2026-10-21 21:24). Setup:
the 33 questions of `rag/eval/questions.json`, top 10, Ushahidi `78f81b4b`, the
same scope directories, the same ground truth (a result counts when its file is
one of the question's relevant files). The RAG ranks are read from the saved
no-LLM run `reports/eval/2026-10-07-nollm-quietcpu.json` (single-repository
index, so no token cost and no cross-repository noise).

| system | MRR@10 | Hit@1 | Hit@3 | Hit@5 |
|---|---|---|---|---|
| Sourcegraph (rule-based queries) | 0.543 | 51.5% | 54.5% | 57.6% |
| RAG semantic (vector only) | 0.587 | 48.5% | 63.6% | 72.7% |
| RAG hybrid (vector + identifier scoring) | 0.610 | 51.5% | 66.7% | 75.8% |

Sourcegraph: 0 questions without any match, 0 request errors, no partial
results, 30 of 33 with the limit reached (only the first 10 matches requested),
server time per query mean 3,058 ms, max 14,961 ms. The saved report still
calls those 30 "partial results (server-side skips: shard-match-limit)":
`shard-match-limit` is how Sourcegraph reports the client's own `count:10`
limit, and `match_count` is exactly 10 in all 30 rows. Since 2026-10-22 the
client folds it into `limit_hit` and the report counts it as "limit reached"
(section 3.3).

### 5.1 By intent

The first three columns are from the report; the last two were counted from its
per-question table.

| intent | questions | Sourcegraph MRR@10 | Sourcegraph Hit@1 | correct file in top 10: Sourcegraph | correct file in top 10: RAG hybrid |
|---|---|---|---|---|---|
| definition | 11 | 0.924 | 90.9% | 11 | 11 |
| usage | 4 | 0.750 | 75.0% | 3 | 4 |
| keywords | 17 | 0.265 | 23.5% | 5 | 13 |
| path | 1 | 0.250 | 0.0% | 1 | 1 |
| all | 33 | 0.543 | 51.5% | 20 | 29 |

### 5.2 Head to head (Sourcegraph vs RAG hybrid)

| | questions | by intent |
|---|---|---|
| Sourcegraph ranks the correct file higher | 4: #10, #23, #24, #25 | 1 definition, 3 keywords |
| RAG hybrid ranks it higher | 13: #4, #6, #7, #8, #16, #18, #21, #22, #26, #27, #29, #32, #33 | 10 keywords, 1 definition, 1 usage, 1 path |
| tie | 16 | 9 definition, 3 usage, 4 keywords |

### 5.3 What it means

- **Same Hit@1, different profiles.** Both put the right file first on 17 of 33
  questions (51.5%), but for different questions. Sourcegraph is close to
  perfect when the question names an identifier (definition intent: MRR 0.924)
  and weak on paraphrased questions (keywords intent: the correct file is in the
  top 10 for 5 of 17 questions, against 13 of 17 for the hybrid ranking).
- **Paraphrase is where embeddings pay off.** 10 of the 13 RAG wins are
  keyword questions whose wording does not occur in the code ("how does the
  system prevent...").
- **The engines are complementary.** The hybrid ranking misses four questions
  (#23, #25, #28, #30); Sourcegraph ranks #23 first and #25 second. Only #28
  and #30 are missed by both. Merging Sourcegraph hits into the RAG candidate
  set (for example with reciprocal rank fusion) is the obvious next experiment;
  it is **not implemented and not measured**.
- **Latency.** Local retrieval takes about 0.06 s per question
  (`reports/rag-ablation-2026-10-21.md`); Sourcegraph's server time alone averaged
  3.1 s on the public instance. The Code Search tab therefore shows a
  "thinking" state while it waits, and Ask never waits for Sourcegraph.
- **The LLM reranker is not part of this comparison.** RAG with LLM reranking
  scored MRR@10 0.842 and Hit@1 78.8% in a separate run
  (`reports/eval/2026-10-07-full-rerank25.json`). To put it in the same report
  (costs no LLM tokens because the ranks are read from the saved file, but
  re-queries Sourcegraph 33 times):

  ```bash
  cd rag && python tools/sourcegraph_eval.py --rag-results ../reports/eval/2026-10-07-full-rerank25.json
  ```

Caveats: one run against a shared public instance, with `count:10`: Sourcegraph
stopped after the first 10 matches it found on 30 of 33 questions, so its top 10
are not a ranking of every match; an authenticated or self-hosted instance, or a
larger count, may rank differently (not measured). With 33 questions, one question moves Hit@k by
3.0 percentage points.

## 6. API endpoint and Code Search panel

### 6.1 `GET /api/sourcegraph`

| parameter | rule |
|---|---|
| `q` | the question or search text, 1 to 500 characters |
| `k` | results to return, 1 to 30, default 10 |

```bash
curl -s -G http://localhost:8080/api/sourcegraph \
     --data-urlencode 'q=Where is the EntityExists contract defined?' \
     --data-urlencode 'k=5'
```

Port 8080 is the dev VM's container; `python app.py` and the default
`docker compose up` listen on 8000. The response (built by
`sourcegraph.search_question`):

```text
{
  "question": "...",
  "formulation": {"intent", "identifiers", "keywords", "phrases", "file", "queries"},
  "attempts": [{"query", "match_count"}, ...],
  "query": "<the query that produced the results>",
  "results": [{"file", "repository", "start_line", "end_line", "class", "method",
               "type", "content", "url", "matches"?}, ...],
  "match_count", "duration_ms", "limit_hit", "skipped", "url", "warning"
}
```

The endpoint needs no vector database (it works before ingestion) and never
calls an LLM. Validation errors return 422; an unreachable, throttled or
truncated Sourcegraph response returns 502 with the reason.

### 6.2 Code Search panel

The Code Search tab sends the text to `GET /api/sourcegraph` (since
2026-10-27 it is the tab's only engine; the local index answers Ask). The
panel shows:

- the formulated query with its detected intent, and, when fallbacks ran, every
  query tried with its match count;
- the extracted identifiers and keywords as chips;
- matches shown and total, server time and round-trip time, a "limit hit" chip
  and an "Open in Sourcegraph" link that runs the same query in the web UI;
- each hit with a deep link to the exact line at the pinned commit, where
  Sourcegraph's own web UI takes over navigation.

"Explain" and "Suggest refactor" also work on Sourcegraph content and symbol
hits: the page sends file, lines and repository, and the server maps them to
the indexed chunk covering that line or reads those lines from the checkout
(`rag_api.resolve_chunk`). Path hits have no code to explain. A switch in the
panel turns Sourcegraph off for that browser (stored in `localStorage`), for
offline use or when the public instance is throttled; a failure shows
"Sourcegraph unavailable" with the server's reason while the local column keeps
working. The Sourcegraph column always searches the Ushahidi repository
(`config.SOURCEGRAPH_REPO`, github.com/ushahidi/platform at the pinned commit),
whatever the Code Search repository picker says; when another repository is
picked the panel says so and is dimmed.

## 7. Limits observed

- **Anonymous throttling.** After the first burst of evaluation requests on
  2026-10-21 the public instance answered every query in about 60 s
  (`reports/phase6-plan-2026-10-21.md`, "Status at the stop"). In the later saved
  run the slowest question took 22.2 s of wall time (14,961 ms reported by the
  server) and the mean was 5.2 s. `--pause` spaces requests out; according to
  the client's 429 message a token raises the limits. No token was used in any
  saved run.
- **The count limit, not partial results.** 30 of 33 benchmark queries
  reported the skip reason `shard-match-limit` with exactly 10 matches: the
  client's own `count:10` limit (`limit_hit`), not a throttled or partial
  search. Sourcegraph stops at the first 10 matches it finds, so a correct file
  that matches can still miss the top 10. Genuinely partial results
  (`shard-timeout` and the like, listed in `skipped`) did not occur in the
  saved run.
- **No ranking by meaning.** Results depend entirely on the formulated query;
  paraphrased questions fall back to AND-ed keywords (section 4.3).
- **Dependency on a third-party index.** The comparison is only valid while the
  instance indexes `github.com/ushahidi/platform` at the pinned commit; a
  self-hosted instance removes that dependency (section 9).

## 8. Running the evaluation

The tool imports no ML libraries (unless `--live-rag`), so it runs in the host
virtual environment. It writes `reports/sourcegraph-vs-rag-<date>.md` and
`.json`.

```bash
cd rag
python tools/sourcegraph_eval.py                         # rule-based queries vs the newest saved RAG run
python tools/sourcegraph_eval.py --questions 1,8,31      # a subset
python tools/sourcegraph_eval.py --pause 5               # gentler on the public instance (default 0.5 s)
python tools/sourcegraph_eval.py --rag-results ../reports/eval/2026-10-21-2140-semantic-hybrid.json
python tools/sourcegraph_eval.py --llm                   # LLM-written query first (Groq tokens)
python tools/sourcegraph_eval.py --instance http://localhost:7080   # self-hosted instance
python tools/sourcegraph_eval.py --k 10 --output ../reports/sourcegraph-vs-rag-custom.md
```

| flag | meaning |
|---|---|
| `--rag-results PATH` | `evaluate.py` JSON with per-question ranks; default: the newest one in `reports/eval/` (by its `when` field) |
| `--live-rag` | recompute semantic and hybrid ranks with the local vector database instead |
| `--llm` | try an LLM-formulated query before the rule-based ones |
| `--questions 1,8,31` | subset by question number |
| `--k` | results per query (default 10) |
| `--pause` | seconds between questions (default 0.5) |
| `--instance URL` | Sourcegraph base URL (default `SOURCEGRAPH_URL`) |
| `--output PATH` | Markdown report path (the `.json` is written next to it) |

Two things to know:

- The saved RAG run is chosen automatically only among runs that cover every
  evaluated question, preferring runs of the same repository (`--repo`, default
  `ushahidi` like the API); a run over all repositories would lower the RAG side
  (hybrid MRR@10 0.586 instead of 0.614, `reports/rag-ablation-2026-10-21.md`).
  `--rag-results` picks a run explicitly; a partial run is then scored on the
  questions it covers, and the report says so.
- `--live-rag` needs ChromaDB and the embedding model (the Docker image) and
  searches the same repository (`--repo`) as the Sourcegraph side.

## 9. Self-hosting Sourcegraph

A self-hosted instance gives its own rate limits, can index private repositories
(this project's own repository is private) and keeps queries in-house. It was
**not run on the dev VM**: the VM has about 5.4 GB of RAM, the hub container
alone used 612 MiB at idle (`docker stats`, 2026-10-21), and the
`sourcegraph/server:6.12.5040` image is 1.17 GB compressed. The prepared setup:

- `docker-compose.sourcegraph.yml`: single-container Sourcegraph on
  `127.0.0.1:7080`, named volumes for configuration (`/etc/sourcegraph`) and data
  (`/var/opt/sourcegraph`);
- `deploy/sourcegraph.md`: resource needs, adding `github.com/ushahidi/platform`
  as a code host, creating an access token, then
  `SOURCEGRAPH_URL=http://localhost:7080` and `SOURCEGRAPH_TOKEN=<token>`.

Verify sizes and the single-container instructions against Sourcegraph's
documentation for the version you deploy before relying on it.

## 10. Tests

| test file | covers |
|---|---|
| `rag/tests/test_sourcegraph.py` | SSE parsing (event order, multi-line data, CRLF); 0-based to 1-based conversion; symbol and path normalisation; `chunkMatches`; empty and truncated streams; a stream cut off mid-response (`IncompleteRead`), a dropped connection and a malformed URL raise `SourcegraphError`; caching, the 256-entry LRU bound, expiry and thread safety; `count:`/`timeout:` added once; `limit_hit` vs `skipped` for every skip reason; token header only when configured; repository pin; identifier extraction (code-shaped English words kept, one-letter parts and receivers dropped) and phrase extraction; intent rules; fallback order; at most 4 requests per question (counting fake client) and at most 8 formulated queries; LLM query keeps the repository filter and counts as an attempt |
| `rag/tests/test_sourcegraph_eval.py` | per-question rows (rank, query, empty results); request errors do not stop the run; loading saved RAG ranks and picking the newest run; report summary and head-to-head; rank comparison; `--questions` parsing |
| `rag/tests/fixtures/sourcegraph/*.sse` | recorded sourcegraph.com responses (content, symbol, path, regexp, empty) |

```bash
cd rag && python -m pytest -q tests/test_sourcegraph.py tests/test_sourcegraph_eval.py
```
