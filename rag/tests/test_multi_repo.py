"""
The second repository (2026-10-29): a Python / FastAPI code base next to
Ushahidi. Route reading, Python dependency edges, Python symbols in
scenarios, examples from handler docstrings, per-repository concepts and
benchmarks, the repository endpoints, and the picker switch that keeps
the page on Ushahidi until it is turned on.
"""

import json
import sys
import types

import pytest
from fastapi.testclient import TestClient

import api_catalog
import api_examples
import app as app_module
import concepts
import config
import depgraph
import evaluate
import impact
import scenarios

ROUTES = '''from fastapi import APIRouter

from backend.api.tasks import actions as task_actions
from backend.api.projects import resources as project_resources

v2 = APIRouter(prefix="/api/v2")


def add_api_end_points(api):
    v2.include_router(task_actions.router)
    v2.include_router(project_resources.router, prefix="/extra")
    api.include_router(v2)
'''

ACTIONS = '''from fastapi import APIRouter, Depends, Request

from backend.db import get_db
from backend.models.dtos.mapping_dto import LockTaskDTO
from backend.services.mapping_service import MappingService
from backend.services.users.authentication_service import login_required

router = APIRouter(
    prefix="/projects",
    tags=["projects"],
)

# @router.post("/commented-out/")


@router.post("/{project_id}/tasks/actions/lock-for-mapping/{task_id}/")
async def lock_for_mapping(
    request: Request,
    project_id: int,
    task_id: int,
    db=Depends(get_db),
    user=Depends(login_required),
):
    """
    Lock a task for mapping
    ---
    tags:
        - tasks
    parameters:
        - name: project_id
            in: path
            required: true
            type: integer
            default: 7
        - in: body
            name: body
            required: true
            description: JSON object for locking
            schema:
                required:
                    - status
                properties:
                    status:
                        type: string
                        description: The new status
                        default: MAPPED
                    comment:
                        type: string
    responses:
        200:
            description: Task locked
        403:
            description: Forbidden
    """
    lock_task_dto = LockTaskDTO(user_id=user.id, project_id=project_id, task_id=task_id)
    return await MappingService.lock_task_for_mapping(lock_task_dto, db)


@router.get("/{project_id}/tasks/")
async def get_project_tasks(project_id: int):
    """List the tasks"""
    return []
'''

PROJECT_RESOURCES = '''from fastapi import APIRouter

router = APIRouter(prefix="/projects")


@router.api_route("/", methods=["GET", "HEAD"])
async def list_projects():
    return []
'''

SERVICE = '''from backend.models.postgis.task import Task
from backend.models.dtos import mapping_dto
import backend.services.stats_service


class MappingService:
    @staticmethod
    async def lock_task_for_mapping(dto, db):
        return await Task.lock_task_for_mapping(dto, db)
'''

TASK_MODEL = '''class Task:
    @staticmethod
    async def lock_task_for_mapping(dto, db):
        return dto
'''

TEST_FILE = '''from backend.services.mapping_service import MappingService


def test_lock():
    assert MappingService
'''


@pytest.fixture
def checkout(tmp_path):
    files = {
        "backend/routes.py": ROUTES,
        "backend/api/tasks/actions.py": ACTIONS,
        "backend/api/projects/resources.py": PROJECT_RESOURCES,
        "backend/services/mapping_service.py": SERVICE,
        "backend/services/stats_service.py": "def update():\n    return 1\n",
        "backend/models/postgis/task.py": TASK_MODEL,
        "backend/models/dtos/mapping_dto.py": "class LockTaskDTO:\n    pass\n",
        "backend/db.py": "def get_db():\n    return None\n",
        "backend/migrations/versions/0001_x.py": "import backend.db\n",
        "tests/test_mapping.py": TEST_FILE,
    }
    for relative, text in files.items():
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return tmp_path


INFO = {"framework": "fastapi", "route_files": ("backend/routes.py",), "include_dirs": {"backend"}, "languages": ["python", "markdown"]}

CHUNKS = [
    {"source": "backend/api/tasks/actions.py", "namespace": "backend.api.tasks.actions", "class": "", "method": "lock_for_mapping",
     "type": "function", "start_line": 17, "end_line": 55},
    {"source": "backend/services/mapping_service.py", "namespace": "backend.services.mapping_service", "class": "MappingService",
     "method": "lock_task_for_mapping", "type": "method", "start_line": 7, "end_line": 9,
     "calls": "Task->lock_task_for_mapping", "parameter_types": ""},
    {"source": "backend/models/postgis/task.py", "namespace": "backend.models.postgis.task", "class": "Task",
     "method": "lock_task_for_mapping", "type": "method", "start_line": 3, "end_line": 4, "calls": "", "parameter_types": ""},
]


# ---- API catalog: FastAPI routers -------------------------------------------------------------

def test_fastapi_routes_are_read_through_the_registry(checkout):
    routes = api_catalog.build_catalog(checkout, CHUNKS, INFO)
    by_key = {(r["method"], r["path"]): r for r in routes}

    lock = by_key[("POST", "/api/v2/projects/{project_id}/tasks/actions/lock-for-mapping/{task_id}/")]
    assert lock["controller"] == "tasks.actions" and lock["action"] == "lock_for_mapping" and lock["namespace"] == "backend.api.tasks.actions"
    assert lock["middleware"] == ["login_required"] and lock["version"] == "v2" and lock["registered"] is True
    assert lock["route_file"] == "backend/api/tasks/actions.py" and lock["route_line"] == 16
    # the handler comes from the index: the module-level function chunk of that module
    assert lock["handler"] == {"file": "backend/api/tasks/actions.py", "start_line": 17, "end_line": 55}
    # trailing slash kept as declared; no auth dependency = public; the commented-out route is not listed
    assert by_key[("GET", "/api/v2/projects/{project_id}/tasks/")]["middleware"] == []
    assert not any("commented-out" in r["path"] for r in routes)
    # include_router(prefix=...) adds its prefix; api_route lists one route per method
    assert ("GET", "/api/v2/extra/projects/") in by_key and ("HEAD", "/api/v2/extra/projects/") in by_key


def test_unregistered_routers_are_still_listed_under_their_own_prefix(checkout):
    routes = api_catalog.parse_fastapi_routes(checkout, (), {"backend"})
    assert all(r["registered"] is False for r in routes)
    assert any(r["path"] == "/projects/{project_id}/tasks/" for r in routes)


def test_laravel_stays_the_default_reader(tmp_path):
    (tmp_path / "routes").mkdir()
    (tmp_path / "routes" / "api.php").write_text("<?php\n$router->get('/posts', 'PostController@index');\n")
    assert [r["path"] for r in api_catalog.build_catalog(tmp_path, [], {"framework": "laravel"})] == ["/posts"]
    assert [r["path"] for r in api_catalog.build_catalog(tmp_path, [])] == ["/posts"]


# ---- dependency graph: Python imports ---------------------------------------------------------

def test_python_files_link_by_import_and_get_python_roles(checkout):
    files = depgraph.read_checkout(checkout, {"backend"}, ("python",))
    assert "backend/migrations/versions/0001_x.py" not in files and "tests/test_mapping.py" in files

    graph = depgraph.build(files)
    uses = graph["uses"]
    assert "backend/services/mapping_service.py" in uses["backend/api/tasks/actions.py"]
    assert "backend/models/dtos/mapping_dto.py" in uses["backend/api/tasks/actions.py"]
    assert uses["backend/services/mapping_service.py"] >= {"backend/models/postgis/task.py", "backend/services/stats_service.py"}
    assert "backend/services/mapping_service.py" in uses["tests/test_mapping.py"]
    nodes = graph["nodes"]
    assert nodes["backend/api/tasks/actions.py"]["role"] == "controller"
    assert nodes["backend/services/mapping_service.py"]["role"] == "service"
    assert nodes["backend/models/postgis/task.py"]["role"] == "model"
    assert nodes["backend/models/dtos/mapping_dto.py"]["role"] == "resource"
    assert nodes["backend/db.py"]["role"] == "wiring" and nodes["tests/test_mapping.py"]["role"] == "test"
    assert nodes["backend/services/mapping_service.py"]["name"] == "MappingService"
    assert depgraph.area_of("backend/services/mapping_service.py") == "Services"
    assert depgraph.group_of("service") == "logic" and depgraph.group_of("messaging") == "logic"


def test_relative_imports_resolve_against_the_package():
    facts = depgraph.parse_python("from .task import Task\nfrom ..dtos import mapping_dto\n", "backend/models/postgis/project.py")
    assert "backend.models.postgis.task" in facts["imported"] and "backend.models.dtos.mapping_dto" in facts["imported"]


# ---- scenarios: Python symbols ----------------------------------------------------------------

def test_scenario_symbols_cover_python_functions_and_classes(checkout):
    assert scenarios.split_symbol("MappingService::lock_task_for_mapping") == ("MappingService", "lock_task_for_mapping")
    assert scenarios.split_symbol("lock_for_mapping") == ("", "lock_for_mapping")      # a module-level function
    assert scenarios.split_symbol("MappingService") == ("MappingService", "")           # a class
    assert scenarios.line_in_file(checkout, "backend/api/tasks/actions.py", "", "lock_for_mapping") == 17
    assert scenarios.line_in_file(checkout, "backend/services/mapping_service.py", "MappingService", "") == 6
    assert scenarios.line_in_file(checkout, "backend/services/mapping_service.py", "MappingService", "nope") is None


def test_route_steps_match_with_or_without_the_trailing_slash():
    catalog = {"endpoints": [{"method": "POST", "path": "/api/v2/projects/", "route_file": "backend/api/projects/resources.py", "route_line": 9,
                              "middleware": ["login_required"]}]}
    index = scenarios.route_index(catalog)
    step = {"file": "x.py", "symbol": "create_project", "route": "POST /api/v2/projects"}
    out = scenarios.resolve_step(step, {}, None, index)
    assert out["route_info"]["line"] == 9 and out["route_info"]["middleware"] == ["login_required"]
    assert out["class"] == "" and out["method"] == "create_project"


# ---- impact: Python test files ----------------------------------------------------------------

def test_python_tests_are_searched_for_python_repositories(checkout):
    (checkout / "tests" / "test_api.py").write_text("def test_it():\n    assert lock_for_mapping\n")   # before the files are read (cached per root)
    tests = impact.tests_mentioning(checkout, "MappingService", "lock_task_for_mapping", "*.py")
    assert tests == [{"file": "tests/test_mapping.py", "mentions": "class"}]
    # a class-less target (a route handler) is looked up by its name
    assert impact.tests_mentioning(checkout, "", "lock_for_mapping", "*.py") == [{"file": "tests/test_api.py", "mentions": "method"}]
    assert impact.tests_mentioning(checkout, "", "", "*.py") == []

    target = CHUNKS[2]
    out = impact.analyze(target, CHUNKS, {"endpoints": []}, checkout, "tasking_manager", ("python", "markdown"))
    assert out["callers"][0]["class"] == "MappingService" and out["callers"][0]["certainty"] == "certain"


# ---- example requests from handler docstrings -----------------------------------------------

def test_fastapi_example_comes_from_the_handler_docstring(checkout):
    routes = api_catalog.build_catalog(checkout, CHUNKS, INFO)
    lock = next(r for r in routes if r["action"] == "lock_for_mapping")

    e = api_examples.example_for(lock, checkout, "fastapi")

    assert e["url"] == api_examples.BASE_URL + "/api/v2/projects/7/tasks/actions/lock-for-mapping/1/"   # documented default id, else 1
    assert e["needs_login"] is True and e["as"] == "a logged-in user" and e["source"] == "docs" and e["documented"] is True
    assert [f["field"] for f in e["rules"]] == ["status", "comment"] and e["rules"][0]["required"] is True and e["rules"][1]["required"] is False
    assert e["body"] == {"status": "MAPPED", "comment": "example"} and e["body_source"] == "docs"
    assert [(o["status"], o["scenario"]) for o in e["outcomes"]] == [(200, "Task locked"), (403, "Forbidden")]
    assert e["request_class"]["name"] == "LockTaskDTO" and e["request_class"]["file"] == "backend/models/dtos/mapping_dto.py"
    assert "Authorization: Token YOUR_SESSION_TOKEN" in e["curl"] and '"status": "MAPPED"' in e["curl"]

    plain = next(r for r in routes if r["action"] == "get_project_tasks")
    p = api_examples.example_for(plain, checkout, "fastapi")
    assert p["documented"] is False and p["body"] is None and p["outcomes"] == [] and p["needs_login"] is False


def test_lenient_block_parser_reads_the_tasking_manager_docstring_style():
    block = api_examples.swagger_block("""Lock\n    ---\n    parameters:\n        - in: body\n            name: body\n            schema:\n            properties:\n                projectName:\n                    type: string\n                    default: HOT Project\n    responses:\n        201:\n            description: Created\n""")
    assert block["parameters"][0]["in"] == "body" and block["parameters"][0]["properties"]["projectName"]["default"] == "HOT Project"
    assert block["responses"][201]["description"] == "Created"
    assert api_examples.swagger_block("no separator here") == {}


# ---- concepts and benchmarks per repository --------------------------------------------------

def test_concept_definitions_come_from_the_repository_data_file(tmp_path, monkeypatch):
    monkeypatch.setattr(concepts, "DATA_DIR", tmp_path)
    concepts.forget()
    (tmp_path / "concepts_demo.json").write_text(json.dumps({
        "repo": "demo",
        "concepts": [{"id": "tasks", "name": "Tasks", "tagline": "t", "patterns": [r"backend/services/mapping_service\.py"],
                      "children": [{"id": "locks", "name": "Locks", "tagline": "l", "patterns": [r"/task\.py$"]}]}],
        "doc_terms": {"tasks": ["task"]},
        "briefings": {"tasks": {"what": "Tasks are the work units."}},
    }))
    try:
        assert concepts.definitions("ushahidi") is concepts.CONCEPTS and concepts.definitions("nothing") == []
        defs = concepts.definitions("demo")
        tree = concepts.build_tree(CHUNKS + [{"source": "docs/x.md", "type": "doc", "method": "Task flow"}], defs, concepts.doc_terms("demo"))
        assert [n["id"] for n in tree] == ["tasks"] and tree[0]["files"] == 2          # own pattern + the child's
        assert tree[0]["docs"][0]["title"] == "Task flow"
        # a module-level function is a candidate by its bare name, a method by Class::method
        names = {c["symbol"] for c in concepts.build_tree(CHUNKS, [{"id": "all", "name": "All", "tagline": "", "patterns": [r"backend/"]}])[0]["candidates"]}
        assert {"lock_for_mapping", "MappingService::lock_task_for_mapping", "Task::lock_task_for_mapping"} <= names
        assert concepts.load_briefings("demo")["tasks"]["what"].startswith("Tasks")
    finally:
        concepts.forget()


def test_benchmark_file_per_repository():
    assert evaluate.questions_file(None) == evaluate.QUESTIONS_FILE
    assert evaluate.questions_file("ushahidi") == evaluate.QUESTIONS_FILE
    assert evaluate.questions_file("all") == evaluate.QUESTIONS_FILE
    assert evaluate.questions_file("tasking_manager").name == "questions_tasking_manager.json"
    assert evaluate.corpus_label("ushahidi").startswith("Ushahidi `") and evaluate.corpus_label("all") == "all repositories"
    assert evaluate.corpus_label("tasking_manager") == f"tasking_manager `{config.TASKING_MANAGER_COMMIT[:8]}`"


def test_the_tasking_manager_benchmark_is_well_formed():
    data = json.loads(evaluate.questions_file("tasking_manager").read_text(encoding="utf-8"))
    assert data["repo"] == "tasking_manager" and data["commit"] == config.TASKING_MANAGER_COMMIT
    assert len(data["questions"]) == 24
    for q in data["questions"]:
        assert q["category"] and q["question"].endswith("?") and q["relevant"]
        assert all(p.startswith(("backend/", "docs/")) or p in ("README.md", "AGENTS.md") for p in q["relevant"]), q["relevant"]


# ---- configuration and the picker switch -----------------------------------------------------

def test_repository_configuration(monkeypatch, tmp_path):
    names = [name for name, *_ in config.clone_targets()]
    assert names == ["ushahidi", "tasking_manager", "drone_tm", "field_tm"]   # "self" is HEAD: never cloned
    assert config.REPOS["self"]["hidden"] is True
    assert config.visible_repos() == ["ushahidi", "tasking_manager", "drone_tm", "field_tm"]
    assert config.REPOS["tasking_manager"]["framework"] == "fastapi" and "migrations" in config.REPOS["tasking_manager"]["exclude_dirs"]
    monkeypatch.setenv("DEMO_PATH", str(tmp_path))
    assert config.checkout_path("DEMO_PATH", "demo") == tmp_path
    monkeypatch.delenv("DEMO_PATH")
    assert config.checkout_path("DEMO_PATH", "demo-folder-that-does-not-exist") == config.PROJECT_DIR / "demo-folder-that-does-not-exist"


def test_picker_is_off_unless_switched_on(monkeypatch):
    assert app_module.with_ui_settings({})["repo_picker"] is False
    monkeypatch.setattr(config, "UI_REPO_PICKER", True)
    assert app_module.with_ui_settings({})["repo_picker"] is True
    monkeypatch.setattr(config, "REPOS", {"ushahidi": config.REPOS["ushahidi"], "self": config.REPOS["self"]})
    assert app_module.with_ui_settings({})["repo_picker"] is False            # one visible repository: nothing to pick


def test_page_keeps_the_picker_hidden_and_the_old_bindings_work():
    page = TestClient(app_module.app).get("/").text
    assert 'id="repoPicker"' in page and 'class="repo-picker hidden"' in page
    for element_id in ("repoSelect", "questionGrid", "incidentChips", "repoTab", "datasetTab", "sidebarRepoLink"):
        assert f'id="{element_id}"' in page, element_id
    assert "Ushahidi AI" in page and 'data-question="Where is an incoming SMS report parsed?"' in page


def test_sourcegraph_target_per_repository():
    assert app_module.sourcegraph_target(None) == (None, None)
    assert app_module.sourcegraph_target("ushahidi") == (None, None)
    assert app_module.sourcegraph_target("all") == (None, None)
    assert app_module.sourcegraph_target("tasking_manager") == ("github.com/hotosm/tasking-manager", config.TASKING_MANAGER_COMMIT)
    assert app_module.sourcegraph_target("self")[0] == "github.com/Anmol1-stack/disaster-response-intelligence-repo-hub"
    assert app_module.sourcegraph_target("self")[1] is None                   # HEAD is not a revision Sourcegraph knows


def test_repos_and_questions_endpoints(monkeypatch):
    import rag_api
    client = TestClient(app_module.app)
    monkeypatch.setattr(rag_api, "repositories", lambda: {"default": "ushahidi", "repos": [{"name": "ushahidi", "label": "Ushahidi Platform"}]})
    assert client.get("/api/repos").json()["repos"][0]["label"] == "Ushahidi Platform"

    out = client.get("/api/questions", params={"repo": "tasking_manager"}).json()
    assert out["repo"] == "tasking_manager" and out["count"] == 24 and out["file"] == "eval/questions_tasking_manager.json"
    assert sum(len(c["questions"]) for c in out["categories"]) == 24
    assert client.get("/api/questions").json()["count"] == 33                   # the default repository's benchmark
    assert client.get("/api/questions", params={"repo": "self"}).status_code == 404
    assert client.get("/api/questions", params={"repo": "nope"}).status_code == 422


def test_investigate_forwards_the_repository_only_when_given(monkeypatch):
    seen = []
    fake = types.ModuleType("investigate")
    fake.run_investigation = lambda incident, **options: seen.append(options) or {"mode": "rules"}
    monkeypatch.setitem(sys.modules, "investigate", fake)
    client = TestClient(app_module.app)
    client.post("/api/investigate", json={"incident": "Tasks stay locked after the mapper closed the browser", "use_ai": False})
    client.post("/api/investigate", json={"incident": "Tasks stay locked after the mapper closed the browser", "use_ai": False, "repo": "tasking_manager"})
    assert seen == [{"model": None, "use_ai": False}, {"model": None, "use_ai": False, "repo": "tasking_manager"}]
    assert client.post("/api/investigate", json={"incident": "Tasks stay locked after the mapper closed", "repo": "nope"}).status_code == 422


def test_project_facts_name_the_other_repositories(monkeypatch):
    import rag_api
    monkeypatch.setattr(rag_api, "_PROJECT_FACTS", {})
    monkeypatch.setattr(rag_api, "_ABOUT", {"ushahidi": {"facts": ["Ushahidi is a crisis-mapping platform."]}})
    monkeypatch.setattr(rag_api, "get_retriever", lambda: types.SimpleNamespace(stats=lambda: {"repos": {"ushahidi": {"chunks": 5}}}))
    facts = rag_api.project_facts("ushahidi")
    assert "Ushahidi is a crisis-mapping platform." in facts and "HOT Tasking Manager" in facts and "This hub's own code" not in facts


# ---- the hand-written data files of the Tasking Manager -------------------------------------

TM_ROOT = config.REPOS["tasking_manager"]["path"]
ABOUT_KEYS = ("label", "short", "tagline", "summary", "facts", "highlights", "flow", "sample_questions", "incidents", "code_map_examples",
              "search_examples")


def _defined_at(root, file, symbol, line):
    """True when `symbol` (Class::method, function or Class) is defined in `file` of the checkout, at `line` when given (ast)."""

    import ast

    tree = ast.parse((root / file).read_text(encoding="utf-8"))
    cls, method = scenarios.split_symbol(symbol)
    classes = {node.name: node for node in ast.walk(tree) if isinstance(node, ast.ClassDef)}
    if cls and not method:
        node = classes.get(cls)
        return node is not None and (line is None or node.lineno == line)
    scope = classes.get(cls) if cls else tree
    if scope is None:
        return False
    for node in ast.walk(scope):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == method and (line is None or node.lineno == line):
            return True
    return False


def test_about_files_describe_both_repositories():
    for name in ("ushahidi", "tasking_manager"):
        about = json.loads((concepts.DATA_DIR / f"about_{name}.json").read_text(encoding="utf-8"))
        assert about["repo"] == name and all(about.get(k) for k in ABOUT_KEYS), name
        assert len(about["highlights"]) == 6 and len(about["sample_questions"]) == 6 and 3 <= len(about["incidents"]) <= 4
        assert all(q["color"] in ("amber", "green", "blue", "violet", "teal", "pink") for q in about["sample_questions"])
    # the Ushahidi text is the page's original content, so the picker-off page and the picker-on page agree
    ushahidi = json.loads((concepts.DATA_DIR / "about_ushahidi.json").read_text(encoding="utf-8"))
    assert ushahidi["sample_questions"][0]["question"] == "Where is an incoming SMS report parsed?"


@pytest.mark.skipif(not (concepts.DATA_DIR / "concepts_tasking_manager.json").is_file(), reason="concept file not written yet")
def test_tasking_manager_concepts_are_consistent():
    concepts.forget()
    data = concepts.load_data("tasking_manager")
    defs = concepts.definitions("tasking_manager")
    assert 8 <= len(defs) <= 12
    nodes = concepts.index_by_id(defs)
    ids = list(nodes)
    assert len(ids) == len(set(ids)) and all(concepts.all_patterns(node) for node in nodes.values())
    briefings = data["briefings"]
    missing = [i for i in ids if i not in briefings]
    assert not missing, f"concepts without a briefing: {missing}"
    for cid, b in briefings.items():
        assert cid in ids and len(b["what"]) >= 20 and 3 <= len(b["how_it_works"]) <= 6 and len(b["start_here"]) == 3, cid
        assert all(c in ids and c != cid for c in b["connects_to"]), cid
        if TM_ROOT.is_dir():
            for item in b["start_here"]:
                assert _defined_at(TM_ROOT, item["file"], item["symbol"], item["start_line"]), (cid, item["file"], item["symbol"], item["start_line"])
    if TM_ROOT.is_dir():   # the map should place most backend files in a concept
        files = [p.relative_to(TM_ROOT).as_posix() for p in (TM_ROOT / "backend").rglob("*.py") if "/migrations/" not in "/" + p.as_posix()]
        tops = [concepts.all_patterns(c) for c in defs]
        unassigned = [f for f in files if not any(concepts.matches(p, f) for p in tops)]
        assert len(unassigned) <= len(files) * 0.15, unassigned[:10]


@pytest.mark.skipif(not (concepts.DATA_DIR / "scenarios_tasking_manager.json").is_file(), reason="scenario file not written yet")
def test_tasking_manager_scenarios_are_consistent():
    data = json.loads((concepts.DATA_DIR / "scenarios_tasking_manager.json").read_text(encoding="utf-8"))
    assert data["repo"] == "tasking_manager" and data["commit"] == config.TASKING_MANAGER_COMMIT
    cards = scenarios.outline(data)
    assert 3 <= len(cards) <= 5 and len({c["id"] for c in cards}) == len(cards)
    for s in data["scenarios"]:
        for v in s["versions"]:
            steps = v["steps"]
            assert 5 <= len(steps) <= 10, s["id"]
            assert steps[0]["layer"] == "entry" and steps[0].get("route", "").split(" ")[0] in ("GET", "POST", "PUT", "PATCH", "DELETE"), s["id"]
            for step in steps:
                assert step["layer"] in scenarios.LAYERS, (s["id"], step["title"])
                assert step["file"].startswith("backend/") and step["what"] and step["symbol"], (s["id"], step["title"])
                if TM_ROOT.is_dir():
                    assert _defined_at(TM_ROOT, step["file"], step["symbol"], None), (s["id"], step["file"], step["symbol"])
    if TM_ROOT.is_dir():   # every entry route is a real decorator
        routes = {(r["method"], r["path"].rstrip("/")) for r in api_catalog.build_catalog(TM_ROOT, [], config.REPOS["tasking_manager"])}
        for s in data["scenarios"]:
            for v in s["versions"]:
                verb, _, path = v["steps"][0]["route"].partition(" ")
                assert (verb, path.rstrip("/")) in routes, (s["id"], v["steps"][0]["route"])


# ---- features hidden on the page (2026-10-29) --------------------------------------------------

def test_hidden_features_default_and_parsing(monkeypatch):
    assert config.parse_hidden_features(config.DEFAULT_HIDDEN_FEATURES) == ("investigate", "scenarios", "concept-explanations")
    assert config.parse_hidden_features("") == () and config.parse_hidden_features(" Investigate , nope") == ("investigate",)
    page = TestClient(app_module.app).get("/").text
    assert f'<body data-hidden="{" ".join(config.UI_HIDDEN_FEATURES)}">' in page
    assert app_module.with_ui_settings({})["hidden_features"] == list(config.UI_HIDDEN_FEATURES)
    # the markup of the hidden features stays (the scripts bind to it); only CSS hides it
    assert 'data-tab="investigate"' in page and 'id="conceptReadView"' in page
    monkeypatch.setattr(config, "UI_HIDDEN_FEATURES", ("investigate",))
    assert app_module.with_ui_settings({})["hidden_features"] == ["investigate"]
