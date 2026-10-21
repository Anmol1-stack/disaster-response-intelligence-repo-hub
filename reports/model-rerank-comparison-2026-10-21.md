# LLM reranking: model comparison — 2026-10-21

33 benchmark questions, Ushahidi `78f81b4b`, repo filter `ushahidi`. Every run uses the same retrieval (vector search + hybrid scoring); only the model that reranks the top candidates changes. Rank = position of the first correct file in the top 10 (`-` = not found).

| model | LLM MRR@10 | Hit@1 | Hit@3 | Hit@5 | reranked / fallbacks | latency mean / max (s) |
|---|---|---|---|---|---|---|
| `qwen/qwen3.8-27b` | 0.853 | 78.8% | 87.9% | 97.0% | 33 / 0 | 23.4 / 34.5 |
| `openai/gpt-oss-20b` | 0.840 | 81.8% | 81.8% | 84.8% | 33 / 0 | 20.7 / 39.6 |
| `openai/gpt-oss-120b` | 0.845 | 81.8% | 81.8% | 87.9% | 33 / 0 | 20.8 / 34.3 |
| *no LLM (hybrid baseline)* | 0.614 | 51.5% | 66.7% | 75.8% | – | – |

A *fallback* is a question where the model's rerank failed (rate limit, error, unusable reply) and the hybrid order was kept; its rank then equals the hybrid rank.

## Per question

| # | hybrid | `qwen/qwen3.8-27b` | `openai/gpt-oss-20b` | `openai/gpt-oss-120b` | question |
|---|---|---|---|---|---|
| 1 | 1 | 1 | 1 | 1 | Where is the EntityExists contract defined? |
| 2 | 1 | 1 | 1 | 1 | What does EntityExists::exists() define? |
| 3 | 1 | 1 | 1 | 1 | Where is verifyEntityLoaded declared abstract and where is it implemented? |
| 4 | 1 | 1 | 1 | 1 | What exception is thrown when an entity cannot be found? |
| 5 | 1 | 1 | 1 | 1 | How does the system verify that an entity was actually loaded? |
| 6 | 2 | 2 | 1 | 1 | Which repository method is used to load an entity before verification? |
| 7 | 1 | 1 | 1 | 1 | Where is the actual implementation of verifyEntityLoaded? |
| 8 | 8 | 5 | 1 | 1 | Which use cases call verifyEntityLoaded? |
| 9 | 1 | 1 | 1 | 1 | Show me how the EntityExists interface is structured. |
| 10 | 5 | 1 | 8 | 8 | What happens if the exists() method returns false? |
| 11 | 1 | 1 | 1 | 1 | What happens after an entity is loaded in UpdateUsecase? |
| 12 | 1 | 1 | 1 | 1 | Where is verifyEntityLoaded implemented and which parts of the system call it? |
| 13 | 1 | 1 | 1 | 1 | Show me the code for the UpdateUsecase class. |
| 14 | 1 | 1 | 1 | 1 | What dependencies are injected into the UpdateUsecase? |
| 15 | 1 | 1 | 1 | 1 | How does the CreateSetPost usecase work? |
| 16 | 6 | 1 | 1 | 1 | Show me how a post is updated in the system. |
| 17 | 1 | 1 | 1 | 1 | What methods does the PostRepository provide? |
| 18 | 5 | 1 | 6 | 7 | How does the system handle fetching entities from the database? |
| 19 | 1 | 1 | 1 | 1 | Which classes implement the EntityExists contract? |
| 20 | 1 | 1 | 1 | 1 | Explain what the ReadUsecase does. |
| 21 | 5 | 2 | 1 | 1 | How does the system prevent an unauthorized user from creating a post? |
| 22 | 2 | 1 | 1 | 1 | Where is the user's role checked when creating a post? |
| 23 | - | 1 | 1 | 1 | Where is the permission to create a post checked? |
| 24 | 9 | 1 | 1 | 1 | How does the system determine which roles can create posts? |
| 25 | 10 | 3 | 4 | 4 | How does the system check whether a user has Manage Posts permission? |
| 26 | 7 | 4 | - | - | Show me the code that validates user permissions. |
| 27 | 3 | 1 | 1 | 1 | How does the API prevent unauthorized access to usecases? |
| 28 | - | 5 | - | 4 | What happens when a user without permissions tries to update a post? |
| 29 | 3 | 6 | 6 | 8 | Explain how roles are assigned to users in the system. |
| 30 | - | 1 | 1 | 1 | How does the system validate input data before creating a post? |
| 31 | 1 | 1 | 1 | 1 | Where is an incoming SMS report parsed? |
| 32 | 1 | 1 | 1 | 1 | Where is the map pin / post location logic? |
| 33 | 3 | 1 | 1 | 1 | Where are the V5 API routes for posts defined? |

Raw runs: `reports/eval/2026-10-21-model-qwen-qwen3-8-27b.json`, `reports/eval/2026-10-21-model-openai-gpt-oss-20b.json`, `reports/eval/2026-10-21-model-openai-gpt-oss-120b.json`

