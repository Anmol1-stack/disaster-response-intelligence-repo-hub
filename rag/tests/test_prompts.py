import pytest

import generator
import llm
import prompts
import sourcegraph


RESULT = {
    "source": "src/A.php", "namespace": "N", "class": "A", "method": "run", "type": "method",
    "start_line": 3, "end_line": 9, "content": "x" * 5000,
}


# ---- registry shape -------------------------------------------------------

def test_registry_lists_every_required_prompt_with_documented_technique():
    for name in ("answer", "rerank", "local_answer", "explain", "refactor", "query_formulation"):
        assert name in prompts.PROMPTS and name in prompts.DEFAULTS
        assert prompts.DEFAULTS[name] in prompts.PROMPTS[name]
        for version, entry in prompts.PROMPTS[name].items():
            assert version.startswith("v") and version[1:].isdigit()
            assert set(entry) == {"template", "purpose", "technique", "since"}
            assert entry["template"].strip() and entry["purpose"] and entry["technique"]
            assert len(entry["since"]) == 10 and entry["since"][4] == "-"


def test_list_prompts_reports_default_and_versions():
    listing = prompts.list_prompts()

    assert listing["answer"] == {
        "default": "v5", "versions": ["v1", "v2", "v3", "v4", "v5"], "purpose": prompts.PROMPTS["answer"]["v5"]["purpose"],
    }
    assert listing["local_answer"]["default"] == "v2" and listing["local_answer"]["versions"] == ["v1", "v2"]
    # rerank v1 stays the default: MRR@10 0.853 was measured with its exact text
    assert listing["rerank"]["default"] == "v1" and listing["rerank"]["versions"] == ["v1", "v2"]
    assert "PHP" in listing["rerank"]["purpose"] and "0.853" in listing["rerank"]["purpose"]
    assert set(listing) == set(prompts.PROMPTS)


# ---- render ---------------------------------------------------------------

def test_render_returns_text_and_version_tag():
    text, tag = prompts.render("rerank", question="Where?", results="\nRESULT 1\nCode:\nx\n")

    assert tag == "rerank@v1"
    assert "USER QUESTION:\nWhere?" in text and "RESULT 1" in text and "Example: 4, 1, 7" in text


def test_render_explicit_version_and_unknown_names():
    assert prompts.render("answer", "v2", question="q", context="", history="")[1] == "answer@v2"

    with pytest.raises(KeyError, match="Unknown prompt"):
        prompts.render("nope", question="q")

    with pytest.raises(KeyError, match="Unknown version"):
        prompts.render("answer", "v9", question="q", context="")

    with pytest.raises(KeyError):          # a missing field fails loudly instead of sending a half prompt
        prompts.render("answer", question="q")


def test_literal_braces_are_escaped_in_json_schema_templates():
    text, _ = prompts.render(
        "refactor", language="PHP", file="src/A.php", start_line=3, end_line=9, unit="A::run", code="c", goal="g",
    )

    assert '{"diff": "<unified diff' in text and '"rationale": "<2-3 sentences' in text
    assert "{{" not in text and "}}" not in text
    assert "--- a/src/A.php" in text and "@@ -3,N +3,M @@" in text


def test_field_values_with_braces_are_inserted_verbatim():
    text, _ = prompts.render("rerank", question="what does {$x} do?", results="{not a field}")

    assert "what does {$x} do?" in text and "{not a field}" in text


# ---- version content -------------------------------------------------------

def test_answer_v1_keeps_citation_rule_and_json_contract():
    v1 = prompts.PROMPTS["answer"]["v1"]["template"]

    assert 'cite it as SOURCE numbers, e.g. "(SOURCE 2)"' in v1
    assert '"simple"' in v1 and '"technical"' in v1 and '"diagram_type"' in v1 and '"diagram_code"' in v1
    assert "PREVIOUS CONVERSATION" not in v1 and "{history}" not in v1


def test_answer_v2_adds_history_block_and_keeps_v1_rules():
    v1 = prompts.PROMPTS["answer"]["v1"]["template"]
    v2 = prompts.PROMPTS["answer"]["v2"]["template"]

    assert "{history}" in v2 and "PREVIOUS CONVERSATION" in v2
    # every v1 instruction line is still present in v2
    for line in v1.splitlines():
        if line.strip() and "{" not in line:
            assert line in v2, line


def test_answer_v2_grounding_rule_for_the_conversation():
    v2 = prompts.PROMPTS["answer"]["v2"]["template"]

    assert (
        '6. The PREVIOUS CONVERSATION only tells you what words like "it" or "that method" refer to. '
        "Evidence must still come from the REPOSITORY CONTEXT above; never cite the conversation as a SOURCE.\n"
        "\nCRITICAL: Output ONLY valid JSON."
    ) in v2


def test_answer_v1_and_v2_are_kept_unchanged_for_comparability():
    # the 2026-10-07 role line; a changed v1/v2 would make old measurements incomparable
    for version in ("v1", "v2"):
        template = prompts.PROMPTS["answer"][version]["template"]
        assert template.startswith("\nYou are a codebase assistant for the Ushahidi PHP repository.\n")
        assert "{repository}" not in template and "{language}" not in template
    assert prompts.PROMPTS["local_answer"]["v1"]["template"].startswith(
        "You are a codebase assistant for the Ushahidi PHP repository.\n")
    assert prompts.PROMPTS["rerank"]["v1"]["template"].startswith(
        "\nYou are a code-retrieval reranker for a PHP repository.\n")


def test_answer_v3_names_the_repository_and_keeps_every_v2_rule():
    v2 = prompts.PROMPTS["answer"]["v2"]["template"]
    v3 = prompts.PROMPTS["answer"]["v3"]["template"]

    assert v3.startswith("\nYou are a codebase assistant for {repository} ({language}).\n")
    assert "Ushahidi PHP" not in v3 and "{history}" in v3
    # apart from the role line and rule 6 (worded for questions with and without history) v3 is v2
    differing = [line for line in v2.splitlines() if line not in v3.splitlines()]
    assert differing == ["You are a codebase assistant for the Ushahidi PHP repository.",
                         [line for line in v2.splitlines() if line.startswith("6. ")][0]]
    assert "6. If a PREVIOUS CONVERSATION is shown, it only tells you what words like \"it\"" in v3
    assert "never cite the conversation as a SOURCE." in v3


def test_new_role_lines_are_the_only_change_in_rerank_v2_and_local_answer_v2():
    for name in ("rerank", "local_answer"):
        old = prompts.PROMPTS[name]["v1"]["template"].splitlines()
        new = prompts.PROMPTS[name]["v2"]["template"].splitlines()
        changed = [(a, b) for a, b in zip(old, new, strict=True) if a != b]
        assert len(changed) == 1 and "{repository} ({language})" in changed[0][1], name


def test_query_formulation_registers_the_sourcegraph_cookbook_verbatim():
    text, tag = prompts.render("query_formulation", base="repo:^github.com/ushahidi/platform$", question="q")

    assert tag == "query_formulation@v1"
    assert sourcegraph.QUERY_COOKBOOK.strip() in text
    assert text.endswith("QUESTION: q\nQUERY:")


def test_registered_query_formulation_is_exactly_what_sourcegraph_sends():
    sent = []

    def complete(prompt):
        sent.append(prompt)
        return "QUERY: repo:x sms"

    question = "Where is an incoming SMS {report} parsed?"
    sourcegraph.formulate_query_llm(question, complete)

    registered, _ = prompts.render("query_formulation", base=sourcegraph.repo_filter(), question=question)

    assert sent == [registered]


# ---- repository fields (answer v3, local_answer v2, rerank v2) ----------------

@pytest.fixture(autouse=True)
def two_repositories(monkeypatch):
    """The two repositories of config.REPOS, pinned so these tests do not follow config edits."""
    monkeypatch.setattr(prompts.config, "REPOS", {
        "ushahidi": {"languages": ["php", "markdown"]},
        "self": {"languages": ["python", "markdown"]},
    })
    monkeypatch.setattr(prompts.config, "DEFAULT_REPO", "ushahidi")


def test_repository_fields_follow_the_chunks():
    ushahidi = {"repo": "ushahidi", "source": "src/A.php"}
    own = {"repo": "self", "source": "rag/llm.py"}

    assert prompts.repository_fields([ushahidi]) == {"repository": "the Ushahidi crisis-mapping platform", "language": "PHP"}
    assert prompts.repository_fields([own, own]) == {"repository": "this project's own code", "language": "Python"}
    assert prompts.repository_fields([own, ushahidi]) == {
        "repository": "this project's own code and the Ushahidi crisis-mapping platform", "language": "Python and PHP",
    }


def test_repository_fields_defaults():
    expected = {"repository": "the Ushahidi crisis-mapping platform", "language": "PHP"}

    assert prompts.repository_fields([]) == expected
    assert prompts.repository_fields([{"source": "src/A.php"}]) == expected            # legacy row without "repo"
    # a repository config.REPOS does not describe: named generically, language from the file names
    assert prompts.repository_fields([{"repo": "docs-site", "source": "x/app.js"}]) == {
        "repository": "the docs-site repository", "language": "JavaScript",
    }
    assert prompts.repository_fields([{"repo": "notes", "source": "README.md"}])["language"] == "Markdown"


def test_explain_and_refactor_templates_carry_the_chunk_location():
    text, tag = prompts.render(
        "explain", language="PHP", file="src/A.php", start_line=3, end_line=9, unit="A::run (method)", code="c",
        question_block="",
    )

    assert tag == "explain@v1"
    assert "FILE: src/A.php (lines 3-9)" in text and "## Risks" in text and "`src/A.php:LINE`" in text


# ---- wrappers keep their text --------------------------------------------

def test_wrappers_render_from_the_registry_with_unchanged_markers():
    answer = generator.build_answer_prompt("q", [RESULT])
    rerank = llm.build_rerank_prompt("q", [RESULT])
    local = generator.build_local_prompt("q", [RESULT])

    assert answer.startswith("\nYou are the assistant of a developer hub") and "SOURCE 1" in answer
    assert "src/A.php (lines 3-9)" in answer and "[CONTENT TRUNCATED FOR SIZE]" in answer
    assert answer.rstrip().endswith("No conversational text before or after.")
    assert "RESULT 1" in rerank and "x" * (llm.RERANK_PREVIEW_CHARS + 1) not in rerank
    assert local.startswith("You are a codebase assistant") and "QUESTION: q" in local
    assert "CODE 1: src/A.php A::run" in local and local.endswith("ANSWER:")


HISTORY_BLOCK = "PREVIOUS CONVERSATION (oldest first; for reference resolution only):"


def test_answer_prompt_is_v3_and_shows_the_history_block_only_with_usable_history():
    for history in (None, [], [{"role": "user", "content": "   "}]):
        text, tag = generator.answer_prompt("q", [RESULT], history=history)
        assert tag == "answer@v5" and HISTORY_BLOCK not in text

    text, tag = generator.answer_prompt("q", [RESULT], history=[{"role": "user", "content": "Where is X?"}])
    assert tag == "answer@v5"
    assert HISTORY_BLOCK in text and "User: Where is X?" in text
    assert text.index("USER QUESTION:") < text.index(HISTORY_BLOCK) < text.index("REPOSITORY CONTEXT:")
    assert text.startswith("\nYou are the assistant of a developer hub for the Ushahidi crisis-mapping platform (PHP).")


def test_answer_prompt_can_still_render_v1_and_v2_for_comparisons():
    history = [{"role": "user", "content": "Where is X?"}]

    v1, tag1 = generator.answer_prompt("q", [RESULT], version="v1")
    v2, tag2 = generator.answer_prompt("q", [RESULT], history=history, version="v2")

    assert (tag1, tag2) == ("answer@v1", "answer@v2")
    assert v1 == prompts.ANSWER_V1.format(question="q", context=generator.format_sources([RESULT]))
    assert "the Ushahidi PHP repository" in v2 and "User: Where is X?" in v2
    assert generator.build_answer_prompt("q", [RESULT], version="v1") == v1


def test_local_and_rerank_prompts_name_the_repository_of_their_chunks():
    own = dict(RESULT, repo="self", source="rag/llm.py")

    assert generator.build_local_prompt("q", [own]).startswith(
        "You are a codebase assistant for this project's own code (Python).\n")
    # rerank keeps v1 by default; v2 is available for a measured switch
    assert llm.build_rerank_prompt("q", [own]).startswith("\nYou are a code-retrieval reranker for a PHP repository.\n")
    assert llm.build_rerank_prompt("q", [own], version="v2").startswith(
        "\nYou are a code-retrieval reranker for this project's own code (Python).\n")



# ---- answer@v5: flexible answering (2026-10-28) ------------------------------------

def test_answer_v5_allows_labelled_general_knowledge_and_keeps_code_grounded():
    text, tag = generator.answer_prompt("What is OAuth?", [RESULT], project_facts="- Indexed repository: ushahidi")
    assert tag == "answer@v5"
    assert "PROJECT FACTS (true, from the hub's configuration):\n- Indexed repository: ushahidi" in text
    assert "ONLY the provided repository context" not in text                          # the v1-v4 blanket rule is gone
    assert "use ONLY evidence from the REPOSITORY CONTEXT and cite it" in text          # ... but code claims stay grounded
    assert "The question does not have to name any code" in text
    assert '"**General background (not from the code):**"' in text and "Never invent file, class or method names" in text
    assert text.index("PROJECT FACTS") < text.index("USER QUESTION:") < text.index("REPOSITORY CONTEXT:")
    # without facts the slot says so instead of leaving a dangling heading
    text, _ = generator.answer_prompt("q", [RESULT])
    assert "PROJECT FACTS (true, from the hub's configuration):\n- (not available)" in text


def test_answer_v4_is_unchanged_and_still_renders():
    text, tag = generator.answer_prompt("q", [RESULT], version="v4", project_facts="- ignored")
    assert tag == "answer@v4" and "Answer the user's question using ONLY the provided repository context." in text
    assert "PROJECT FACTS" not in text and "- ignored" not in text
