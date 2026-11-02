"""
The third and fourth repositories (2026-11-02): the HOT Drone Tasking Manager
(FastAPI, backend in src/backend, routers mounted with prefix=api_prefix) and
the HOT Field Tasking Manager (Litestar: Router(path=..., route_handlers=[...])).
Nested include folders, the two route readers, typed path parameters, test
folders per repository, and - when the checkouts and data files are there -
their catalogs, concept maps, scenarios, benchmarks and about pages.
"""

import json
from pathlib import Path

import pytest

import api_catalog
import chunking
import concepts
import config
import evaluate
import impact
import prompts
import rag_api
import scenarios
from test_multi_repo import ABOUT_KEYS, _defined_at

NEW_REPOS = ("drone_tm", "field_tm")


def write(root, relative, text):
    path = Path(root) / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


# ---- nested include folders ------------------------------------------------------------------

def test_find_files_accepts_a_nested_include_folder(tmp_path):
    for relative in ("src/backend/app/a.py", "src/frontend/b.py", "backend/c.py", "README.md", "src/backend/tests/t.py"):
        write(tmp_path, relative, "x = 1\n")

    found = {p.relative_to(tmp_path).as_posix() for p in chunking.find_files(tmp_path, {"src/backend", "."}, "*.py",
                                                                              exclude_dirs={"tests"})}
    assert found == {"src/backend/app/a.py"}
    # a one-level entry keeps its old meaning
    assert {p.relative_to(tmp_path).as_posix() for p in chunking.find_files(tmp_path, {"backend"}, "*.py")} == {"backend/c.py"}


def test_explain_and_refactor_may_read_files_under_a_nested_include_folder():
    info = config.REPOS["drone_tm"]
    assert rag_api.repo_file_allowed(Path("src/backend/app/tasks/task_routes.py"), info)
    assert rag_api.repo_file_allowed(Path("README.md"), info)
    assert not rag_api.repo_file_allowed(Path("src/frontend/app.tsx"), info)
    assert not rag_api.repo_file_allowed(Path("src/backend/tests/test_x.py"), info)     # excluded folder
    assert not rag_api.repo_file_allowed(Path("src/backend/.env"), info)


# ---- FastAPI: Drone TM's style ---------------------------------------------------------------

DRONE_MAIN = '''from app.config import settings
from app.projects import classification_routes, project_routes
from app.public_routes import router as public_router
from app.tasks import (
    task_routes,
)

def get_application():
    api_prefix = settings.API_PREFIX
    _app = FastAPI()
    _app.include_router(project_routes.router, prefix=api_prefix)
    _app.include_router(classification_routes.router, prefix=api_prefix)
    _app.include_router(task_routes.router, prefix=api_prefix)
    _app.include_router(public_router, prefix=api_prefix)
    return _app
'''

DRONE_PROJECTS = '''from fastapi import APIRouter, Depends
router = APIRouter(prefix="/projects", tags=["Projects"])

@router.get("/{project_id}")
async def read_project(project_id, user_data=Depends(login_required)):
    """One project."""
'''

DRONE_PUBLIC = '''from fastapi import APIRouter
router = APIRouter(tags=["Public"])

@router.get("/public/presigned-url")
async def get_presigned_url():
    pass
'''


@pytest.fixture
def drone_checkout(tmp_path):
    write(tmp_path, "src/backend/app/main.py", DRONE_MAIN)
    write(tmp_path, "src/backend/app/projects/project_routes.py", DRONE_PROJECTS)
    write(tmp_path, "src/backend/app/projects/classification_routes.py",
          'router = APIRouter(prefix="/projects")\n\n@router.post("/{project_id}/classify")\nasync def classify():\n    pass\n')
    write(tmp_path, "src/backend/app/tasks/task_routes.py",
          'router = APIRouter(prefix="/tasks")\n\n@router.get("/")\nasync def list_tasks():\n    pass\n')
    write(tmp_path, "src/backend/app/public_routes.py", DRONE_PUBLIC)
    write(tmp_path, "src/backend/tests/test_routes.py",
          'router = APIRouter(prefix="/x")\n\n@router.get("/y")\nasync def not_a_route():\n    pass\n')
    return tmp_path


def test_fastapi_reader_follows_multi_imports_direct_routers_and_a_prefix_variable(drone_checkout):
    info = {"framework": "fastapi", "include_dirs": {"src/backend"}, "route_files": ("src/backend/app/main.py",),
            "python_root": "src/backend", "route_prefixes": {"api_prefix": "/api"}}

    routes = {(r["method"], r["path"]): r for r in api_catalog.build_catalog(drone_checkout, [], info)}

    assert set(routes) == {("GET", "/api/projects/{project_id}"), ("POST", "/api/projects/{project_id}/classify"),
                           ("GET", "/api/tasks/"), ("GET", "/api/public/presigned-url")}
    project = routes[("GET", "/api/projects/{project_id}")]
    assert project["controller"] == "projects.project_routes" and project["action"] == "read_project"
    assert project["namespace"] == "src.backend.app.projects.project_routes" and project["middleware"] == ["login_required"]
    assert all(r["registered"] for r in routes.values())


def test_python_imports_reads_aliases_and_parenthesised_lists():
    text = "from a.b import c, d as e\nfrom f import (\n    g,\n    h as i,\n)\nfrom j import *\n"
    assert api_catalog.python_imports(text) == {"c": ("a.b", "c"), "e": ("a.b", "d"), "g": ("f", "g"), "i": ("f", "h")}


# ---- Litestar: Field TM's style --------------------------------------------------------------

FIELD_MAIN = '''from litestar import Litestar, Router
from app.central.central_routes import central_router
from app.htmx.htmx_routes import htmx_router

def configure_root_router() -> Router:
    return Router(path="/", route_handlers=[heartbeat])

@get("/__heartbeat__")
async def heartbeat() -> None:
    pass

def create_app():
    route_handlers = [configure_root_router(), central_router, htmx_router]
    return Litestar(route_handlers=route_handlers)
'''

FIELD_CENTRAL = '''from litestar import Router, post
from litestar.di import Provide

@post(
    "/odk-creds-test",
    dependencies={"auth_user": Provide(login_required), "db": Provide(db_conn)},
)
async def odk_creds_test(data: dict) -> None:
    """Test the ODK credentials."""

central_router = Router(path="/api/v1/central", tags=["api"], route_handlers=[odk_creds_test])
'''

FIELD_HTMX = '''from litestar import Router
from app.htmx.basemap_routes import ROUTE_HANDLERS as BASEMAP_HANDLERS
from app.htmx.detail_routes import project_details

htmx_router = Router(
    path="/",
    route_handlers=[
        project_details,
        *BASEMAP_HANDLERS,
    ],
)
'''

FIELD_DETAIL = '''from litestar import get

@get(path="/projects/{project_id:int}", dependencies={"current_user": Provide(mapper)})
async def project_details(project_id: int):
    pass

@get("/orphan")
async def orphan():
    pass
'''

FIELD_BASEMAP = '''from litestar import route, HttpMethod

@route(path=["/basemap/{project_id:int}", "/basemap/latest"], http_method=[HttpMethod.GET, HttpMethod.POST])
async def basemap(project_id: int):
    pass

ROUTE_HANDLERS = [basemap]
'''


@pytest.fixture
def field_checkout(tmp_path):
    write(tmp_path, "src/backend/app/main.py", FIELD_MAIN)
    write(tmp_path, "src/backend/app/central/central_routes.py", FIELD_CENTRAL)
    write(tmp_path, "src/backend/app/htmx/htmx_routes.py", FIELD_HTMX)
    write(tmp_path, "src/backend/app/htmx/detail_routes.py", FIELD_DETAIL)
    write(tmp_path, "src/backend/app/htmx/basemap_routes.py", FIELD_BASEMAP)
    return tmp_path


def test_litestar_reader_mounts_handlers_through_routers_lists_and_imports(field_checkout):
    info = {"framework": "litestar", "include_dirs": {"src/backend"}, "python_root": "src/backend"}

    routes = {(r["method"], r["path"]): r for r in api_catalog.build_catalog(field_checkout, [], info)}

    assert set(routes) == {
        ("GET", "/__heartbeat__"), ("POST", "/api/v1/central/odk-creds-test"), ("GET", "/projects/{project_id}"),
        ("GET", "/basemap/{project_id}"), ("POST", "/basemap/{project_id}"), ("GET", "/basemap/latest"),
        ("POST", "/basemap/latest"), ("GET", "/orphan"),
    }
    central = routes[("POST", "/api/v1/central/odk-creds-test")]
    assert central["controller"] == "central.central_routes" and central["action"] == "odk_creds_test"
    assert central["middleware"] == ["login_required"] and central["registered"]
    assert routes[("GET", "/projects/{project_id}")]["middleware"] == ["mapper"]
    assert routes[("GET", "/orphan")]["registered"] is False          # declared, but no router reaches it


def test_litestar_handler_docstrings_feed_the_example_request(field_checkout):
    info = {"framework": "litestar", "include_dirs": {"src/backend"}, "python_root": "src/backend"}
    endpoint = next(r for r in api_catalog.build_catalog(field_checkout, [], info) if r["action"] == "odk_creds_test")
    endpoint["handler"] = {"file": endpoint["route_file"], "start_line": 4, "end_line": 9}

    import api_examples
    example = api_examples.example_for(endpoint, field_checkout, "litestar")

    assert example["endpoint"]["path"] == "/api/v1/central/odk-creds-test" and "curl" in example


def test_scenario_routes_match_typed_and_plain_parameters():
    assert scenarios.route_key("GET", "/projects/{project_id:int}/") == scenarios.route_key("GET", "/projects/{project_id}")


# ---- test folders per repository -------------------------------------------------------------

def test_impact_searches_the_repository_test_folders(tmp_path):
    write(tmp_path, "src/backend/tests/test_tasks.py", "def test_lock():\n    TaskCrud.lock_task()\n")
    write(tmp_path, "tests/test_other.py", "TaskCrud\n")

    found = impact.tests_mentioning(tmp_path, "TaskCrud", "lock_task", "*.py", ("src/backend/tests",))

    assert found == [{"file": "src/backend/tests/test_tasks.py", "mentions": "both"}]
    assert [t["file"] for t in impact.tests_mentioning(tmp_path, "TaskCrud", "", "*.py")] == ["tests/test_other.py"]


# ---- configuration -----------------------------------------------------------------------------

@pytest.mark.parametrize("name", NEW_REPOS)
def test_new_repositories_are_configured_like_the_others(name):
    info = config.REPOS[name]
    assert info["commit"] and len(info["commit"]) == 40 and info["url"].startswith("https://github.com/hotosm/")
    assert info["include_dirs"] == {"src/backend"} and info["python_root"] == "src/backend"
    assert {"tests", "migrations"} <= set(info["exclude_dirs"]) and info["test_dirs"] == ("src/backend/tests",)
    assert name in prompts.REPOSITORY_NAMES
    assert evaluate.corpus_label(name) == f"{name} `{info['commit'][:8]}`"
    assert evaluate.questions_file(name).name == f"questions_{name}.json"


# ---- the real checkouts and the data files (skipped where they are not present) ----------------

@pytest.mark.parametrize("name, count", [("drone_tm", 93), ("field_tm", 71)])
def test_catalog_of_the_real_checkout(name, count):
    info = config.REPOS[name]
    if not Path(info["path"]).is_dir():
        pytest.skip(f"{name} checkout not present")
    routes = api_catalog.build_catalog(info["path"], [], info)
    assert len(routes) == count and all(r["registered"] for r in routes)
    assert all(not r["route_file"].startswith("src/backend/tests/") for r in routes)
    if name == "drone_tm":
        assert all(r["path"].startswith("/api/") for r in routes)


def _data(prefix, name):
    folder = evaluate.questions_file(name).parent if prefix == "questions" else concepts.DATA_DIR
    path = folder / f"{prefix}_{name}.json"
    if not path.is_file():
        pytest.skip(f"{path.name} not written yet")
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", NEW_REPOS)
def test_about_file(name):
    about = _data("about", name)
    assert about["repo"] == name and all(about.get(k) for k in ABOUT_KEYS), name
    assert len(about["highlights"]) == 6 and len(about["sample_questions"]) == 6 and 3 <= len(about["incidents"]) <= 4
    assert all(q["color"] in ("amber", "green", "blue", "violet", "teal", "pink") for q in about["sample_questions"])


@pytest.mark.parametrize("name", NEW_REPOS)
def test_benchmark_is_well_formed(name):
    data = _data("questions", name)
    root = Path(config.REPOS[name]["path"])
    assert data["repo"] == name and data["commit"] == config.REPOS[name]["commit"]
    assert 20 <= len(data["questions"]) <= 24
    for q in data["questions"]:
        assert q["category"] and q["question"].endswith("?") and q["relevant"]
        for path in q["relevant"]:
            assert path.startswith(("src/backend/", "docs/")) or path in ("README.md", "AGENTS.md"), path
            if root.is_dir():
                assert (root / path).is_file(), path


@pytest.mark.parametrize("name", NEW_REPOS)
def test_concepts_are_consistent(name):
    _data("concepts", name)
    root = Path(config.REPOS[name]["path"])
    concepts.forget()
    data = concepts.load_data(name)
    defs = concepts.definitions(name)
    assert 8 <= len(defs) <= 12
    nodes = concepts.index_by_id(defs)
    ids = list(nodes)
    assert len(ids) == len(set(ids)) and all(concepts.all_patterns(node) for node in nodes.values())
    briefings = data["briefings"]
    assert not [i for i in ids if i not in briefings], "concepts without a briefing"
    for cid, b in briefings.items():
        assert cid in ids and len(b["what"]) >= 20 and 3 <= len(b["how_it_works"]) <= 6 and len(b["start_here"]) == 3, cid
        assert all(c in ids and c != cid for c in b["connects_to"]), cid
        if root.is_dir():
            for item in b["start_here"]:
                assert _defined_at(root, item["file"], item["symbol"], item["start_line"]), (cid, item)
    if root.is_dir():
        backend = root / "src" / "backend"
        files = [p.relative_to(root).as_posix() for p in backend.rglob("*.py")
                 if "/migrations/" not in p.as_posix() and "/tests/" not in p.as_posix()]
        tops = [concepts.all_patterns(c) for c in defs]
        unassigned = [f for f in files if not any(concepts.matches(p, f) for p in tops)]
        assert len(unassigned) <= len(files) * 0.15, unassigned[:10]


@pytest.mark.parametrize("name", NEW_REPOS)
def test_scenarios_are_consistent(name):
    data = _data("scenarios", name)
    root = Path(config.REPOS[name]["path"])
    assert data["repo"] == name and data["commit"] == config.REPOS[name]["commit"]
    cards = scenarios.outline(data)
    assert 3 <= len(cards) <= 5 and len({c["id"] for c in cards}) == len(cards)
    routes = None
    if root.is_dir():
        routes = {scenarios.route_key(r["method"], r["path"]) for r in api_catalog.build_catalog(root, [], config.REPOS[name])}
    for s in data["scenarios"]:
        for v in s["versions"]:
            steps = v["steps"]
            assert 5 <= len(steps) <= 10, s["id"]
            verb, _, path = steps[0].get("route", "").partition(" ")
            assert steps[0]["layer"] == "entry" and verb in ("GET", "POST", "PUT", "PATCH", "DELETE"), s["id"]
            if routes is not None:
                assert scenarios.route_key(verb, path) in routes, (s["id"], steps[0]["route"])
            for step in steps:
                assert step["layer"] in scenarios.LAYERS, (s["id"], step["title"])
                assert step["file"].startswith("src/backend/") and step["what"] and step["symbol"], (s["id"], step["title"])
                if root.is_dir():
                    assert _defined_at(root, step["file"], step["symbol"], None), (s["id"], step["file"], step["symbol"])


def test_head_endpoints_get_an_example_request_and_a_curl_that_returns():
    # Drone TM declares two HEAD routes; the endpoint refused them with 422 until 2026-11-02
    import api_examples
    from fastapi.testclient import TestClient

    import app as app_module

    assert api_examples.curl_command("HEAD", "https://x/api/p", None, False).startswith("curl -I 'https://x/api/p'")
    reply = TestClient(app_module.app).get("/api/catalog/example", params={"method": "HEAD", "path": "/nowhere"})
    assert reply.status_code != 422


def test_dependency_map_resolves_imports_from_the_package_root(drone_checkout):
    import depgraph

    files = depgraph.read_checkout(drone_checkout, {"src/backend"}, ("python",))
    plain = depgraph.build(files)
    rooted = depgraph.build(files, "src/backend")

    main = "src/backend/app/main.py"
    assert not plain["uses"].get(main)                      # `from app.projects import ...` names no repo path
    assert "src/backend/app/projects/project_routes.py" in rooted["uses"][main]
    assert "src/backend/app/public_routes.py" in rooted["uses"][main]


MODELS = '''from enum import Enum
from typing import Annotated, Optional
from pydantic import BaseModel, Field


class Status(str, Enum):
    DRAFT = "draft"
    PUBLISHED = "published"


class Base(BaseModel):
    name: str
    priority: int = 2


class ProjectIn(Base):
    status: Status
    area: Optional[float] = None
    tags: list[str] = []
    contact: Annotated[
        str, Field(description="split over lines")
    ] = "x"
    model_config = {"extra": "forbid"}
'''

HANDLERS = '''from app.models import ProjectIn


@router.post("/projects")
async def create_project(project: ProjectIn, db=Depends(get_db)):
    pass


@post("/litestar")
async def create_litestar(data: Annotated[ProjectIn, Body()], current_user: dict) -> None:
    pass
'''


def test_example_body_comes_from_the_request_model(tmp_path):
    import api_examples

    write(tmp_path, "src/backend/app/models.py", MODELS)
    write(tmp_path, "src/backend/app/routes.py", HANDLERS)
    api_examples._MODELS.pop(str(tmp_path), None)
    for action, framework in (("create_project", "fastapi"), ("create_litestar", "litestar")):
        endpoint = {"method": "POST", "path": "/projects", "action": action, "route_file": "src/backend/app/routes.py",
                    "handler": {"file": "src/backend/app/routes.py", "start_line": 4}}

        example = api_examples.example_for(endpoint, tmp_path, framework)

        assert example["body_source"] == "model" and example["request_class"]["name"] == "ProjectIn", framework
        # an annotation over several lines is read up to its line break: a plain example value, no endless loop
        assert example["body"] == {"name": "string", "priority": 2, "status": "draft", "area": 1.0, "tags": ["string"],
                                   "contact": "string"}
        fields = {f["field"]: f for f in example["rules"]}
        assert fields["name"]["required"] and not fields["priority"]["required"]
        assert fields["status"]["allowed"] == ["draft", "published"]
