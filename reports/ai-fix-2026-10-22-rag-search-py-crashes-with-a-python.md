# AI fix — rag-search-py-crashes-with-a-python — 2026-10-22 00:58

Repository `self` (`/home/vboxuser/disaster-response-intelligence-repo-hub`) at `117acf5`, model `qwen/qwen3.8-27b` (answered), retrieval: definitions at HEAD (DatabaseNotReadyError, get_retriever, DatabaseNotReadyError) + GET http://localhost:8080/api/search (repo=self, k=5; chunks re-read at HEAD).

## Issue

> rag/search.py crashes with a Python traceback when the vector database has not been built yet (retrieval.DatabaseNotReadyError is raised by get_retriever). It should print the error message, which says how to build the database, to stderr and exit with status 1, the way the web API answers 503 with that message.

## Retrieved context

| # | file | lines | origin | note |
|---|---|---|---|---|
| 1 | `rag/retrieval.py` | 486-487 | definition | definition of DatabaseNotReadyError |
| 2 | `rag/retrieval.py` | 1038-1055 | definition | definition of get_retriever |
| 3 | `rag/tests/test_app.py` | 17-18 | definition | definition of DatabaseNotReadyError |
| 4 | `rag/search.py` | 21-70 | api | main |
| 5 | `rag/search.py` | 1-18 | api | module |
| 6 | `rag/search.py` | 73-75 | api | module |

Prompt: 4758 chars (~1189 tokens), max_tokens 900.

## LLM reply

Unified diff (2203 ms, files: `rag/search.py`):

```diff
diff --git a/rag/search.py b/rag/search.py
--- a/rag/search.py
+++ b/rag/search.py
@@ -1,18 +1,20 @@
 """
 Command-line semantic code search.
 
 Usage:
     python search.py "where is incoming SMS report parsed"
     python search.py --no-llm "where is the map pin logic"
     python search.py --repo self --no-llm "how are legacy chunks tagged"
     python search.py --repo all "where are the repositories configured"
 
 Searches config.DEFAULT_REPO by default, the repository the API searches
 when a request names none ("all" = every indexed repository).
 """
 
 import argparse
+import sys
 
 import config
 import retrieval
 from evaluate import repo_option
@@ -38,7 +40,12 @@
 
     question = " ".join(args.question) or input("\nEnter your question: ")
 
-    result = retrieval.get_retriever().search(question, use_llm=not args.no_llm, repo=repo)
+    try:
+        result = retrieval.get_retriever().search(question, use_llm=not args.no_llm, repo=repo)
+    except retrieval.DatabaseNotReadyError as e:
+        print(str(e), file=sys.stderr)
+        sys.exit(1)
 
     print(
         "\nRanking:",
```

## Apply

Worktree `/home/vboxuser/disaster-response-intelligence-repo-hub/.ai-fix/rag-search-py-crashes-with-a-python` on branch `ai-fix/rag-search-py-crashes-with-a-python` (from `117acf5`).

Result: **applied with git apply --recount**

```text
git apply --recount --check: ok
```

Changed files: `rag/search.py`

## Tests

Result: **passed** - 728 passed, 1 skipped, 19 deselected in 11.94s

```text
........................................................................ [  9%]
........................................................................ [ 19%]
........................................................................ [ 29%]
........................................................................ [ 39%]
..................................s..................................... [ 49%]
........................................................................ [ 59%]
........................................................................ [ 69%]
........................................................................ [ 79%]
........................................................................ [ 88%]
........................................................................ [ 98%]
.........                                                                [100%]
728 passed, 1 skipped, 19 deselected in 11.94s
```

## Next steps

1. Review the change: `git -C /home/vboxuser/disaster-response-intelligence-repo-hub/.ai-fix/rag-search-py-crashes-with-a-python diff HEAD`
2. Keep it: commit on the branch (`git -C /home/vboxuser/disaster-response-intelligence-repo-hub/.ai-fix/rag-search-py-crashes-with-a-python commit -am "..."`) and `git cherry-pick`/merge `ai-fix/rag-search-py-crashes-with-a-python`, or apply the diff above to your working tree with `git apply`.
3. Drop it: `git worktree remove --force /home/vboxuser/disaster-response-intelligence-repo-hub/.ai-fix/rag-search-py-crashes-with-a-python && git branch -D ai-fix/rag-search-py-crashes-with-a-python`

Nothing was committed and the main working tree was not modified.
