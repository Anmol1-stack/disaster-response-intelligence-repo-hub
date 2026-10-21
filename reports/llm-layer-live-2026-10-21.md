# LLM layer - live validation (2026-10-21)

Three real LLM calls through the new `prompts.py` / `generator.py` code paths, run from the host venv against
the chunk the running app returns for `GET /api/search?q=verifyEntityLoaded&k=1` (`src/Ushahidi/Core/Usecase/Concerns/VerifyEntityLoaded.php` lines 32-53). Default model `qwen/qwen3.8-27b`;
selectable models: qwen/qwen3.8-27b, openai/gpt-oss-20b, openai/gpt-oss-120b, ollama:llama3.2:3b. Raw data: `reports/llm-layer-live-2026-10-21.json`.

| call | prompt | model | provider | latency | result |
|---|---|---|---|---|---|
| explain_chunk | explain@v1 | qwen/qwen3.8-27b | groq#1 | 1794 ms | ok |
| suggest_refactor | refactor@v1 | qwen/qwen3.8-27b | groq#1 | 1033 ms | unified diff accepted |
| generate_answer + history | answer@v2 | qwen/qwen3.8-27b | groq#1 | 1622 ms | json_valid=True, grounded=True |

## 1. explain_chunk

Focus question: _When does this throw and what should a caller do?_

## Purpose
*   Validates that an `Entity` object has been successfully populated with data.
*   Throws a specific exception if the entity is empty, preventing downstream logic from operating on null data.
*   Formats the lookup criteria into a human-readable string for error reporting.

## Inputs and outputs
*   **Input:** `$entity` (an `Entity` object) and `$lookup` (a scalar or array of search criteria).
*   **Output:** Returns the original `$entity` object if valid.
*   **Exception:** Throws `NotFoundException` if the entity has no ID.

## Calls and callers
*   **Calls:** `$entity->getId()`, `$entity->getResource()`, `is_array()`, `sprintf()`, `implode()`.
*   **Uses:** `Entity` class, `NotFoundException` class.
*   **Callers:** Not visible in this chunk; likely called by other usecase methods within the `Ushahidi\Core` namespace that perform entity retrieval.

## Risks
*   **Exception Handling:** The method throws `NotFoundException` (line 46). Callers **must** catch this exception or allow it to bubble up to a global handler; otherwise, the application will crash with an unhandled error.
*   **String Interpolation:** The `$lookup` values are directly interpolated into the exception message (lines 38-41). If `$lookup` contains user-controlled data, this could lead to log injection or information disclosure in error logs, though it does not execute code.
*   **Type Assumption:** The code assumes `$lookup` is either an array or a scalar. If a complex object is passed, `sprintf` may fail or produce unexpected output, though `is_array` guards the array path.
*   **Visibility:** The method is `protected`, so it cannot be called directly from outside the class hierarchy.

## 2. suggest_refactor (goal: default = no behaviour change)

```diff
--- a/src/Ushahidi/Core/Usecase/Concerns/VerifyEntityLoaded.php
+++ b/src/Ushahidi/Core/Usecase/Concerns/VerifyEntityLoaded.php
@@ -32,22 +32,22 @@
 protected function verifyEntityLoaded(Entity $entity, $lookup)
     {
         if (!$entity->getId()) {
             if (is_array($lookup)) {
-                $arr = [];
-                foreach ($lookup as $key => $val) {
-                    $arr[] = "$key: $val";
-                }
-                $lookup_string = implode(', ', $arr);
+                $lookup_string = implode(', ', array_map(
+                    fn($key, $val) => "$key: $val",
+                    array_keys($lookup),
+                    array_values($lookup)
+                ));
             } else {
                 $lookup_string = $lookup;
             }
 
             throw new NotFoundException(sprintf(
                 'Could not locate any %s matching [%s]',
                 $entity->getResource(),
                 $lookup_string
             ));
         }
 
         return $entity;
     }

```

Rationale: Replaces the manual array construction and loop with a more concise `array_map` and `implode` combination. This improves readability by reducing boilerplate while maintaining identical behavior. The change is safe as it only refactors the string formatting logic without altering the control flow or exception handling.

## 3. generate_answer with conversation history (answer@v2)

History: [{"role": "user", "content": "Where is verifyEntityLoaded defined?"}, {"role": "assistant", "content": "It is a method of the VerifyEntityLoaded trait in src/Ushahidi/Core/Usecase/Concerns/VerifyEntityLoaded.php (lines 32-53)."}]

Question: `what exception does it throw and which use cases call it?`

Retrieval query (rule-based rewrite, no LLM): `what exception does it throw and which use cases call it? Where is verifyEntityLoaded defined?`

Context given to the model: [{'file': 'src/Ushahidi/Core/Usecase/Concerns/VerifyEntityLoaded.php', 'start_line': 32}, {'file': 'src/Ushahidi/Core/Usecase/Concerns/VerifyFormLoaded.php', 'start_line': 108}, {'file': 'src/Ushahidi/Core/Usecase/Set/GetSetEntityTrait.php', 'start_line': 39}]

Prompt: answer@v2, 3132 chars. JSON valid on the raw reply: True.
Citations: {"cited": [1, 2, 3], "invalid": [], "cited_files": ["src/Ushahidi/Core/Usecase/Concerns/VerifyEntityLoaded.php", "src/Ushahidi/Core/Usecase/Concerns/VerifyFormLoaded.php", "src/Ushahidi/Core/Usecase/Set/GetSetEntityTrait.php"], "uncited_sources": [], "grounded": true}

**simple**

The `verifyEntityLoaded` method throws a `NotFoundException` if it cannot find the requested data. This happens when the entity's ID is empty. The error message tells you what was missing, for example: 'Could not locate any [resource] matching [lookup details]'. Based on the provided code, I could not determine which specific use cases call this method, as the context only shows the method definition and abstract declarations.

**technical**

The `verifyEntityLoaded` method in the `VerifyEntityLoaded` trait (SOURCE 1) throws a `NotFoundException` when the provided `Entity` object does not have an ID (`!$entity->getId()`). The exception message is constructed using `sprintf` with the format `'Could not locate any %s matching [%s]'`, where the first placeholder is the entity's resource name and the second is a string representation of the lookup parameters (formatted as `key: value` pairs if the lookup is an array). The method is declared as abstract in `VerifyFormLoaded` (SOURCE 2) and `GetSetEntityTrait` (SOURCE 3), indicating it is intended to be implemented by concrete classes using the `VerifyEntityLoaded` trait. The provided context does not list specific use case classes that invoke this method.

## Reading

- Latency and provider come from `llm.last_provider()` / `llm.last_model()` (thread-local, set on every completion).
- The refactor diff passed `generator.parse_refactor_reply` (header check + file-name check); it is a proposal, not applied.
- `json_valid` is measured on the raw reply (parse_answer never fails), `grounded` by `generator.check_citations` against the 3 shown sources.
