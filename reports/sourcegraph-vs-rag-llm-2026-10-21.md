# Sourcegraph vs RAG retrieval — 2026-10-21 23:28

> **Note (2026-10-22):** "partial results (server-side skips: shard-match-limit)" below is the
> client's own `count:10` limit being reached, not missing results: Sourcegraph reports that limit as
> `shard-match-limit`. The client and this report's generator now report it separately as
> "limit reached" (`rag/sourcegraph.py`, `rag/tools/sourcegraph_eval.py`); the measurements are unchanged.

33 benchmark questions, top 10, Ushahidi `78f81b4b`.
Sourcegraph instance: `https://sourcegraph.com` (search API, queries pinned to the commit; scope `file:^(app|bootstrap|config|docs|routes|src)/`). RAG ranks from: `2026-10-21-model-qwen-qwen3-8-27b.json`.

Rank = position of the first correct file in the top 10; `-` = not found.

| system | MRR@10 | Hit@1 | Hit@3 | Hit@5 |
|---|---|---|---|---|
| sourcegraph | 0.472 | 45.5% | 45.5% | 48.5% |
| semantic | 0.587 | 48.5% | 63.6% | 72.7% |
| hybrid | 0.614 | 51.5% | 66.7% | 75.8% |
| llm | 0.853 | 78.8% | 87.9% | 97.0% |

Sourcegraph: 0 question(s) with no match at all, 0 request error(s), 30 with partial results (server-side skips: shard-match-limit), server time per query mean 4265 ms, max 13152 ms.

## By query type

| intent | questions | MRR@10 | Hit@1 |
|---|---|---|---|
| definition | 11 | 0.924 | 90.9% |
| keywords | 17 | 0.191 | 17.6% |
| path | 1 | 0.000 | 0.0% |
| usage | 4 | 0.542 | 50.0% |

## Head to head (Sourcegraph vs RAG hybrid)

- Sourcegraph ranks the correct file higher on **4** question(s): #10, #16, #22, #25.
- RAG hybrid ranks it higher on **14** question(s): #4, #6, #7, #8, #12, #18, #21, #24, #26, #27, #29, #31, #32, #33.
- Tie on 15.

## Per question

| # | sourcegraph | semantic | hybrid | llm | intent | tries | query (after the repo/scope filters) | question |
|---|---|---|---|---|---|---|---|---|
| 1 | 1 | 1 | 1 | 1 | definition | 1 | `repo:^github\.com/ushahidi/platform$@78f81b4be6c9aa7cc0a49d6b9d53cf744f45d382 type:symbol EntityExists` | Where is the EntityExists contract defined? |
| 2 | 1 | 1 | 1 | 1 | definition | 2 | `type:symbol EntityExists` | What does EntityExists::exists() define? |
| 3 | 1 | 1 | 1 | 1 | definition | 1 | `repo:^github\.com/ushahidi/platform$@78f81b4be6c9aa7cc0a49d6b9d53cf744f45d382 type:symbol verifyEntityLoaded` | Where is verifyEntityLoaded declared abstract and where is it implemented? |
| 4 | - | 6 | 1 | 1 | keywords | 3 | `exception thrown` | What exception is thrown when an entity cannot be found? |
| 5 | 1 | 4 | 1 | 1 | keywords | 2 | `verify entity loaded` | How does the system verify that an entity was actually loaded? |
| 6 | - | 1 | 2 | 2 | keywords | 1 | `repo:^github\.com/ushahidi/platform$@78f81b4be6c9aa7cc0a49d6b9d53cf744f45d382 type:symbol load` | Which repository method is used to load an entity before verification? |
| 7 | 6 | 3 | 1 | 1 | definition | 1 | `repo:^github\.com/ushahidi/platform$@78f81b4be6c9aa7cc0a49d6b9d53cf744f45d382 type:symbol verifyEntityLoaded` | Where is the actual implementation of verifyEntityLoaded? |
| 8 | - | 3 | 8 | 5 | usage | 1 | `repo:^github\.com/ushahidi/platform$@78f81b4be6c9aa7cc0a49d6b9d53cf744f45d382 verifyEntityLoaded` | Which use cases call verifyEntityLoaded? |
| 9 | 1 | 1 | 1 | 1 | definition | 1 | `repo:^github\.com/ushahidi/platform$@78f81b4be6c9aa7cc0a49d6b9d53cf744f45d382 type:symbol EntityExists` | Show me how the EntityExists interface is structured. |
| 10 | 1 | 1 | 5 | 1 | definition | 1 | `repo:^github\.com/ushahidi/platform$@78f81b4be6c9aa7cc0a49d6b9d53cf744f45d382 type:symbol exists` | What happens if the exists() method returns false? |
| 11 | 1 | 1 | 1 | 1 | definition | 1 | `repo:^github\.com/ushahidi/platform$@78f81b4be6c9aa7cc0a49d6b9d53cf744f45d382 type:symbol UpdateUsecase` | What happens after an entity is loaded in UpdateUsecase? |
| 12 | 6 | 3 | 1 | 1 | usage | 1 | `repo:^github\.com/ushahidi/platform$@78f81b4be6c9aa7cc0a49d6b9d53cf744f45d382 type:symbol verifyEntityLoaded` | Where is verifyEntityLoaded implemented and which parts of the system call it? |
| 13 | 1 | 1 | 1 | 1 | definition | 1 | `repo:^github\.com/ushahidi/platform$@78f81b4be6c9aa7cc0a49d6b9d53cf744f45d382 type:symbol UpdateUsecase` | Show me the code for the UpdateUsecase class. |
| 14 | 1 | 1 | 1 | 1 | usage | 1 | `repo:^github\.com/ushahidi/platform$@78f81b4be6c9aa7cc0a49d6b9d53cf744f45d382 type:symbol UpdateUsecase` | What dependencies are injected into the UpdateUsecase? |
| 15 | 1 | 1 | 1 | 1 | definition | 1 | `repo:^github\.com/ushahidi/platform$@78f81b4be6c9aa7cc0a49d6b9d53cf744f45d382 type:symbol CreateSetPost` | How does the CreateSetPost usecase work? |
| 16 | 1 | 6 | 6 | 1 | keywords | 1 | `repo:^github\.com/ushahidi/platform$@78f81b4be6c9aa7cc0a49d6b9d53cf744f45d382 type:symbol updatePost` | Show me how a post is updated in the system. |
| 17 | 1 | 1 | 1 | 1 | definition | 1 | `repo:^github\.com/ushahidi/platform$@78f81b4be6c9aa7cc0a49d6b9d53cf744f45d382 type:symbol PostRepository` | What methods does the PostRepository provide? |
| 18 | - | 4 | 5 | 1 | keywords | 1 | `repo:^github\.com/ushahidi/platform$@78f81b4be6c9aa7cc0a49d6b9d53cf744f45d382 type:symbol fetch` | How does the system handle fetching entities from the database? |
| 19 | 1 | 1 | 1 | 1 | usage | 1 | `repo:^github\.com/ushahidi/platform$@78f81b4be6c9aa7cc0a49d6b9d53cf744f45d382 type:symbol EntityExists` | Which classes implement the EntityExists contract? |
| 20 | 1 | 6 | 1 | 1 | definition | 1 | `repo:^github\.com/ushahidi/platform$@78f81b4be6c9aa7cc0a49d6b9d53cf744f45d382 type:symbol ReadUsecase` | Explain what the ReadUsecase does. |
| 21 | - | 4 | 5 | 2 | keywords | 1 | `repo:^github\.com/ushahidi/platform$@78f81b4be6c9aa7cc0a49d6b9d53cf744f45d382 type:symbol createPost` | How does the system prevent an unauthorized user from creating a post? |
| 22 | 1 | 1 | 2 | 1 | keywords | 1 | `repo:^github\.com/ushahidi/platform$@78f81b4be6c9aa7cc0a49d6b9d53cf744f45d382 type:symbol role file:post` | Where is the user's role checked when creating a post? |
| 23 | - | - | - | 1 | keywords | 1 | `repo:^github\.com/ushahidi/platform$@78f81b4be6c9aa7cc0a49d6b9d53cf744f45d382 type:symbol "create" "post"` | Where is the permission to create a post checked? |
| 24 | - | 1 | 9 | 1 | keywords | 1 | `repo:^github\.com/ushahidi/platform$@78f81b4be6c9aa7cc0a49d6b9d53cf744f45d382 type:symbol "canCreate"` | How does the system determine which roles can create posts? |
| 25 | 4 | - | 10 | 3 | keywords | 1 | `repo:^github\.com/ushahidi/platform$@78f81b4be6c9aa7cc0a49d6b9d53cf744f45d382 "Manage Posts"` | How does the system check whether a user has Manage Posts permission? |
| 26 | - | 8 | 7 | 4 | keywords | 3 | `validates user` | Show me the code that validates user permissions. |
| 27 | - | 1 | 3 | 1 | keywords | 1 | `repo:^github\.com/ushahidi/platform$@78f81b4be6c9aa7cc0a49d6b9d53cf744f45d382 type:symbol usecases` | How does the API prevent unauthorized access to usecases? |
| 28 | - | - | - | 5 | keywords | 1 | `repo:^github\.com/ushahidi/platform$@78f81b4be6c9aa7cc0a49d6b9d53cf744f45d382 type:symbol updatePost` | What happens when a user without permissions tries to update a post? |
| 29 | - | 2 | 3 | 6 | keywords | 1 | `repo:^github\.com/ushahidi/platform$@78f81b4be6c9aa7cc0a49d6b9d53cf744f45d382 type:symbol role` | Explain how roles are assigned to users in the system. |
| 30 | - | - | - | 1 | keywords | 1 | `repo:^github\.com/ushahidi/platform$@78f81b4be6c9aa7cc0a49d6b9d53cf744f45d382 type:symbol validate file:post` | How does the system validate input data before creating a post? |
| 31 | - | 1 | 1 | 1 | keywords | 1 | `repo:^github\.com/ushahidi/platform$@78f81b4be6c9aa7cc0a49d6b9d53cf744f45d382 type:symbol parse` | Where is an incoming SMS report parsed? |
| 32 | - | 2 | 1 | 1 | keywords | 2 | `map pin post location` | Where is the map pin / post location logic? |
| 33 | - | - | 3 | 1 | path | 1 | `repo:^github\.com/ushahidi/platform$@78f81b4be6c9aa7cc0a49d6b9d53cf744f45d382 file:routes/ posts` | Where are the V5 API routes for posts defined? |

## Reading the numbers

- Sourcegraph is exact: a symbol or keyword either occurs or it does not. It is strongest when the question names an identifier (`type:symbol`), and it cannot rank by meaning, so paraphrased questions depend entirely on query formulation.
- The RAG retrieval embeds the question, so wording that never appears in the code can still find the right chunk, at the cost of occasionally ranking look-alike code first.
- Both see the same corpus (the directories the vector database indexes), the same commit and the same ground truth, so the ranks are directly comparable.
