"""depgraph.py: which files depend on which (imports, namespaces, V3 container wiring) and the blast radius of a change."""

import depgraph as dg

FILES = {
    "src/Ushahidi/Modules/V5/Http/Controllers/PostController.php": """<?php
namespace Ushahidi\\Modules\\V5\\Http\\Controllers;
use Ushahidi\\Modules\\V5\\Models\\Post;
class PostController extends V5Controller { }
""",
    "src/Ushahidi/Modules/V5/Http/Controllers/V5Controller.php": """<?php
namespace Ushahidi\\Modules\\V5\\Http\\Controllers;
abstract class V5Controller { }
""",
    "src/Ushahidi/Modules/V5/Models/Post.php": """<?php
namespace Ushahidi\\Modules\\V5\\Models;
class Post { }
""",
    "src/Ushahidi/Modules/V5/Listeners/PostCreatedListener.php": """<?php
namespace Ushahidi\\Modules\\V5\\Listeners;
use Ushahidi\\Modules\\V5\\Http\\Controllers\\PostController;   // only to test two-step reach
class PostCreatedListener { }
""",
    "src/Ushahidi/Modules/V3/Repository/PostRepository.php": """<?php
namespace Ushahidi\\Modules\\V3\\Repository;
class PostRepository { }
""",
    "src/Ushahidi/Modules/V3/Usecase/CreatePost.php": """<?php
namespace Ushahidi\\Modules\\V3\\Usecase;
class CreatePost { }
""",
    "src/Ushahidi/Modules/V3/Http/Controllers/CSVController.php": """<?php
namespace Ushahidi\\Modules\\V3\\Http\\Controllers;
class CSVController { public function import() { $repo = service('repository.post'); } }
""",
    "src/Ushahidi/Modules/V3/ContainerConfig/AppConfig.php": """<?php
namespace Ushahidi\\Modules\\V3\\ContainerConfig;
use Ushahidi\\Modules\\V3;
class AppConfig {
    public function define($di) {
        $di->set('repository.post', $di->lazyNew(V3\\Repository\\PostRepository::class));
        $di->set('repo.alias', $di->lazyGet('repository.post'));
        $di->params[V3\\Usecase\\CreatePost::class]['repo'] = $di->lazyGet('repo.alias');
    }
}
""",
    "app/Providers/AppServiceProvider.php": """<?php
namespace App\\Providers;
class AppServiceProvider { public function register() { $this->app->bind(\\App\\Contracts\\Repo::class, \\Ushahidi\\Modules\\V3\\Repository\\PostRepository::class); } }
""",
    "app/Contracts/Repo.php": """<?php
namespace App\\Contracts;
interface Repo { }
""",
    "routes/web.php": "<?php\n$router->get('/', 'Ushahidi\\\\Modules\\\\V5\\\\Http\\\\Controllers\\\\PostController@index');\n",
    "tests/Unit/PostTest.php": """<?php
namespace Tests\\Unit;
use Ushahidi\\Modules\\V5\\Models\\Post;
class PostTest { }
""",
}

CONTROLLER = "src/Ushahidi/Modules/V5/Http/Controllers/PostController.php"
POST = "src/Ushahidi/Modules/V5/Models/Post.php"
REPO = "src/Ushahidi/Modules/V3/Repository/PostRepository.php"


def graph():
    return dg.build(FILES)


def test_edges_come_from_imports_namespaces_strings_and_comments_do_not_count():
    g = graph()
    assert g["uses"][CONTROLLER] == {POST, "src/Ushahidi/Modules/V5/Http/Controllers/V5Controller.php"}   # import + same namespace
    assert CONTROLLER in g["uses"]["routes/web.php"]                                                       # route string
    assert g["uses"]["src/Ushahidi/Modules/V5/Listeners/PostCreatedListener.php"] == {CONTROLLER}         # the comment adds nothing


def test_v3_container_wiring_and_laravel_bindings_are_links():
    g = graph()
    assert REPO in g["uses"]["src/Ushahidi/Modules/V3/Http/Controllers/CSVController.php"]                # service('repository.post')
    assert REPO in g["uses"]["src/Ushahidi/Modules/V3/Usecase/CreatePost.php"]                           # params via an alias key
    assert REPO in g["uses"]["src/Ushahidi/Modules/V3/ContainerConfig/AppConfig.php"]                    # V3\\... after `use ...\\V3;`
    assert REPO in g["uses"]["app/Contracts/Repo.php"]                                                   # bind(Interface, Concrete)


def test_roles_and_groups():
    assert dg.role_of("src/Ushahidi/Modules/V5/Actions/Post/Handlers/CreatePostCommandHandler.php") == "handler"
    assert dg.role_of("src/Ushahidi/Modules/V5/Actions/Post/Commands/CreatePostCommand.php") == "command"
    assert dg.role_of("src/Ushahidi/Modules/V3/Console/WebhookCommand.php") == "console"
    assert dg.role_of("src/Ushahidi/Modules/V3/Validator/Post/Create.php") == "validator"
    assert dg.role_of("tests/Unit/PostTest.php") == "test" and dg.role_of("src/Odd.php") == "other"
    assert dg.group_of("policy") == "checks" and dg.group_of("repository") == "data"


def test_file_view_counts_two_steps_endpoints_tests_and_side_effects():
    g = graph()
    catalog = {"endpoints": [{"method": "POST", "path": "/v5/posts", "controller": "PostController", "action": "store", "handler": {"file": CONTROLLER}}]}
    view = dg.file_view(g, POST, catalog)
    assert [n["name"] for n in view["upstream"]] == ["PostController"] and view["blast"]["test_total"] == 1
    assert view["blast"]["two_steps"] == 3   # PostController, then the route file and the listener
    assert view["blast"]["endpoint_total"] == 1 and view["blast"]["side_effects"] == ["PostCreatedListener"]
    assert view["blast"]["risk"] in ("low", "medium", "high") and view["blast"]["reasons"]
    assert dg.file_view(g, "nope.php") is None


def test_risk_rule_of_thumb():
    assert dg.assess(20, 12, 0, ["X"])[0] == "high"
    assert dg.assess(5, 0, 2, [])[0] == "low"
    assert dg.assess(5, 3, 1, [])[0] == "medium"
    assert "no test file refers to it" in dg.assess(1, 0, 0, [])[1]


def test_concept_view_weights_cross_concept_links():
    g = graph()
    for path, node in g["nodes"].items():
        node["concept"] = "reports" if "V5" in path else ("data" if "V3" in path else None)
    view = dg.concept_view(g, [{"id": "reports", "name": "Reports"}, {"id": "data", "name": "Data"}])
    assert {n["id"]: n["files"] for n in view["nodes"]} == {"reports": 4, "data": 4}
    assert view["edges"] == [] and view["files"] == len(FILES) - 1
    g["nodes"][POST]["concept"] = "data"
    assert dg.concept_view(g, [{"id": "reports", "name": "Reports"}])["edges"] == [{"source": "reports", "target": "data", "weight": 1}]
    classes = dg.concept_classes(g, "data")
    assert classes["total"] == 5 and {"source": CONTROLLER, "target": POST} not in classes["edges"]


def test_search_ranks_exact_then_prefix_then_substring_code_before_tests():
    g = graph()
    names = [r["name"] for r in dg.search(g, "post")]
    assert names[0] == "Post" and names.index("PostTest") > names.index("PostRepository")
    assert names.index("CreatePost") > max(names.index(n) for n in ("PostController", "PostCreatedListener", "PostRepository"))
    assert dg.search(g, "p") == [] and dg.search(g, "posttest")[0]["role"] == "test"
