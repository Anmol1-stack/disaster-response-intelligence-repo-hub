# RAG retrieval ablation — 2026-10-21 21:39

33 questions, top 10, no LLM. Collection `ushahidi_code`: self 663 chunks (a79c605), ushahidi 5698 chunks (78f81b4b); total 6361. Embedding model `BAAI/bge-base-en-v1.5`.

Findings re-rendered on 2026-10-22 from `rag-ablation-2026-10-21.json` with `tools/rag_ablation.py --from-json` (wording now chosen from the questions that moved); the measurements are those of the run above.

## Results

| configuration | store | semantic MRR@10 | hybrid MRR@10 | hybrid Hit@1 | hybrid Hit@3 | hybrid Hit@5 | mean s/question | vector query ms | max s |
|---|---|---|---|---|---|---|---|---|---|
| baseline (chroma, 30 cand., docs, instruction, all repos) | chroma | 0.425 | 0.586 | 48.5% | 66.7% | 69.7% | 0.06 | 5 | 0.10 |
| store=faiss | faiss | 0.417 | 0.571 | 45.5% | 66.7% | 69.7% | 0.05 | 3 | 0.08 |
| candidates=10 | chroma | 0.425 | 0.596 | 51.5% | 60.6% | 72.7% | 0.06 | 5 | 0.09 |
| candidates=50 | chroma | 0.425 | 0.582 | 48.5% | 66.7% | 69.7% | 0.07 | 11 | 0.12 |
| no doc chunks | chroma | 0.597 | 0.614 | 51.5% | 66.7% | 75.8% | 0.06 | 15 | 0.07 |
| no query instruction | chroma | 0.478 | 0.566 | 48.5% | 57.6% | 69.7% | 0.05 | 6 | 0.08 |
| repo=ushahidi | chroma | 0.587 | 0.614 | 51.5% | 66.7% | 75.8% | 0.07 | 17 | 0.08 |

## Findings

1. Baseline (Chroma, 30 candidates): hybrid scoring moves MRR@10 from 0.425 (semantic) to 0.586 and Hit@1 from 27.3% to 48.5%, so the identifier/structural bonuses on top of the cosine score help on this question set.
2. FAISS (exact IndexFlatIP over the same stored vectors) vs Chroma HNSW: hybrid MRR@10 0.571 vs 0.586 (-0.015); 0 question(s) improved and 1 worsened ([32]), i.e. the HNSW approximation changes the candidate set at the margin. Mean vector-query time 3 ms (FAISS) vs 5 ms (Chroma); the FAISS index took 583 ms to build from the stored embeddings. End-to-end 0.06 s (Chroma) vs 0.05 s (FAISS) per question.
3. Candidates: 10 -> hybrid MRR@10 0.596 (+0.010, Hit@1 +3.0 pp, Hit@3 -6.1 pp, 7 up / 2 down, 2 question(s) leave the top 10); 50 -> 0.582 (-0.004, Hit@1 +0.0 pp, 0 up / 3 down). With only 10 neighbours fewer far-away chunks can collect identifier bonuses and overtake the right one, which lifts MRR, but the hybrid stage can only promote what the vector stage returned, so questions whose answer sits at vector rank 11-30 are lost. Going to 50: 3 question(s) move (3 down: q18 9->10, q24 9->-, q26 7->8), a net MRR change of only -0.004: every move is at rank 7 or lower, where 1/rank changes little.
4. Without markdown chunks: hybrid MRR@10 0.614 (+0.028, Hit@1 +3.0 pp; 5 up / 0 down, questions [4, 6, 18, 21, 25]); semantic MRR@10 0.597 vs 0.425. Documentation sections compete with code for the top slots on these questions, so excluding them helps when the ground truth is a code file.
5. Without the BGE query instruction: semantic MRR@10 0.478 (+0.053) but hybrid 0.566 (-0.020, Hit@1 +0.0 pp, Hit@3 -9.1 pp; 4 up / 7 down). The two stages disagree: the plain question embeds closer to code that quotes the same identifiers (semantic up), yet the resulting candidate set gives the identifier bonuses less to work with (hybrid down), so the instruction stays on.
6. Repository filter (repo=ushahidi): hybrid MRR@10 0.614 (+0.028, Hit@1 +3.0 pp; 5 up / 0 down, questions [4, 6, 18, 21, 25]); semantic MRR@10 0.587; vector query mean 17 ms vs 5 ms unfiltered (Chroma's filtered HNSW search is slower, still far below 1 s). Exactly the same questions move as with 'no doc chunks': the chunks that displaced Ushahidi code were markdown chunks of the second repository (this project's own reports quote the benchmark questions), so the repository filter - which the API applies by default (config.DEFAULT_REPO) - removes the cross-repository noise without giving up documentation search.
7. Best hybrid MRR@10 in this study: 0.614 (no doc chunks, repo=ushahidi; Hit@1 51.5%, Hit@5 75.8%). Every configuration answers under the 60 s target (slowest mean 0.07 s, max 0.12 s per question), so latency does not decide between them. The service runs with the project's chosen setting (Chroma, 30 candidates, docs kept, query instruction on, repository filter ushahidi; set in config.py / retrieval.py, not chosen by this script), which is the 'repo=ushahidi' row: hybrid MRR@10 0.614, the best measured.

## Per question (rank of first correct file in the hybrid ordering; `-` = not in top 10)

| # | baseline | store=faiss | candidates=10 | candidates=50 | no doc chunks | no query instruction | repo=ushahidi | question |
|---|---|---|---|---|---|---|---|---|
| 1 | 1 | 1 | 1 | 1 | 1 | 1 | 1 | Where is the EntityExists contract defined? |
| 2 | 1 | 1 | 1 | 1 | 1 | 1 | 1 | What does EntityExists::exists() define? |
| 3 | 1 | 1 | 1 | 1 | 1 | 1 | 1 | Where is verifyEntityLoaded declared abstract and where is it implemented? |
| 4 | 2 | 2 | - | 2 | 1 | 7 | 1 | What exception is thrown when an entity cannot be found? |
| 5 | 1 | 1 | 1 | 1 | 1 | 1 | 1 | How does the system verify that an entity was actually loaded? |
| 6 | 3 | 3 | 3 | 3 | 2 | 4 | 2 | Which repository method is used to load an entity before verification? |
| 7 | 1 | 1 | 1 | 1 | 1 | 1 | 1 | Where is the actual implementation of verifyEntityLoaded? |
| 8 | 8 | 8 | 5 | 8 | 8 | 8 | 8 | Which use cases call verifyEntityLoaded? |
| 9 | 1 | 1 | 1 | 1 | 1 | 1 | 1 | Show me how the EntityExists interface is structured. |
| 10 | 5 | 5 | 5 | 5 | 5 | 4 | 5 | What happens if the exists() method returns false? |
| 11 | 1 | 1 | 1 | 1 | 1 | 1 | 1 | What happens after an entity is loaded in UpdateUsecase? |
| 12 | 1 | 1 | 1 | 1 | 1 | 1 | 1 | Where is verifyEntityLoaded implemented and which parts of the system call it? |
| 13 | 1 | 1 | 1 | 1 | 1 | 1 | 1 | Show me the code for the UpdateUsecase class. |
| 14 | 1 | 1 | 1 | 1 | 1 | 1 | 1 | What dependencies are injected into the UpdateUsecase? |
| 15 | 1 | 1 | 1 | 1 | 1 | 1 | 1 | How does the CreateSetPost usecase work? |
| 16 | 6 | 6 | 4 | 6 | 6 | 4 | 6 | Show me how a post is updated in the system. |
| 17 | 1 | 1 | 1 | 1 | 1 | 1 | 1 | What methods does the PostRepository provide? |
| 18 | 9 | 9 | 9 | 10 | 5 | - | 5 | How does the system handle fetching entities from the database? |
| 19 | 1 | 1 | 1 | 1 | 1 | 1 | 1 | Which classes implement the EntityExists contract? |
| 20 | 1 | 1 | 1 | 1 | 1 | 1 | 1 | Explain what the ReadUsecase does. |
| 21 | 7 | 7 | 6 | 7 | 5 | 9 | 5 | How does the system prevent an unauthorized user from creating a post? |
| 22 | 2 | 2 | 2 | 2 | 2 | 3 | 2 | Where is the user's role checked when creating a post? |
| 23 | - | - | - | - | - | - | - | Where is the permission to create a post checked? |
| 24 | 9 | 9 | 4 | - | 9 | 8 | 9 | How does the system determine which roles can create posts? |
| 25 | - | - | - | - | 10 | 10 | 10 | How does the system check whether a user has Manage Posts permission? |
| 26 | 7 | 7 | 6 | 8 | 7 | 8 | 7 | Show me the code that validates user permissions. |
| 27 | 3 | 3 | 1 | 3 | 3 | 3 | 3 | How does the API prevent unauthorized access to usecases? |
| 28 | - | - | - | - | - | - | - | What happens when a user without permissions tries to update a post? |
| 29 | 3 | 3 | 2 | 3 | 3 | 5 | 3 | Explain how roles are assigned to users in the system. |
| 30 | - | - | - | - | - | - | - | How does the system validate input data before creating a post? |
| 31 | 1 | 1 | 1 | 1 | 1 | 1 | 1 | Where is an incoming SMS report parsed? |
| 32 | 1 | 2 | 1 | 1 | 1 | 1 | 1 | Where is the map pin / post location logic? |
| 33 | 3 | 3 | - | 3 | 3 | 3 | 3 | Where are the V5 API routes for posts defined? |
