"""Concept map (concepts.py): tree building, candidates, briefing validation, outline."""

import json

import concepts


def chunk(source, cls="", method="", type_="method", summary="", start=1):
    return {"source": source, "class": cls, "method": method, "type": type_, "summary": summary, "start_line": start, "end_line": start + 9}


META = [
    chunk("src/Ushahidi/Core/Usecase/Post/CreatePost.php", "CreatePost", "interact", summary="Creates a post."),
    chunk("src/Ushahidi/Core/Usecase/Post/CreatePost.php", "CreatePost", "verifyValid", start=30),
    chunk("src/Ushahidi/Modules/V5/Http/Controllers/PostController.php", "PostController", "index", summary="Lists posts."),
    chunk("src/Ushahidi/Modules/V5/Models/PostValue.php", "PostValue", "value", summary="One field value."),
    chunk("app/Bus/Command/CommandBus.php", "CommandBus", "handle", summary="Routes a command."),
    chunk("routes/api.php", "", "", type_="file"),
    chunk("docs/tech-stack/table-details.md", "", "Posts table", type_="doc", summary="The posts table."),
    chunk("docs/development-and-code/use-case-internals.md", "", "Use case internals", type_="doc"),
    chunk("src/Ushahidi/Addons/Rackspace/Storage.php", "Storage", "put"),
]


def test_patterns_see_a_leading_slash():
    bus = concepts.index_by_id()["commands-bus"]
    assert concepts.matches(concepts.all_patterns(bus), "app/Bus/Command/CommandBus.php")
    routes = concepts.index_by_id()["api-versions"]
    assert concepts.matches(concepts.all_patterns(routes), "routes/api.php")
    assert not concepts.matches(concepts.all_patterns(bus), "src/Ushahidi/Core/Entity/Post.php")


def test_every_concept_id_is_unique_and_patterns_compile():
    ids = concepts.index_by_id()
    assert len(ids) >= 30 and "reports" in ids and "app-shell" in ids
    for node in ids.values():
        assert node["tagline"] and concepts.all_patterns(node)


def test_build_tree_joins_concepts_with_the_index():
    tree = concepts.build_tree(META)
    reports = concepts.find_node(tree, "reports")
    assert reports["files"] == 3 and reports["chunks"] == 4                 # parent = union of its children
    symbols = [c["symbol"] for c in reports["candidates"]]
    assert symbols[0].startswith(("PostController::", "CreatePost::"))     # controllers / use cases first
    assert "PostValue::value" in symbols
    assert [d["title"] for d in reports["docs"]] == ["Posts table"]        # by section-title term
    fields = concepts.find_node(tree, "report-fields")
    assert fields["files"] == 1 and fields["candidates"][0]["summary"] == "One field value."
    usecases = concepts.find_node(tree, "usecases")
    assert [d["title"] for d in usecases["docs"]] == ["Use case internals"]  # by path pattern
    assert concepts.find_node(tree, "media")["files"] == 1               # Addons/Rackspace
    assert concepts.find_node(tree, "nope") is None


def test_outline_is_light_and_flags_briefings():
    tree = concepts.build_tree(META)
    out = concepts.outline(tree, {"reports": {"what": "x"}})
    top = next(n for n in out if n["id"] == "reports")
    assert top["has_briefing"] is True and "candidates" not in top and top["children"][0]["has_briefing"] is False


def test_validate_briefing_keeps_only_what_the_index_backs():
    tree = concepts.build_tree(META)
    node = concepts.find_node(tree, "reports")
    parsed = {
        "what": "Reports are the pieces of information collected from the field during a crisis.",
        "how_it_works": ["CreatePost::interact saves one.", "", "PostController::index lists them."],
        "start_here": [
            {"symbol": "CreatePost::interact", "file": "src/Ushahidi/Core/Usecase/Post/CreatePost.php", "why": "The create path."},
            {"symbol": "Invented::thing", "file": "src/nope.php", "why": "made up"},
            {"symbol": "CreatePost::verifyValid", "file": "src/Ushahidi/Core/Usecase/Post/CreatePost.php", "why": "same file again"},
        ],
        "connects_to": ["surveys", "reports", "nope", "data-sources"],
        "questions": ["Where is a report saved?", "", "Who may edit a report?"],
    }
    cleaned = concepts.validate_briefing(parsed, node, set(concepts.index_by_id()))
    assert [s["symbol"] for s in cleaned["start_here"]] == ["CreatePost::interact"]   # invented dropped, one per file
    assert cleaned["start_here"][0]["start_line"] == 1 and cleaned["start_here"][0]["why"] == "The create path."
    assert cleaned["connects_to"] == ["surveys", "data-sources"]
    assert cleaned["how_it_works"] == ["CreatePost::interact saves one.", "PostController::index lists them."]
    assert cleaned["questions"] == ["Where is a report saved?", "Who may edit a report?"]
    assert concepts.validate_briefing({"what": "too short"}, node, set()) is None
    assert concepts.validate_briefing("garbage", node, set()) is None


def test_briefings_load_from_the_data_file(tmp_path, monkeypatch):
    monkeypatch.setattr(concepts, "DATA_DIR", tmp_path)
    monkeypatch.setattr(concepts, "_BRIEFINGS", {})
    assert concepts.load_briefings("ushahidi") == {}
    (tmp_path / "concepts_ushahidi.json").write_text(json.dumps({"repo": "ushahidi", "briefings": {"reports": {"what": "x"}}}))
    monkeypatch.setattr(concepts, "_BRIEFINGS", {})
    assert concepts.load_briefings("ushahidi") == {"reports": {"what": "x"}}


def test_candidates_text_lists_code_and_docs():
    tree = concepts.build_tree(META)
    text = concepts.candidates_text(concepts.find_node(tree, "reports"))
    assert "- PostController::index (src/Ushahidi/Modules/V5/Http/Controllers/PostController.php:1-10): Lists posts." in text
    assert "- DOC Posts table (docs/tech-stack/table-details.md): The posts table." in text
