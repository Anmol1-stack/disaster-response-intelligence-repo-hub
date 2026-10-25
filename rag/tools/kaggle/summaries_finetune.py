"""
Kaggle GPU job (T4 x2): index-time code summaries + embedding fine-tuning
for the Ushahidi chunks. Runs as a Kaggle "script" kernel; nothing here
runs on the dev VM.

Input (a private Kaggle dataset):
    ushahidi_chunks.jsonl   tools/export_chunks.py --repo ushahidi
    questions.json          eval/questions.json (the 33-question benchmark)

Stages
1. Generation (both GPUs, one worker process each): an open code model
   (Qwen2.5-Coder-3B-Instruct, greedy) writes for every chunk
   SUMMARY - one plain-English sentence on what the code does,
   Q1 - a question that names the class/method,
   Q2 - the same need in everyday words without identifiers.
2. Fine-tuning: BAAI/bge-base-en-v1.5 on (question, chunk text) pairs with
   in-batch negatives (MultipleNegativesRankingLoss, one epoch). The
   benchmark questions are never used for training.
3. Evaluation + export: chunk texts without (A) and with the summary
   prepended (B) are embedded with the base and the fine-tuned model; the
   33 benchmark questions are scored exactly like evaluate.py (rank of the
   first chunk from a relevant file in the top 10).

Output (/kaggle/working): generations.jsonl, emb_{base,ft}_{A,B}.npy,
q_{base,ft}.npy, metrics.json, bge-ushahidi-ft/ (the fine-tuned model).
"""

import glob
import json
import os
import random
import re
import subprocess
import sys
import time

WORK = "/kaggle/working"
LLM = os.environ.get("DRIH_LLM", "Qwen/Qwen2.5-Coder-3B-Instruct")
BASE_MODEL = "BAAI/bge-base-en-v1.5"
QUERY_INSTRUCTION = "Represent this sentence for searching relevant passages: "
GEN_BATCH = 32
CODE_CHARS = 1600
SEED = 7


def log(message):
    print(time.strftime("%H:%M:%S"), message, flush=True)


def find_input(name):
    matches = glob.glob(f"/kaggle/input/**/{name}", recursive=True)
    if not matches:
        raise FileNotFoundError(name)
    return matches[0]


def load_chunks():
    with open(find_input("ushahidi_chunks.jsonl"), encoding="utf-8") as handle:
        return [json.loads(line) for line in handle]


def prompt_messages(row):
    meta = row["metadata"]
    where = meta["source"]
    if meta.get("class"):
        where += f", {meta.get('class_kind') or 'class'} {meta['class']}"
    if meta.get("method"):
        where += f", {'section' if meta.get('type') == 'doc' else 'method'} {meta['method']}"
    body = row["document"][:CODE_CHARS]
    kind = "Documentation section" if meta.get("type") == "doc" else "PHP code"
    return [
        {"role": "system", "content": "You document the Ushahidi crisis-mapping platform (PHP, Laravel) for developers who are new to it."},
        {"role": "user", "content": (
            f"{kind} from {where}:\n```\n{body}\n```\n"
            "Answer with exactly three lines and nothing else:\n"
            "SUMMARY: one plain-English sentence (at most 25 words) saying what this does and what it is for. Do not start with 'This'.\n"
            "Q1: a question a new developer could ask that this answers, naming the class, method or file.\n"
            "Q2: the same need asked in everyday words, without any class, method or file names."
        )},
    ]


LINE = re.compile(r"^\s*(SUMMARY|Q1|Q2)\s*[:\-]\s*(.+?)\s*$", re.IGNORECASE | re.MULTILINE)


def parse_generation(text):
    """{"summary", "q1", "q2"} from the model's three lines; missing parts are ''."""
    found = {"summary": "", "q1": "", "q2": ""}
    for label, value in LINE.findall(text or ""):
        key = label.lower()
        if not found[key]:
            found[key] = value.strip().strip('"').strip()
    return found


def worker(gpu, part, parts, out_path):
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(LLM, padding_side="left")
    if tokenizer.pad_token is None:
        tokenizer.pad_token = tokenizer.eos_token
    model = AutoModelForCausalLM.from_pretrained(LLM, torch_dtype=torch.float16, device_map={"": 0})
    model.eval()

    rows = load_chunks()[part::parts]
    done = set()
    if os.path.exists(out_path):
        with open(out_path, encoding="utf-8") as handle:
            done = {json.loads(line)["i"] for line in handle}
    prompts = [(row["i"], tokenizer.apply_chat_template(prompt_messages(row), tokenize=False, add_generation_prompt=True))
               for row in rows if row["i"] not in done]
    prompts.sort(key=lambda item: len(item[1]))
    log(f"[gpu {gpu}] {len(prompts)} prompts with {LLM}")
    started = time.time()
    with open(out_path, "a", encoding="utf-8") as out:
        for start in range(0, len(prompts), GEN_BATCH):
            batch = prompts[start:start + GEN_BATCH]
            encoded = tokenizer([text for _, text in batch], return_tensors="pt", padding=True).to("cuda")
            with torch.no_grad():
                generated = model.generate(**encoded, max_new_tokens=110, do_sample=False,
                                           pad_token_id=tokenizer.pad_token_id)
            texts = tokenizer.batch_decode(generated[:, encoded["input_ids"].shape[1]:], skip_special_tokens=True)
            for (index, _), text in zip(batch, texts, strict=True):
                out.write(json.dumps({"i": index, "raw": text, **parse_generation(text)}, ensure_ascii=False) + "\n")
            out.flush()
            if (start // GEN_BATCH) % 20 == 0:
                log(f"[gpu {gpu}] {start + len(batch)}/{len(prompts)} after {time.time() - started:.0f}s")


def generate_all():
    import torch

    gpus = max(1, torch.cuda.device_count())
    parts = [f"{WORK}/gen_part{p}.jsonl" for p in range(gpus)]
    script = os.path.abspath(sys.argv[0])
    procs = []
    for gpu in range(gpus):
        env = dict(os.environ, CUDA_VISIBLE_DEVICES=str(gpu))
        procs.append(subprocess.Popen([sys.executable, script, "worker", str(gpu), str(gpu), str(gpus), parts[gpu]], env=env))
    codes = [proc.wait() for proc in procs]
    log(f"workers finished with exit codes {codes}")
    merged = {}
    for path in parts:
        if os.path.exists(path):
            with open(path, encoding="utf-8") as handle:
                for line in handle:
                    row = json.loads(line)
                    merged[row["i"]] = row
    with open(f"{WORK}/generations.jsonl", "w", encoding="utf-8") as out:
        for index in sorted(merged):
            out.write(json.dumps(merged[index], ensure_ascii=False) + "\n")
    return merged


def text_with_summary(row, summary):
    return f"Summary: {summary}\n{row['text']}" if summary else row["text"]


def ensure_sentence_transformers():
    try:
        import sentence_transformers  # noqa: F401
    except ImportError:
        subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "sentence-transformers==3.4.1"])


def fine_tune(chunks, generations):
    from sentence_transformers import InputExample, SentenceTransformer, losses
    from sentence_transformers.datasets import NoDuplicatesDataLoader

    rng = random.Random(SEED)
    examples = []
    for row in chunks:
        gen = generations.get(row["i"]) or {}
        for question in (gen.get("q1", ""), gen.get("q2", "")):
            if 15 <= len(question) <= 240:
                document = text_with_summary(row, gen.get("summary", "")) if rng.random() < 0.5 else row["text"]
                examples.append(InputExample(texts=[QUERY_INSTRUCTION + question, document]))
    rng.shuffle(examples)
    log(f"fine-tuning on {len(examples)} synthetic (question, chunk) pairs")
    model = SentenceTransformer(BASE_MODEL, device="cuda")
    model.max_seq_length = 512
    loader = NoDuplicatesDataLoader(examples, batch_size=32)
    loss = losses.MultipleNegativesRankingLoss(model)
    steps = len(loader)
    model.fit(train_objectives=[(loader, loss)], epochs=1, warmup_steps=int(0.1 * steps),
              optimizer_params={"lr": 2e-5}, use_amp=True, show_progress_bar=False)
    path = f"{WORK}/bge-ushahidi-ft"
    model.save(path)
    return path, len(examples)


def evaluate(model, corpus_embeddings, chunks, questions):
    import numpy as np

    queries = model.encode([QUERY_INSTRUCTION + item["question"] for item in questions], batch_size=64,
                           normalize_embeddings=True, convert_to_numpy=True)
    sources = [row["metadata"]["source"] for row in chunks]
    ranks = []
    for query, item in zip(queries, questions, strict=True):
        top = np.argsort(-(corpus_embeddings @ query))[:10]
        relevant = set(item["relevant"])
        ranks.append(next((r for r, idx in enumerate(top, 1) if sources[idx] in relevant), None))
    n = len(ranks)
    return queries, {
        "mrr@10": round(sum(1 / r for r in ranks if r) / n, 4),
        "hit@1": round(sum(1 for r in ranks if r and r <= 1) / n, 4),
        "hit@3": round(sum(1 for r in ranks if r and r <= 3) / n, 4),
        "hit@5": round(sum(1 for r in ranks if r and r <= 5) / n, 4),
        "ranks": ranks,
    }


def main():
    import numpy as np

    log(f"start: LLM {LLM}")
    chunks = load_chunks()
    with open(find_input("questions.json"), encoding="utf-8") as handle:
        questions = json.load(handle)["questions"]
    generations = generate_all()
    parsed = sum(1 for g in generations.values() if g.get("summary"))
    log(f"generations: {len(generations)} rows, {parsed} with a summary")

    ensure_sentence_transformers()
    from sentence_transformers import SentenceTransformer

    ft_path, pairs = fine_tune(chunks, generations)
    texts_a = [row["text"] for row in chunks]
    texts_b = [text_with_summary(row, (generations.get(row["i"]) or {}).get("summary", "")) for row in chunks]
    metrics = {"llm": LLM, "chunks": len(chunks), "summaries": parsed, "training_pairs": pairs, "runs": {}}
    for name, model in (("base", SentenceTransformer(BASE_MODEL, device="cuda")), ("ft", SentenceTransformer(ft_path, device="cuda"))):
        model.max_seq_length = 512
        for variant, texts in (("A", texts_a), ("B", texts_b)):
            embeddings = model.encode(texts, batch_size=64, normalize_embeddings=True, convert_to_numpy=True,
                                      show_progress_bar=False).astype("float32")
            np.save(f"{WORK}/emb_{name}_{variant}.npy", embeddings)
            queries, result = evaluate(model, embeddings, chunks, questions)
            np.save(f"{WORK}/q_{name}.npy", queries.astype("float32"))
            metrics["runs"][f"{name}_{variant}"] = result
            log(f"{name}_{variant}: {json.dumps({k: v for k, v in result.items() if k != 'ranks'})}")
    with open(f"{WORK}/metrics.json", "w", encoding="utf-8") as out:
        json.dump(metrics, out, indent=2)
    log("done")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "worker":
        worker(int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4]), sys.argv[5])
    else:
        main()
