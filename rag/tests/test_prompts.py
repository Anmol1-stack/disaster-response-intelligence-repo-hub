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
        "default": "v1", "versions": ["v1", "v2"], "purpose": prompts.PROMPTS["answer"]["v1"]["purpose"],
    }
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


def test_query_formulation_registers_the_sourcegraph_cookbook_verbatim():
    text, tag = prompts.render("query_formulation", base="repo:^github.com/ushahidi/platform$", question="q")

    assert tag == "query_formulation@v1"
    assert sourcegraph.QUERY_COOKBOOK.strip() in text
    assert text.endswith("QUESTION: q\nQUERY:")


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

    assert answer.startswith("\nYou are a codebase assistant") and "SOURCE 1" in answer
    assert "src/A.php (lines 3-9)" in answer and "[CONTENT TRUNCATED FOR SIZE]" in answer
    assert answer.rstrip().endswith("No conversational text before or after.")
    assert "RESULT 1" in rerank and "x" * (llm.RERANK_PREVIEW_CHARS + 1) not in rerank
    assert local.startswith("You are a codebase assistant") and "QUESTION: q" in local
    assert "CODE 1: src/A.php A::run" in local and local.endswith("ANSWER:")


def test_answer_prompt_uses_v2_only_with_history():
    assert generator.answer_prompt("q", [RESULT])[1] == "answer@v1"
    assert generator.answer_prompt("q", [RESULT], history=[])[1] == "answer@v1"
    assert generator.answer_prompt("q", [RESULT], history=[{"role": "user", "content": "   "}])[1] == "answer@v1"

    text, tag = generator.answer_prompt("q", [RESULT], history=[{"role": "user", "content": "Where is X?"}])
    assert tag == "answer@v2"
    assert "PREVIOUS CONVERSATION" in text and "User: Where is X?" in text
    assert text.index("USER QUESTION:") < text.index("PREVIOUS CONVERSATION") < text.index("REPOSITORY CONTEXT:")
