"""Impact analysis (impact.py): callers, endpoints, tests, history, risk."""

import impact


def chunk(cls, method, source, start, calls="", params=""):
    return {"class": cls, "method": method, "source": source, "start_line": start, "end_line": start + 5,
            "calls": calls, "parameter_types": params, "type": "method"}


TARGET = chunk("VerifyEntityLoaded", "verifyEntityLoaded", "src/Concerns/VerifyEntityLoaded.php", 32)


def test_split_calls_and_parameter_types():
    assert impact.split_calls("$entity->getId | Post::find | helper") == [("$entity", "getId"), ("Post", "find"), ("", "helper")]
    assert impact.parameter_types("$entity->Entity | $repo->?\\App\\PostRepository") == {"$entity": "Entity", "$repo": "PostRepository"}


def test_certainty_levels_follow_the_evidence():
    relations = {"ReadUsecase": {"Usecase", "VerifyEntityLoaded"}, "Usecase": set()}
    same_class = chunk("VerifyEntityLoaded", "other", "x.php", 1)
    via_trait = chunk("ReadUsecase", "getEntity", "r.php", 1)
    typed = chunk("Service", "run", "s.php", 1, params="$checker->VerifyEntityLoaded")
    unrelated = chunk("Other", "run", "o.php", 1)

    assert impact.certainty(same_class, "$this", TARGET) == "certain"
    assert impact.certainty(via_trait, "$this", TARGET, relations) == "certain"
    assert impact.certainty(via_trait, "$this", TARGET) == "possible"          # without the class relations
    assert impact.certainty(unrelated, "VerifyEntityLoaded", TARGET) == "certain"
    assert impact.certainty(typed, "$checker", TARGET) == "likely"
    assert impact.certainty(unrelated, "$other", TARGET) == "possible"


def test_class_relations_read_extends_and_traits(tmp_path):
    (tmp_path / "ReadUsecase.php").write_text(
        "<?php\nnamespace App;\nuse Some\\\\Import;\nclass ReadUsecase extends Usecase implements X\n{\n    use VerifyEntityLoaded, Other;\n}\n")
    relations = impact.class_relations(tmp_path, ["ReadUsecase.php"])
    assert relations["ReadUsecase"] == {"Usecase", "VerifyEntityLoaded", "Other"}
    assert impact.inherits({"A": {"B"}, "B": {"C"}}, "A", "C") and not impact.inherits({"A": {"B"}}, "A", "Z")


def test_find_callers_ranks_and_deduplicates():
    chunks = [
        TARGET,
        chunk("ReadUsecase", "getEntity", "r.php", 10, calls="$this->verifyEntityLoaded | $repo->get"),
        chunk("Other", "run", "o.php", 3, calls="$x->verifyEntityLoaded"),
        chunk("Nope", "run", "n.php", 3, calls="$x->somethingElse"),
    ]
    callers = impact.find_callers(TARGET, chunks, {"ReadUsecase": {"VerifyEntityLoaded"}})
    assert [(c["class"], c["certainty"]) for c in callers] == [("ReadUsecase", "certain"), ("Other", "possible")]


def test_feature_pattern_matches_behat_requests():
    version, pattern = impact.feature_pattern("/v5/posts/{id}")
    assert version == "v5"
    assert pattern.search('When I request "/posts/12"') and pattern.search('When I request "/posts/12?format=x"')
    assert not pattern.search('When I request "/posts"') and not pattern.search('When I request "/posts/12/lock"')


def test_features_requesting_respects_the_api_version(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "v5.feature").write_text('And that the api_url is "api/v5"\nWhen I request "/posts"\n')
    (tmp_path / "tests" / "v3.feature").write_text('When I request "/posts"\n')
    found = impact.features_requesting(tmp_path, [{"method": "GET", "path": "/v5/posts"}])
    assert [f["file"] for f in found] == ["tests/v5.feature"] and found[0]["mentions"] == "endpoint"
    found = impact.features_requesting(tmp_path, [{"method": "GET", "path": "/v3/posts"}])
    assert {f["file"] for f in found} == {"tests/v3.feature", "tests/v5.feature"}


def test_risk_is_a_transparent_rule_of_thumb():
    callers = [{"certainty": "certain"}] * 3
    endpoints = [{}] * 2
    assert impact.assess_risk([], [], [{"file": "t"}], None)[0] == "low"
    level, reasons = impact.assess_risk(callers, endpoints, [], {"commits": 30})
    assert level == "high" and any("no test" in r for r in reasons) and any("30 commits" in r for r in reasons)
    assert impact.assess_risk(callers, [], [{"file": "t"}], None)[0] == "low"
    assert impact.assess_risk(callers + [{"certainty": "certain"}], [], [], None)[0] == "medium"


def test_endpoints_reaching_directly_and_through_callers():
    catalog = {"endpoints": [
        {"method": "GET", "path": "/v5/x", "controller": "C", "action": "verifyEntityLoaded",
         "handler": {"file": TARGET["source"], "start_line": 32, "end_line": 37}},
        {"method": "GET", "path": "/v5/y", "controller": "ReadUsecase", "action": "getEntity",
         "handler": {"file": "r.php", "start_line": 10, "end_line": 15}},
    ]}
    callers = [{"file": "r.php", "method": "getEntity", "class": "ReadUsecase", "certainty": "certain"}]
    reached = impact.endpoints_reaching(catalog, TARGET, callers)
    assert [(e["path"], e["via"]) for e in reached] == [("/v5/x", ""), ("/v5/y", "ReadUsecase::getEntity")]


def test_analyze_puts_it_together(tmp_path, monkeypatch):
    monkeypatch.setattr(impact, "file_history", lambda repo, path: {"commits": 2, "last": "2024-01-01"})
    report = impact.analyze(TARGET, [TARGET], {"endpoints": []}, tmp_path, "ushahidi")
    assert report["target"]["method"] == "verifyEntityLoaded" and report["risk"] == "low"
    assert report["callers"] == [] and report["history"]["commits"] == 2
