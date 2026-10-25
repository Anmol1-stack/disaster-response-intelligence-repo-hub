"""API catalog: route-file parsing and handler resolution (api_catalog.py)."""

from pathlib import Path

import pytest

import api_catalog

ROUTES = r"""<?php
/**
 * $router->get('/commented-out', 'Nope@nope');   (inside a block comment)
 */
$apiVersion = '5';
$apiBase = '/v' . $apiVersion;

$router->group([
    'prefix' => $apiBase,
], function () use ($router) {
    // $router->get('/also-commented', 'Nope@nope');
    $router->group(
        [
            'prefix' => 'surveys',
            'namespace' => 'Forms',
            'middleware' => ['scope:forms', 'expiration']
        ],
        function () use ($router) {
            $router->get('/', 'SurveyController@index');
            $router->get('/{id}', 'SurveyController@show')->where('id', '[0-9]+');
            $router->group(['prefix' => '{survey_id}/roles', 'middleware' => 'auth:api'], function () use ($router) {
                $router->put('/', ['uses' => 'SurveyRoleController@replace', 'middleware' => 'feature:roles']);
            });
        }
    );
    require __DIR__ . '/extra.php';
});
Route::middleware('auth:api')->get('/user', function ($request) { return $request->user(); });
"""

EXTRA = """<?php
$router->delete('/posts/{id}', 'PostController@destroy');
"""


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "routes").mkdir()
    (tmp_path / "routes" / "api.php").write_text(ROUTES)
    (tmp_path / "routes" / "extra.php").write_text(EXTRA)
    return tmp_path


def by_path(routes):
    return {(r["method"], r["path"]): r for r in routes}


def test_groups_nest_prefix_namespace_and_middleware(repo):
    routes = by_path(api_catalog.parse_routes(repo, "routes/api.php"))

    show = routes[("GET", "/v5/surveys/{id}")]
    assert (show["controller"], show["action"], show["namespace"]) == ("SurveyController", "show", "Forms")
    assert show["middleware"] == ["scope:forms", "expiration"]
    assert show["route_file"] == "routes/api.php" and show["route_line"] == ROUTES.splitlines().index(
        "            $router->get('/{id}', 'SurveyController@show')->where('id', '[0-9]+');") + 1

    replace = routes[("PUT", "/v5/surveys/{survey_id}/roles")]
    assert replace["controller"] == "SurveyRoleController" and replace["action"] == "replace"
    assert replace["middleware"] == ["scope:forms", "expiration", "auth:api", "feature:roles"]


def test_comments_are_skipped_and_requires_followed(repo):
    routes = by_path(api_catalog.parse_routes(repo, "routes/api.php"))

    assert not any("commented" in path for _, path in routes)
    # the required file inherits the surrounding group's prefix
    assert routes[("DELETE", "/v5/posts/{id}")]["route_file"] == "routes/extra.php"
    # a closure route keeps its chained middleware
    user = routes[("GET", "/user")]
    assert user["controller"] == "closure" and user["middleware"] == ["auth:api"]
    assert len(routes) == 5


def test_blank_comments_keeps_offsets_and_strings():
    text = "a // x\n'not // a comment' /* b\nc */ d"
    blanked = api_catalog.blank_comments(text)
    assert len(blanked) == len(text) and blanked.count("\n") == text.count("\n")
    assert "'not // a comment'" in blanked and "x" not in blanked.split("\n")[0] and blanked.endswith(" d")


def test_handlers_resolve_by_module_and_through_parent_classes(tmp_path):
    (tmp_path / "Base.php").write_text("<?php class FormsController extends RESTController {}")
    routes = [
        {"method": "GET", "path": "/v5/posts", "controller": "PostController", "namespace": "", "action": "index",
         "middleware": [], "route_file": "src/Modules/V5/routes/api.php", "route_line": 3},
        {"method": "GET", "path": "/v3/forms", "controller": "FormsController", "namespace": "API\\Forms", "action": "index",
         "middleware": [], "route_file": "src/Modules/V3/routes/forms.php", "route_line": 9},
        {"method": "GET", "path": "/v3/x", "controller": "Missing", "namespace": "", "action": "index",
         "middleware": [], "route_file": "src/Modules/V3/routes/x.php", "route_line": 1},
    ]
    chunks = [
        {"class": "PostController", "method": "index", "source": "src/Modules/V3/PostController.php", "start_line": 5, "end_line": 9},
        {"class": "PostController", "method": "index", "source": "src/Modules/V5/PostController.php", "start_line": 20, "end_line": 30},
        {"class": "RESTController", "method": "index", "source": "src/Modules/V3/RESTController.php", "start_line": 40, "end_line": 50},
        {"class": "FormsController", "method": "", "source": "Base.php", "start_line": 1, "end_line": 1},
    ]

    resolved = api_catalog.resolve_handlers(routes, chunks, root=tmp_path)

    assert resolved[0]["handler"] == {"file": "src/Modules/V5/PostController.php", "start_line": 20, "end_line": 30}
    assert resolved[0]["version"] == "v5"
    assert resolved[1]["handler"]["file"] == "src/Modules/V3/RESTController.php"
    assert resolved[1]["handler"]["inherited_from"] == "RESTController"
    assert resolved[2]["handler"] is None


def test_match_endpoints_scores_shared_words():
    catalog = {"endpoints": [
        {"method": "GET", "path": "/v5/surveys", "controller": "SurveyController", "action": "index"},
        {"method": "GET", "path": "/v5/posts/{id}", "controller": "PostController", "action": "show"},
    ]}
    assert [e["path"] for e in api_catalog.match_endpoints(catalog, "Which endpoint shows a post?")] == ["/v5/posts/{id}"]
    assert api_catalog.match_endpoints(catalog, "where are the api routes") == []


USHAHIDI = Path(__file__).resolve().parents[2] / "ushahidi"


@pytest.mark.skipif(not (USHAHIDI / "src/Ushahidi/Modules/V5/routes/api.php").is_file(), reason="Ushahidi checkout not present")
def test_real_ushahidi_route_files_parse():
    routes = []
    for relative in api_catalog.ROUTE_FILES:
        routes += api_catalog.parse_routes(USHAHIDI, relative)
    paths = {(r["method"], r["path"]) for r in routes}
    assert len(routes) >= 200
    assert ("GET", "/v5/posts") in paths and ("GET", "/v3/posts") in paths
    assert all(r["path"].startswith("/") for r in routes)
