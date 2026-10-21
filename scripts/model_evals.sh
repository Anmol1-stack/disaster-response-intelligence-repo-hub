#!/usr/bin/env bash
# Full 33-question LLM-rerank evaluation, once per Groq model, then one
# comparison report (course topic: "Evaluate the capabilities of
# different code models").
#
# Each run uses the same retrieval (repo=ushahidi, the API default) and
# lets one model rerank the top RERANK_TOP_K hybrid candidates, so the
# only variable is the model. Runs one after another in the Docker image
# that has the full ML stack (one torch process at a time on a small VM).
#
# Usage (repo root):
#     scripts/model_evals.sh                                   # the three default Groq models
#     MODELS="openai/gpt-oss-20b" scripts/model_evals.sh       # a subset
#     IMAGE=disaster-response-rag:phase6 PAUSE=4 scripts/model_evals.sh
#
# Cost: ~2-3K input tokens per question per model (~100K per model for
# 33 questions) on the Groq free tier; keys come from .env.
#
# Outputs:
#     reports/eval/<date>-model-<slug>.json / .log      one run per model
#     reports/model-rerank-comparison-<date>.md         the comparison
set -uo pipefail

cd "$(dirname "$0")/.."

IMAGE=${IMAGE:-disaster-response-rag:phase6}
PAUSE=${PAUSE:-4}
DATE=$(date +%F)
MODELS=${MODELS:-"qwen/qwen3.8-27b openai/gpt-oss-20b openai/gpt-oss-120b"}

if [ ! -f .env ]; then
    echo "No .env with GROQ_API_KEYS found: nothing to evaluate." >&2
    exit 1
fi

outputs=()

for model in $MODELS; do

    slug=$(echo "$model" | tr '/:.' '---')
    json="reports/eval/$DATE-model-$slug.json"
    log="reports/eval/$DATE-model-$slug.log"

    echo "== $model -> $json"

    # OLLAMA_MODEL is cleared: a rerank never falls back to the local model,
    # so a failed request shows up as a fallback instead of another model
    docker run --rm --memory=1500m --entrypoint "" -w /app/rag \
        -v "$PWD/rag:/app/rag" \
        -v "$PWD/reports:/app/reports" \
        -v "$PWD/rag/chroma_db:/data/chroma_db" \
        --env-file .env -e OLLAMA_MODEL= \
        "$IMAGE" \
        python -u evaluate.py --repo ushahidi --model "$model" --pause "$PAUSE" \
            --label "model comparison: $model" --output "/app/$json" \
        2>&1 | tee "$log" | grep -E "^ ?[0-9]+\. |^(semantic|hybrid|llm) |Latency|written|unavailable" || true

    [ -s "$json" ] && outputs+=("$json")
done

if [ ${#outputs[@]} -eq 0 ]; then
    echo "No run produced results." >&2
    exit 1
fi

python3 scripts/model_evals_report.py "${outputs[@]}" > "reports/model-rerank-comparison-$DATE.md"

echo "Comparison written to reports/model-rerank-comparison-$DATE.md"
