# Retrieval evaluation — 2026-10-25 19:59 — live index: fine-tuned model + summaries, routing on, 2026-10-25

33 questions, top 10, Ushahidi `78f81b4b`, LLM (not used)

Settings: store=chroma, query_instruction=True, docs=True, repo=ushahidi, intent=routed

| system | MRR@10 | Hit@1 | Hit@3 | Hit@5 |
|---|---|---|---|---|
| semantic | 0.665 | 57.6% | 66.7% | 81.8% |
| hybrid | 0.727 | 66.7% | 75.8% | 78.8% |

Latency per question: mean 0.1 s, max 0.2 s (target from the brief: under 60 s).

## Per question (rank of first correct file; `-` = not in top 10)

| # | semantic | hybrid | question |
|---|---|---|---|
| 1 | 1 | 1 | Where is the EntityExists contract defined? |
| 2 | 1 | 1 | What does EntityExists::exists() define? |
| 3 | 1 | 1 | Where is verifyEntityLoaded declared abstract and where is it implemented? |
| 4 | 1 | 1 | What exception is thrown when an entity cannot be found? |
| 5 | 5 | 1 | How does the system verify that an entity was actually loaded? |
| 6 | 5 | 1 | Which repository method is used to load an entity before verification? |
| 7 | 5 | 1 | Where is the actual implementation of verifyEntityLoaded? |
| 8 | 7 | 7 | Which use cases call verifyEntityLoaded? |
| 9 | 1 | 1 | Show me how the EntityExists interface is structured. |
| 10 | 1 | 1 | What happens if the exists() method returns false? |
| 11 | 1 | 1 | What happens after an entity is loaded in UpdateUsecase? |
| 12 | 5 | 1 | Where is verifyEntityLoaded implemented and which parts of the system call it? |
| 13 | 1 | 1 | Show me the code for the UpdateUsecase class. |
| 14 | 1 | 1 | What dependencies are injected into the UpdateUsecase? |
| 15 | 1 | 1 | How does the CreateSetPost usecase work? |
| 16 | 4 | 5 | Show me how a post is updated in the system. |
| 17 | 1 | 1 | What methods does the PostRepository provide? |
| 18 | - | - | How does the system handle fetching entities from the database? |
| 19 | 1 | 1 | Which classes implement the EntityExists contract? |
| 20 | 2 | 1 | Explain what the ReadUsecase does. |
| 21 | 1 | 1 | How does the system prevent an unauthorized user from creating a post? |
| 22 | 1 | 1 | Where is the user's role checked when creating a post? |
| 23 | 1 | 9 | Where is the permission to create a post checked? |
| 24 | 8 | - | How does the system determine which roles can create posts? |
| 25 | 2 | 2 | How does the system check whether a user has Manage Posts permission? |
| 26 | 3 | 3 | Show me the code that validates user permissions. |
| 27 | 8 | 10 | How does the API prevent unauthorized access to usecases? |
| 28 | 1 | 1 | What happens when a user without permissions tries to update a post? |
| 29 | - | - | Explain how roles are assigned to users in the system. |
| 30 | 6 | 9 | How does the system validate input data before creating a post? |
| 31 | 1 | 1 | Where is an incoming SMS report parsed? |
| 32 | 1 | 2 | Where is the map pin / post location logic? |
| 33 | 1 | 1 | Where are the V5 API routes for posts defined? |
