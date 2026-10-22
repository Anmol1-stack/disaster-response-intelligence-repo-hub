# Code model comparison — 2026-10-22 01:03

6 benchmark questions (3, 8, 13, 21, 27, 31) from `rag/eval/questions.json`, retrieval via GET http://localhost:8080/api/search (repo `ushahidi`), 25 rerank candidates, 3 answer chunks, 8 s between LLM calls. Steps: answer. Raw data: `reports/model-comparison-2026-10-22.json`.

## Comparison

| model | served by | rerank MRR@10 (hybrid) | rerank Hit@1 | rerank latency mean / p95 | answer latency mean / p95 | JSON valid | grounded | cites correct file | mean answer chars | failures / rate limits | est. tokens |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `qwen/qwen3.8-27b` | qwen/qwen3.8-27b | - | - | n/a / n/a | 26.7 s / 42.0 s | 100% | 100% | 67% | 1779 | 0 / 0 | ~9,270 |
| `openai/gpt-oss-20b` | openai/gpt-oss-20b | - | - | n/a / n/a | 1.6 s / 1.9 s | 100% | 67% | 67% | 1215 | 0 / 0 | ~8,035 |
| `openai/gpt-oss-120b` | openai/gpt-oss-120b | - | - | n/a / n/a | 2.4 s / 3.1 s | 100% | 83% | 67% | 1576 | 0 / 0 | ~8,977 |

## Findings

1. JSON contract: `qwen/qwen3.8-27b` 100%; `openai/gpt-oss-20b` 100%; `openai/gpt-oss-120b` 100%. An invalid reply is still shown (parse_answer falls back to raw text) but loses the technical section and the diagram.
2. Grounding: `qwen/qwen3.8-27b` cites only shown sources in 100% of answers and a correct file in 67%; `openai/gpt-oss-120b` cites only shown sources in 83% of answers and a correct file in 67%; `openai/gpt-oss-20b` cites only shown sources in 67% of answers and a correct file in 67%.
3. Speed: `openai/gpt-oss-20b` answers in 1.6 s on average (p95 1.9 s); `qwen/qwen3.8-27b` needs 26.7 s (p95 42.0 s), 16.7x slower.
4. Answer length: `qwen/qwen3.8-27b` writes the longest answers (1779 chars on average), `openai/gpt-oss-20b` the shortest (1215).
5. No call failed and no rate limit was hit with the 8-second pause between calls.
6. Cost (estimated tokens, chars / 4, prompt + reply): `openai/gpt-oss-20b` ~8,035 (~1,339 per question), `openai/gpt-oss-120b` ~8,977 (~1,496 per question), `qwen/qwen3.8-27b` ~9,270 (~1,545 per question). At that rate a full 33-question run needs up to ~50,985 tokens per model (the phase-6 plan budgets ~200K tokens per Groq key per day).
7. Default recommendation: `qwen/qwen3.8-27b` (JSON validity 100%, grounded 100%, mean answer latency 26.7 s, 0 failure(s)).

## Per question

### Q3 (Architecture & Contracts): Where is verifyEntityLoaded declared abstract and where is it implemented?

Relevant files: `src/Ushahidi/Core/Usecase/Concerns/VerifyEntityLoaded.php`, `src/Ushahidi/Core/Usecase/Concerns/VerifyFormLoaded.php`, `src/Ushahidi/Core/Usecase/Concerns/VerifyStageLoaded.php`, `src/Ushahidi/Core/Usecase/Set/VerifySetExistsTrait.php`, `src/Ushahidi/Core/Usecase/Set/GetSetEntityTrait.php`, `src/Ushahidi/Core/Usecase/Post/Concerns/FindPost.php`. Hybrid rank of the first relevant file: 1; 25 candidates retrieved in 90 ms; answer chunks: `src/Ushahidi/Core/Usecase/Concerns/VerifyEntityLoaded.php:32`, `src/Ushahidi/Core/Usecase/Concerns/VerifyFormLoaded.php:108`, `src/Ushahidi/Core/Usecase/Concerns/VerifyStageLoaded.php:60`.

| model | rerank rank (hybrid) | rerank ms | answer ms | JSON | grounded | cited files | correct file | chars | note |
|---|---|---|---|---|---|---|---|---|---|
| `qwen/qwen3.8-27b` | - (-) | - | 2139 | yes | yes | VerifyEntityLoaded.php, VerifyFormLoaded.php, VerifyStageLoaded.php | yes | 1547 |  |
| `openai/gpt-oss-20b` | - (-) | - | 1876 | yes | yes | VerifyEntityLoaded.php, VerifyFormLoaded.php, VerifyStageLoaded.php | yes | 1476 |  |
| `openai/gpt-oss-120b` | - (-) | - | 2113 | yes | yes | VerifyEntityLoaded.php, VerifyFormLoaded.php, VerifyStageLoaded.php | yes | 1424 |  |

- `qwen/qwen3.8-27b`: The method `verifyEntityLoaded` is declared as an abstract method in two places and implemented in one place:  *   **Declared Abstract:**     *   In the `VerifyFormLoaded` class (SOURCE 2).     *   In the `VerifyStageLoa...
- `openai/gpt-oss-20b`: - **Abstract declaration**: The method `verifyEntityLoaded` is declared as abstract in two concern classes:   - `Ushahidi\Core\Usecase\Concerns\VerifyFormLoaded` (SOURCE 2)   - `Ushahidi\Core\Usecase\Concerns\VerifyStage...
- `openai/gpt-oss-120b`: - The abstract `verifyEntityLoaded` method is declared in two concern classes:   - `VerifyFormLoaded` (src/Ushahidi/Core/Usecase/Concerns/VerifyFormLoaded.php)   - `VerifyStageLoaded` (src/Ushahidi/Core/Usecase/Concerns/...

### Q8 (Architecture & Contracts): Which use cases call verifyEntityLoaded?

Relevant files: `src/Ushahidi/Core/Usecase/ReadUsecase.php`, `src/Ushahidi/Core/Usecase/UpdateUsecase.php`, `src/Ushahidi/Core/Usecase/DeleteUsecase.php`, `src/Ushahidi/Core/Usecase/Set/CreateSetPost.php`, `src/Ushahidi/Core/Usecase/Set/ReadSetPost.php`, `src/Ushahidi/Core/Usecase/User/LoginUser.php`, `src/Ushahidi/Core/Usecase/Form/SearchFormAttribute.php`, `src/Ushahidi/Core/Usecase/Post/Concerns/PostLock.php`. Hybrid rank of the first relevant file: 8; 25 candidates retrieved in 89 ms; answer chunks: `src/Ushahidi/Core/Usecase/Concerns/VerifyEntityLoaded.php:32`, `src/Ushahidi/Core/Usecase/Concerns/VerifyFormLoaded.php:108`, `src/Ushahidi/Core/Usecase/Concerns/VerifyStageLoaded.php:60`.

| model | rerank rank (hybrid) | rerank ms | answer ms | JSON | grounded | cited files | correct file | chars | note |
|---|---|---|---|---|---|---|---|---|---|
| `qwen/qwen3.8-27b` | - (-) | - | 848 | yes | yes | VerifyEntityLoaded.php, VerifyFormLoaded.php, VerifyStageLoaded.php | no | 786 |  |
| `openai/gpt-oss-20b` | - (-) | - | 1024 | yes | no | - | no | 130 |  |
| `openai/gpt-oss-120b` | - (-) | - | 1652 | yes | yes | VerifyEntityLoaded.php, VerifyFormLoaded.php, VerifyStageLoaded.php | no | 613 |  |

- `qwen/qwen3.8-27b`: Based on the provided code, I could not determine which specific use cases call the `verifyEntityLoaded` method. The context only shows the definition of the method itself and abstract declarations in two traits, but doe...
- `openai/gpt-oss-20b`: I could not determine this from the retrieved repository context.
- `openai/gpt-oss-120b`: - I could not determine which use cases call `verifyEntityLoaded` from the provided repository context.

### Q13 (Posts & Usecases): Show me the code for the UpdateUsecase class.

Relevant files: `src/Ushahidi/Core/Usecase/UpdateUsecase.php`. Hybrid rank of the first relevant file: 1; 25 candidates retrieved in 100 ms; answer chunks: `src/Ushahidi/Core/Usecase/UpdateUsecase.php:72`, `src/Ushahidi/Core/Usecase/UpdateUsecase.php:53`, `src/Ushahidi/Core/Usecase/UpdateUsecase.php:66`.

| model | rerank rank (hybrid) | rerank ms | answer ms | JSON | grounded | cited files | correct file | chars | note |
|---|---|---|---|---|---|---|---|---|---|
| `qwen/qwen3.8-27b` | - (-) | - | 37054 | yes | yes | UpdateUsecase.php | yes | 2079 |  |
| `openai/gpt-oss-20b` | - (-) | - | 1670 | yes | yes | UpdateUsecase.php | yes | 1853 |  |
| `openai/gpt-oss-120b` | - (-) | - | 2958 | yes | yes | UpdateUsecase.php | yes | 2169 |  |

- `qwen/qwen3.8-27b`: The `UpdateUsecase` class is responsible for handling the process of updating data in the system. Based on the provided code, here is what we can see:  *   **Main Action (`interact`)**: This is the main method that perfo...
- `openai/gpt-oss-20b`: - The **UpdateUsecase** class handles updating an entity. - It fetches the entity, applies changes, checks permissions, validates, updates the repository, sends notifications, and returns the updated entity if readable. ...
- `openai/gpt-oss-120b`: - The **UpdateUsecase** class is part of the `Ushahidi\Core\Usecase` namespace. - It contains three main methods that we can see:   1. **interact()** – runs the whole update process: loads the entity, applies the payload...

### Q21 (Security & Permissions): How does the system prevent an unauthorized user from creating a post?

Relevant files: `src/Ushahidi/Modules/V5/Policies/PostPolicy.php`, `src/Ushahidi/Core/Tool/Authorizer/PostAuthorizer.php`, `src/Ushahidi/Core/Usecase/Concerns/Authorizer.php`, `src/Ushahidi/Core/Usecase/CreateUsecase.php`. Hybrid rank of the first relevant file: 5; 25 candidates retrieved in 142 ms; answer chunks: `src/Ushahidi/Core/Tool/Permissions/PostPermissions.php:32`, `src/Ushahidi/Modules/V5/Actions/Post/Handlers/UpdatePostLockCommandHandler.php:74`, `src/Ushahidi/Core/Tool/Permissions/PostPermissions.php:48`.

| model | rerank rank (hybrid) | rerank ms | answer ms | JSON | grounded | cited files | correct file | chars | note |
|---|---|---|---|---|---|---|---|---|---|
| `qwen/qwen3.8-27b` | - (-) | - | 40246 | yes | yes | PostPermissions.php, UpdatePostLockCommandHandler.php | no | 2399 |  |
| `openai/gpt-oss-20b` | - (-) | - | 1459 | yes | no | - | no | 130 |  |
| `openai/gpt-oss-120b` | - (-) | - | 2213 | yes | no | - | no | 1580 |  |

- `qwen/qwen3.8-27b`: Based on the provided code snippets, the system prevents unauthorized users from creating posts by checking specific permissions and ownership:  *   **Permission Checks:** The system uses a permission tool to verify if a...
- `openai/gpt-oss-20b`: I could not determine this from the retrieved repository context.
- `openai/gpt-oss-120b`: - The provided code snippets do not show any logic that checks whether a user is allowed to create a post. - Permissions shown are only for viewing post locks and authors, and for verifying lock ownership. - Therefore, f...

### Q27 (Security & Permissions): How does the API prevent unauthorized access to usecases?

Relevant files: `src/Ushahidi/Core/Usecase/Concerns/Authorizer.php`, `src/Ushahidi/Core/Usecase/CreateUsecase.php`, `src/Ushahidi/Core/Usecase/UpdateUsecase.php`, `src/Ushahidi/Core/Usecase/ReadUsecase.php`, `src/Ushahidi/Core/Usecase/DeleteUsecase.php`. Hybrid rank of the first relevant file: 3; 25 candidates retrieved in 108 ms; answer chunks: `src/Ushahidi/Modules/V5/Policies/APIKeyPolicy.php:103`, `src/Ushahidi/Core/Tool/Authorizer/ApiKeyAuthorizer.php:41`, `src/Ushahidi/Core/Usecase/CreateUsecase.php:70`.

| model | rerank rank (hybrid) | rerank ms | answer ms | JSON | grounded | cited files | correct file | chars | note |
|---|---|---|---|---|---|---|---|---|---|
| `qwen/qwen3.8-27b` | - (-) | - | 41998 | yes | yes | APIKeyPolicy.php, ApiKeyAuthorizer.php, CreateUsecase.php | yes | 1979 |  |
| `openai/gpt-oss-20b` | - (-) | - | 1910 | yes | yes | APIKeyPolicy.php, ApiKeyAuthorizer.php, CreateUsecase.php | yes | 1892 |  |
| `openai/gpt-oss-120b` | - (-) | - | 3103 | yes | yes | APIKeyPolicy.php, ApiKeyAuthorizer.php, CreateUsecase.php | yes | 2266 |  |

- `qwen/qwen3.8-27b`: The API prevents unauthorized access to usecases through a multi-step security check. Here is how it works:  *   **Check Login Status:** First, it checks if the user is logged in. If the system is set to 'private', only ...
- `openai/gpt-oss-20b`: - The API uses a policy and authorizer to check if a user is allowed to perform actions. - In `APIKeyPolicy::isAllowed` (SOURCE 1) it checks:   * The user must be logged in and able to access the deployment.   * The user...
- `openai/gpt-oss-120b`: ### How the API blocks unauthorized usecase actions - Every request runs inside a **user context** (the logged‑in user). - The authorizer first checks if the user can even reach the deployment; if the deployment is priva...

### Q31 (Crisis onboarding (from the project brief)): Where is an incoming SMS report parsed?

Relevant files: `src/Ushahidi/DataSource/Twilio/TwilioController.php`, `src/Ushahidi/DataSource/SMSSync/SMSSyncController.php`, `src/Ushahidi/DataSource/Nexmo/NexmoController.php`, `src/Ushahidi/DataSource/FrontlineSMS/FrontlineSMSController.php`, `src/Ushahidi/DataSource/Twilio/Twilio.php`, `src/Ushahidi/DataSource/SMSSync/SMSSync.php`, `src/Ushahidi/DataSource/DataSourceStorage.php`, `src/Ushahidi/DataSource/data-flows.md`. Hybrid rank of the first relevant file: 1; 25 candidates retrieved in 109 ms; answer chunks: `src/Ushahidi/DataSource/SMSSync/SMSSyncController.php:53`, `src/Ushahidi/DataSource/Sislog/SislogController.php:49`, `src/Ushahidi/DataSource/SMSSync/SMSSyncController.php:23`.

| model | rerank rank (hybrid) | rerank ms | answer ms | JSON | grounded | cited files | correct file | chars | note |
|---|---|---|---|---|---|---|---|---|---|
| `qwen/qwen3.8-27b` | - (-) | - | 37924 | yes | yes | SMSSyncController.php, SislogController.php | yes | 1883 |  |
| `openai/gpt-oss-20b` | - (-) | - | 1658 | yes | yes | SMSSyncController.php, SislogController.php | yes | 1807 |  |
| `openai/gpt-oss-120b` | - (-) | - | 2571 | yes | yes | SMSSyncController.php, SislogController.php | yes | 1401 |  |

- `qwen/qwen3.8-27b`: Incoming SMS reports are parsed in two main places depending on the service provider:  *   **SMSSync**: The `SMSSyncController` class handles these. It first checks the request in `handleRequest` (SOURCE 3). If it's a ne...
- `openai/gpt-oss-20b`: - Incoming SMS reports are parsed in the **SMSSyncController**'s `incoming` method (see SOURCE 1).   - They are also parsed in the **SislogController**'s `incoming` method (see SOURCE 2).
- `openai/gpt-oss-120b`: - Incoming SMS reports are parsed in the **SMSSync** data source.   - The `SMSSyncController::incoming` method extracts the sender (`from`), message text, destination number, and timestamp from the HTTP request.   - It a...

## How to add Code Llama / StarCoder2 / DeepSeek Coder

The pipeline selects the model per call (`llm.get_llm(model=...)`), so a code model only has to be reachable from one of three providers:

1. **Local Ollama** (CPU on this VM, slow but free). Pull once, then add `ollama:<name>` to `LLM_MODELS`:

       ollama pull codellama:7b-instruct            # 3.8 GB, Code Llama 7B Instruct (Meta)
       ollama pull starcoder2:3b                    # 1.7 GB, StarCoder2 3B (BigCode; completion model, weak at JSON instructions)
       ollama pull deepseek-coder:6.7b-instruct     # 3.8 GB, DeepSeek Coder 6.7B Instruct

       LLM_MODELS=qwen/qwen3.8-27b,ollama:codellama:7b-instruct python tools/compare_models.py --models ollama:codellama:7b-instruct

   Not done here: the VM has 5.4 GB RAM and a no-downloads rule; a 7B model needs ~5 GB and would write ~1 token/s on this CPU (llama3.2:3b measured ~85 s per answer), so a 6-question run would take over an hour.

2. **Hugging Face inference providers** (hosted, pay-as-you-go or free credits). Set `HF_TOKEN` and pass `hf:<repo>:<provider>` ids; the tool talks to the OpenAI-compatible router with urllib only:

       hf:codellama/CodeLlama-7b-Instruct-hf:featherless-ai
       hf:Qwen/Qwen2.5-Coder-7B-Instruct:nscale
       hf:deepseek-ai/deepseek-coder-6.7b-instruct:featherless-ai
       hf:bigcode/starcoder2-15b:featherless-ai

       HF_TOKEN=hf_... python tools/compare_models.py --models qwen/qwen3.8-27b,hf:Qwen/Qwen2.5-Coder-7B-Instruct:nscale

   Provider names and availability change; check https://huggingface.co/<repo>?inference_api=true for the current list. Without `HF_TOKEN` these ids are listed as skipped, never silently dropped.

3. **Groq** adds a model by id alone (`LLM_MODELS=...`); on 2026-10-21 Groq's free tier offered no Code Llama / StarCoder2 / DeepSeek Coder, which is why the defaults are the general models that answered with the project's keys.

Base (completion-only) models such as `starcoder2:3b` are not instruction-tuned: expect the JSON contract to fail and the rerank line to be missing; the tool records that as a low validity rate rather than crashing.

## What was and was not run

- Ran: `qwen/qwen3.8-27b`, `openai/gpt-oss-20b`, `openai/gpt-oss-120b` on questions 3, 8, 13, 21, 27, 31; one retrieval per question, no rerank, answer; 18 LLM calls in 321 s.
- Not run: the other 27 of the 33 benchmark questions (`--questions 1,2,...` selects any subset; each question costs 1 LLM call(s) per model), Code Llama / StarCoder2 / DeepSeek Coder (see the section above), repeated runs for variance (temperature is 0, but Groq's latency varies with load, so a p95 over 6 call(s) per model and step is indicative only).
- Local models get the same JSON answer prompt as the Groq models here so the contract is comparable; in the app a local fallback gets the plain-text `local_answer` prompt instead (generator.generate_answer).
- Retrieval came from GET /api/search, which does not return the PHP namespace, so the rerank prompt's `Namespace:` lines are empty (identical for every model; the app's own rerank sees them filled).

