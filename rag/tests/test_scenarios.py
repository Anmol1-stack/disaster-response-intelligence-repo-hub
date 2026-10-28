"""scenarios.py: the hand-written walkthroughs stay true to the code (every step exists) and resolve against the index."""

from pathlib import Path

import pytest

import config
import scenarios

DATA = scenarios.load("ushahidi")
ROOT = Path(config.REPOS["ushahidi"]["path"])


def all_steps():
    for s in DATA["scenarios"]:
        for v in s["versions"]:
            for step in v["steps"]:
                yield s["id"], v["id"], step


def test_scenarios_are_well_formed():
    ids = [s["id"] for s in DATA["scenarios"]]
    assert len(ids) == len(set(ids)) >= 4
    for sid, vid, step in all_steps():
        assert step["layer"] in scenarios.LAYERS, (sid, vid, step["title"])
        assert step["title"] and step["what"] and step["file"].endswith(".php") and "::" in step["symbol"]
    web = scenarios.find_scenario(DATA, "web-report")
    assert {v["id"] for v in web["versions"]} == {"v5", "v3"} and len(web["compare"]["rows"]) >= 5


@pytest.mark.skipif(not ROOT.is_dir(), reason="needs the Ushahidi checkout next to rag/")
def test_every_step_names_a_method_that_exists_at_the_pinned_commit():
    missing = [(sid, vid, step["symbol"]) for sid, vid, step in all_steps()
               if scenarios.line_in_file(ROOT, step["file"], *scenarios.split_symbol(step["symbol"])) is None]
    assert missing == []
    for s in DATA["scenarios"]:
        for a in (s.get("compare") or {}).get("activity", []):
            assert (ROOT / a["file"]).is_file(), a["file"]


def test_a_step_is_resolved_from_the_index_first_then_from_the_file(tmp_path):
    (tmp_path / "A.php").write_text("<?php\nclass A {\n    public function run($x)\n    {\n    }\n}\n")
    index = scenarios.chunk_index([{"source": "A.php", "class": "A", "method": "run", "start_line": 3, "end_line": 5},
                                   {"source": "A.php", "class": "A", "method": "", "start_line": 2, "end_line": 6}])
    step = {"file": "A.php", "symbol": "A::run", "layer": "logic", "title": "t", "what": "w"}
    assert scenarios.resolve_step(step, index)["found"] == "index"
    from_file = scenarios.resolve_step(step, {}, root=tmp_path)
    assert (from_file["found"], from_file["start_line"], from_file["class"], from_file["method"]) == ("file", 3, "A", "run")
    assert scenarios.resolve_step({**step, "symbol": "A::gone"}, {}, root=tmp_path)["found"] == "missing"
    assert scenarios.resolve_step({**step, "symbol": "A"}, {}, root=tmp_path)["start_line"] == 2


def test_route_steps_get_the_declaration_and_middleware_from_the_catalog():
    catalog = {"endpoints": [{"method": "POST", "path": "/v5/posts", "route_file": "routes/api.php", "route_line": 147, "middleware": ["scope:posts"]}]}
    step = {"file": "C.php", "symbol": "C::store", "route": "POST /v5/posts"}
    info = scenarios.resolve_step(step, {}, routes=scenarios.route_index(catalog))["route_info"]
    assert info == {"method": "POST", "path": "/v5/posts", "file": "routes/api.php", "line": 147, "middleware": ["scope:posts"]}
    assert scenarios.resolve_step({**step, "route": "GET /nope"}, {}, routes={})["route_info"] is None


def test_outline_is_light_and_detail_adds_lines_layers_and_activity():
    cards = scenarios.outline(DATA)
    assert all("steps" not in c and c["versions"] for c in cards)
    web = scenarios.find_scenario(DATA, "web-report")
    history = {"src/Ushahidi/Modules/V5/Http/Controllers/PostController.php": {"commits": 27, "first": "2022-08-25", "last": "2024-09-19"}}
    out = scenarios.detail(web, [], root=None, catalog={"endpoints": []}, history=history.get)
    assert out["layers"] == scenarios.LAYERS
    assert all(step["found"] == "missing" for v in out["versions"] for step in v["steps"])   # no index, no checkout
    activity = {a["label"]: a for a in out["compare"]["activity"]}
    assert activity["V5 posts controller"]["commits"] == 27 and activity["V3 posts controller"]["commits"] is None
