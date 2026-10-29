"""
Concept map: the Ushahidi code base explained concept by concept for a
developer who does not yet know its vocabulary (added 2026-10-27).

A concept ("Reports", "How reports come in", "Users, roles and permissions")
is defined here by its name, a one-line tagline and path patterns; it may
have sub-concepts. build_tree() joins every concept with the index's chunk
metadata (files, key classes and methods, index-time summaries, documentation
pages), so the map always reflects the indexed code. A briefing per concept
(plain-English "what it is", "how it works", "start here", related concepts,
ready-made questions) is written once by an LLM from those summaries
(tools/build_concepts.py -> data/concepts_<repo>.json) and served from that
file: no LLM call at request time.

Patterns are regular expressions over the chunk's repository path. A chunk
belongs to a concept when it matches the concept's own patterns or any of
its children's, so a parent is the union of its parts.
"""

import json
import re
import threading
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent / "data"

CONCEPTS = [
    {
        "id": "reports", "name": "Reports (posts)",
        "tagline": "A report is one piece of information from the field. Everything else exists to collect, check, organise and share reports.",
        "patterns": [r"/Usecase/Post/", r"/Entity/Post", r"Post(Controller|Policy|Repository|Resource|Request|Collection)\b", r"/V3/Http/Controllers/API/Posts/",
                     r"/Repository/Post/", r"/Actions/Post/", r"/Models/Post", r"/DTO/Post", r"/Contracts/Repository/Entity/Post"],
        "children": [
            {"id": "report-fields", "name": "Report fields and values",
             "tagline": "The answers inside a report: each survey field has a value of a certain type (text, number, date, location, media).",
             "patterns": [r"PostValue", r"/Models/PostValues/", r"/Repository/PostValue", r"/Actions/PostValue"]},
            {"id": "report-location", "name": "Map location of a report",
             "tagline": "How a report gets a point or shape on the map, and how the map tiles and GeoJSON are produced.",
             "patterns": [r"PostGeometry", r"PostPoint", r"Geometry", r"GeoJSON", r"/Tool/Tile\.php", r"BoundingBox", r"PostValue(Point|Geometry)"]},
            {"id": "report-locks", "name": "Locks and revisions",
             "tagline": "A report being edited is locked so two people do not overwrite each other; every change keeps a revision.",
             "patterns": [r"PostLock", r"Revision", r"/Posts/RevisionsController", r"/Posts/TranslationsController"]},
            {"id": "report-export", "name": "Exporting reports",
             "tagline": "Turning reports into CSV files and HXL humanitarian exports, in batches, in the background.",
             "patterns": [r"/Usecase/Export", r"/Usecase/CSV", r"ExportJob", r"ExportBatch", r"/Usecase/HXL", r"/Entity/HXL", r"/Entity/CSV",
                          r"CSV(Controller|Policy|Repository)", r"/API/CSV/", r"/API/Exports/", r"/API/HXL/", r"HXL(Controller|Policy|Repository)"]},
        ],
    },
    {
        "id": "surveys", "name": "Surveys (forms)",
        "tagline": "A survey is the questionnaire a report answers: its fields, the stages a report goes through, and who may fill it in.",
        "patterns": [r"/Usecase/Form", r"/Entity/Form", r"Survey", r"/API/Forms/", r"/Models/Form", r"/Repository/Form", r"/DTO/Form", r"/Actions/Form"],
        "children": [
            {"id": "survey-fields", "name": "Fields and stages",
             "tagline": "The questions (attributes) of a survey and the stages (sections) they are grouped into.",
             "patterns": [r"FormAttribute", r"FormStage", r"/Models/Attribute", r"/Models/Stage", r"/Forms/AttributesController", r"/Forms/StagesController",
                          r"/Repository/Attribute", r"/Repository/Stage"]},
            {"id": "survey-roles", "name": "Who may answer a survey",
             "tagline": "A survey can be limited to certain roles; this is where that is stored and checked.",
             "patterns": [r"FormRole", r"SurveyRole", r"/Forms/RolesController"]},
            {"id": "targeted-surveys", "name": "Targeted surveys (SMS conversations)",
             "tagline": "A survey sent question by question to a contact over SMS, with the state of each conversation.",
             "patterns": [r"TargetedSurvey", r"/Forms/ContactsController", r"FormContact"]},
        ],
    },
    {
        "id": "data-sources", "name": "How reports come in (data sources)",
        "tagline": "Reports arrive as SMS, email, tweets, WhatsApp messages or through the API; a data source turns each channel into messages, and messages into reports.",
        "patterns": [r"/DataSource/", r"/Addons/", r"DataProvider", r"DatasourceController", r"/Usecase/Message", r"/Entity/Message", r"Message(Controller|Policy|Repository|Resource)\b",
                     r"/API/MessagesController", r"/Entity/Contact", r"/Usecase/Contact", r"Contact(Controller|Policy|Repository|Resource)\b", r"/API/ContactsController", r"USSD", r"WhatsApp"],
        "children": [
            {"id": "sms", "name": "SMS gateways",
             "tagline": "Each SMS provider (SMSSync, Twilio, Nexmo, FrontlineSMS, Sislog, Infobip, Africa's Talking, HttpSMS) has a small adapter that receives and sends text messages.",
             "patterns": [r"/DataSource/(SMSSync|Twilio|Nexmo|FrontlineSMS|Sislog)/", r"/Addons/(HttpSMS|Infobip|AfricasTalking|Mteja)/", r"USSD"]},
            {"id": "email", "name": "Email",
             "tagline": "Reading reports from a mailbox and sending email replies.",
             "patterns": [r"/DataSource/Email/"]},
            {"id": "twitter", "name": "Twitter",
             "tagline": "Pulling tweets that match a search into the platform as messages.",
             "patterns": [r"/DataSource/Twitter/"]},
            {"id": "messages", "name": "Messages and contacts",
             "tagline": "The raw incoming and outgoing messages, the contacts (phone numbers, addresses) they belong to, and how a message becomes a report.",
             "patterns": [r"/Usecase/Message", r"/Entity/Message", r"Message(Controller|Policy|Repository|Resource)\b", r"/API/MessagesController",
                          r"/Entity/Contact", r"/Usecase/Contact", r"Contact(Controller|Policy|Repository|Resource)\b", r"/API/ContactsController", r"DataSourceStorage"]},
            {"id": "data-source-manager", "name": "The data source manager",
             "tagline": "The central registry that knows every channel, its settings, and which one handles a message.",
             "patterns": [r"/DataSource/DataSourceManager", r"/DataSource/DataSourceController", r"/DataSource/DataSourceServiceProvider", r"/DataSource/Contracts/",
                          r"/DataSource/Concerns/", r"/DataSource/Console/", r"DataProvider", r"DatasourceController"]},
        ],
    },
    {
        "id": "access", "name": "Users, roles and permissions",
        "tagline": "Who can see and change what: user accounts, roles such as admin or user, the permissions attached to roles, and the checks that enforce them.",
        "patterns": [r"/Policies/", r"/Tool/Authorizer", r"/Tool/Permissions", r"/Tool/Acl", r"/Entity/(User|Role|Permission|UserSetting)", r"/Usecase/User", r"/Usecase/Role",
                     r"Role(Controller|Policy|Repository|Resource)\b", r"User(Controller|Policy|Repository|Resource|Setting)", r"Permissions?(Controller|Policy|Repository)", r"/API/Users/",
                     r"/Authzn/", r"/Passport/", r"/Http/Controllers/Auth", r"Auth(Controller|enticator)", r"PasswordReset", r"RegisterController", r"Verif(y|ier)Controller", r"ApiKey", r"TokenGuard"],
        "children": [
            {"id": "users-roles", "name": "Users and roles",
             "tagline": "User accounts and the roles they hold; a role is a named bundle of permissions.",
             "patterns": [r"/Entity/(User|Role|UserSetting)", r"/Usecase/(User|Role)", r"Role(Controller|Policy|Repository|Resource)\b", r"User(Controller|Policy|Repository|Resource|Setting)", r"/API/Users/", r"RolesController"]},
            {"id": "permissions", "name": "Permission checks",
             "tagline": "The policies and authorizers that decide, for every action, whether this user may do it to this thing.",
             "patterns": [r"/Policies/", r"/Tool/Authorizer", r"/Tool/Permissions", r"/Tool/Acl", r"/Entity/Permission", r"Permissions?(Controller|Policy|Repository)"]},
            {"id": "login", "name": "Login, tokens and API keys",
             "tagline": "Signing in, OAuth tokens, password resets, registration and API keys for other programs.",
             "patterns": [r"/Passport/", r"/Http/Controllers/Auth", r"AuthController", r"Authenticator", r"PasswordReset", r"RegisterController", r"VerifyController", r"ApiKey", r"/Authzn/", r"TokenGuard"]},
        ],
    },
    {
        "id": "collections", "name": "Collections and saved searches",
        "tagline": "Hand-picked sets of reports (collections) and searches saved to re-run later; both can be shared.",
        "patterns": [r"/Usecase/Set", r"/Entity/(Set|SavedSearch|SetPost)", r"Collection(Controller|Policy|Repository|Resource)", r"SavedSearch", r"/API/Collections/", r"SetPost", r"/Models/Set", r"/Repository/Set"],
        "children": [],
    },
    {
        "id": "categories", "name": "Categories (tags)",
        "tagline": "Labels that organise reports, arranged as parents and children, and who may see each one.",
        "patterns": [r"/Entity/Tag", r"Tags?(Controller|Policy|Repository|Resource)\b", r"Category", r"/Usecase/Tag", r"/Models/Tag", r"/Repository/Tag"],
        "children": [],
    },
    {
        "id": "notifications", "name": "Notifications and webhooks",
        "tagline": "Telling people and other systems when something happens: email notifications for collections and surveys, and webhooks that call another server.",
        "patterns": [r"Notification", r"Webhook"],
        "children": [],
    },
    {
        "id": "media", "name": "Media uploads and map layers",
        "tagline": "Photos and files attached to reports, where they are stored (local disk, cloud), and extra map layers.",
        "patterns": [r"/Entity/Media", r"Media(Controller|Policy|Repository|Resource)", r"/Tool/Upload", r"FileData", r"/Addons/(Rackspace|FallbackStorage)/", r"/Entity/Layer", r"Layer(Controller|Policy|Repository|Resource)", r"/Tool/Uploader", r"/Usecase/Media"],
        "children": [],
    },
    {
        "id": "settings", "name": "Site settings and features",
        "tagline": "The deployment's configuration: site name, map defaults, feature switches, terms of service, languages, and hosting several sites in one installation.",
        "patterns": [r"/Entity/Config", r"/Usecase/Config", r"Config(Controller|Policy|Repository|Resource)", r"FeatureManager", r"/Multisite/", r"SiteManager", r"/Entity/Site",
                     r"/Entity/Tos", r"/Usecase/Tos", r"Tos(Controller|Policy|Repository)", r"CountryCode", r"LanguagesController"],
        "children": [
            {"id": "multisite", "name": "Several deployments in one installation",
             "tagline": "How one server hosts many Ushahidi sites, each with its own database.",
             "patterns": [r"/Multisite/", r"SiteManager", r"/Entity/Site"]},
        ],
    },
    {
        "id": "architecture", "name": "How the code is organised",
        "tagline": "The building blocks every feature is made of: use cases, entities and repositories, two API versions, commands and the bus, validation.",
        "patterns": [r"/Core/Usecase/(Create|Read|Update|Delete|Search|Options)Usecase", r"/Core/Usecase/Concerns/", r"/Core/Concerns/", r"/Core/(Basic|Dynamic|Static|Eloquent)Entity",
                     r"/Contracts/", r"/app/Bus/", r"BusServiceProvider", r"/V5/Http/Controllers/V5Controller", r"/V3/Http/Controllers/RESTController", r"/routes/", r"/Core/Exception/",
                     r"/Tool/(Data|OutputFormatter|ResourceFormatter|JsonTranscode)\.php", r"ValidationEngine", r"/V5/Common/", r"/V5/Traits/", r"/V5/Scopes/", r"/V5/Rules/", r"/V5/Providers/",
                     r"/V5/Helpers/", r"/V5/Events/", r"/V5/Listeners/", r"/V5/Requests/", r"/V5/RepositoryService", r"docs/development-and-code/", r"docs/tech-stack/", r"/V2/", r"/Modules/V3/README", r"/Modules/V5/README"],
        "children": [
            {"id": "usecases", "name": "Use cases: the core pattern",
             "tagline": "Every action (create, read, update, delete, search) is a use case class that checks permission, validates, runs, and formats the result.",
             "patterns": [r"/Core/Usecase/(Create|Read|Update|Delete|Search|Options)Usecase", r"/Core/Usecase/Concerns/", r"use-case-internals", r"/Core/Concerns/"]},
            {"id": "entities-repositories", "name": "Entities and repositories",
             "tagline": "An entity is one thing (a post, a user); a repository loads and saves entities, hiding the database.",
             "patterns": [r"/Core/(Basic|Dynamic|Static|Eloquent)Entity", r"/Contracts/Repository/", r"/Contracts/Entity", r"/V5/Repository/", r"/V5/RepositoryService", r"/V5/Models/", r"/V5/Entity/"]},
            {"id": "api-versions", "name": "Two API versions and routing",
             "tagline": "The older v3 API and the newer v5 API live side by side; routes map each web address to a controller.",
             "patterns": [r"/V3/Http/Controllers/RESTController", r"/V3/Http/Controllers/API/IndexController", r"/V5/Http/Controllers/V5Controller", r"/routes/", r"api-documentation", r"/V2/", r"/Modules/V3/README", r"/Modules/V5/README", r"/V5/Common/", r"/V5/Traits/"]},
            {"id": "commands-bus", "name": "Commands, queries and the bus",
             "tagline": "In the v5 code an action is a command or a query object sent on a bus to its handler.",
             "patterns": [r"/app/Bus/", r"BusServiceProvider", r"/V5/Actions/", r"/V5/Events/", r"/V5/Listeners/"]},
            {"id": "app-shell", "name": "The Laravel application shell",
             "tagline": "The framework plumbing around the features: HTTP middleware, background jobs, event listeners, console commands and service providers.",
             "patterns": [r"/app/Console/", r"/app/Http/Middleware/", r"/app/Jobs/", r"/app/Listeners/", r"/app/Providers/", r"/app/Exceptions/", r"/app/Http/Kernel",
                          r"/app/Http/Controllers/(Controller|IndexController|MigrateController)\.php", r"/app/Events/", r"/app/Mail/", r"/app/Notifications/", r"/app/Policies/", r"/app/Rules/", r"/app/Tools/", r"/bootstrap/", r"/config/"]},
            {"id": "validation", "name": "Validation and errors",
             "tagline": "How input is checked before anything is saved, and how errors are reported back.",
             "patterns": [r"ValidationEngine", r"/V5/Rules/", r"/V5/Requests/", r"/Core/Exception/", r"/V5/Exceptions/"]},
        ],
    },
]

CODE_TYPES = ("method", "function", "class", "file")

# Documentation sections join a top-level concept when their title holds one of these words
DOC_TERMS = {
    "reports": ("post", "report"), "surveys": ("survey", "form"), "data-sources": ("sms", "data source", "datasource", "message", "twitter", "email", "whatsapp"),
    "access": ("user", "role", "permission", "auth", "login", "token"), "collections": ("collection", "saved search"), "categories": ("categor", "tag"),
    "notifications": ("notification", "webhook"), "media": ("media", "upload", "layer"), "settings": ("config", "setting", "feature", "multisite", "deployment"),
    "architecture": ("architecture", "use case", "usecase", "repositor", "entity", "api", "schema", "table", "tier", "layer", "code"),
}

# Classes that make the best "start here" candidates come first
_PRIORITY = re.compile(r"Controller$|Usecase$|Policy$|Repository$|Handler$|Manager$")

MAX_CANDIDATES = 28
MAX_DOCS = 4

_BRIEFINGS = {}
_LOCK = threading.Lock()


def _compile(node):
    return [re.compile(p) for p in node.get("patterns", [])]


def all_patterns(node):
    """The node's own patterns plus every descendant's (a parent is the union of its parts)."""

    patterns = _compile(node)
    for child in node.get("children", []):
        patterns += all_patterns(child)
    return patterns


def matches(patterns, source):
    """Patterns see the path with a leading slash, so "/routes/" matches routes/api.php as well as src/x/routes/y.php."""

    path = "/" + str(source or "").lstrip("/")
    return any(p.search(path) for p in patterns)


def index_by_id(nodes=None, found=None):
    found = {} if found is None else found
    for node in CONCEPTS if nodes is None else nodes:
        found[node["id"]] = node
        index_by_id(node.get("children", []), found)
    return found


def pick_candidates(chunks):
    """
    Up to MAX_CANDIDATES (file, class::method, lines, summary) rows for a
    concept: the classes with the most indexed methods first, controllers /
    use cases / policies / repositories before helpers, at most 3 methods
    per class, summaries preferred. Module-level functions (a Python
    repository's route handlers) are grouped by their file and shown by
    their bare name.
    """

    by_class = {}
    for chunk in chunks:
        if chunk.get("type") not in ("method", "function") or not chunk.get("method"):
            continue
        by_class.setdefault(chunk.get("class") or f"@{chunk['source']}", []).append(chunk)
    ranked = sorted(by_class.items(), key=lambda item: (0 if _PRIORITY.search(item[0]) else 1, -len(item[1]), item[0]))
    rows = []
    for class_name, methods in ranked:
        methods = sorted(methods, key=lambda c: (0 if c.get("summary") else 1, c.get("start_line") or 0))
        for chunk in methods[:3]:
            rows.append({
                "file": chunk["source"], "symbol": chunk["method"] if class_name.startswith("@") else f"{class_name}::{chunk['method']}",
                "start_line": chunk.get("start_line"), "end_line": chunk.get("end_line"),
                "summary": chunk.get("summary") or "",
            })
            if len(rows) >= MAX_CANDIDATES:
                return rows
    return rows


def build_node(node, metadata, doc_terms=None):
    """One concept joined with the index: files, candidates, docs, children (recursively)."""

    own = all_patterns(node)
    chunks = [m for m in metadata if matches(own, m.get("source", ""))]
    code = [m for m in chunks if m.get("type") != "doc"]
    docs = {}
    terms = (DOC_TERMS if doc_terms is None else doc_terms).get(node["id"], ())
    for m in metadata:
        if m.get("type") != "doc" or m["source"] in docs:
            continue
        title = str(m.get("method") or "")
        if matches(own, m.get("source", "")) or (terms and any(t in title.lower() for t in terms)):
            docs[m["source"]] = {"file": m["source"], "title": title or m["source"].rsplit("/", 1)[-1], "summary": m.get("summary") or ""}
    return {
        "id": node["id"], "name": node["name"], "tagline": node["tagline"],
        "files": len({m["source"] for m in code}),
        "chunks": len(code),
        "candidates": pick_candidates(code),
        "docs": list(docs.values())[:MAX_DOCS],
        "children": [build_node(child, metadata, doc_terms) for child in node.get("children", [])],
    }


def build_tree(metadata, concepts=None, doc_terms=None):
    """The concept map (CONCEPTS, or another repository's definitions) joined with that repository's chunk metadata."""

    return [build_node(node, metadata, doc_terms) for node in (CONCEPTS if concepts is None else concepts)]


# ---- per-repository definitions -----------------------------------------------------------
# Ushahidi's concepts are the CONCEPTS constant above (the first map, 2026-10-27).
# Every other repository keeps its definitions in the same data file as its
# briefings: data/concepts_<repo>.json {"concepts": [...], "doc_terms": {...},
# "briefings": {...}}, hand-written (2026-10-29: the Tasking Manager).

_DATA = {}


def load_data(repo):
    """The whole data/concepts_<repo>.json ({} when there is none), read once per process."""

    with _LOCK:
        if repo not in _DATA:
            try:
                _DATA[repo] = json.loads(briefings_path(repo).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                _DATA[repo] = {}
        return _DATA[repo]


def definitions(repo):
    """The concept definitions of `repo`: CONCEPTS for Ushahidi, else the "concepts" of its data file ([] when it has none)."""

    if repo == "ushahidi":
        return CONCEPTS
    return list(load_data(repo).get("concepts") or [])


def doc_terms(repo):
    """{concept id: title words} that pull documentation pages into a concept: DOC_TERMS for Ushahidi, else the data file's."""

    if repo == "ushahidi":
        return DOC_TERMS
    return {k: tuple(v) for k, v in (load_data(repo).get("doc_terms") or {}).items()}


def find_node(tree, concept_id):
    for node in tree:
        if node["id"] == concept_id:
            return node
        found = find_node(node.get("children", []), concept_id)
        if found:
            return found
    return None


def outline(tree, briefings=None):
    """The tree without candidates and docs (what the tab loads first), with a has_briefing flag."""

    briefings = briefings or {}

    def strip(node):
        return {
            "id": node["id"], "name": node["name"], "tagline": node["tagline"], "files": node["files"], "chunks": node["chunks"],
            "has_briefing": node["id"] in briefings,
            "children": [strip(child) for child in node.get("children", [])],
        }

    return [strip(node) for node in tree]


# ---- briefings (written once by tools/build_concepts.py) ---------------------------

def briefings_path(repo):
    return DATA_DIR / f"concepts_{repo}.json"


def load_briefings(repo):
    with _LOCK:
        if repo not in _BRIEFINGS:
            try:
                data = json.loads(briefings_path(repo).read_text(encoding="utf-8"))
                _BRIEFINGS[repo] = data.get("briefings", {})
            except (OSError, ValueError):
                _BRIEFINGS[repo] = {}
        return _BRIEFINGS[repo]


def forget(repo=None):
    """Drop the cached data files (tests swap DATA_DIR; the server never needs this)."""

    with _LOCK:
        for cache in (_BRIEFINGS, _DATA):
            if repo is None:
                cache.clear()
            else:
                cache.pop(repo, None)


def validate_briefing(parsed, node, known_ids):
    """
    Keep only what the index can back: "start_here" entries must name a
    candidate file (symbol and lines are then taken from the candidate),
    "connects_to" only known concept ids other than this one, lists capped.
    Returns the cleaned briefing or None when the essentials are missing.
    """

    if not isinstance(parsed, dict):
        return None
    what = str(parsed.get("what") or "").strip()
    if len(what) < 20:
        return None
    by_file = {}
    for c in node.get("candidates", []):
        by_file.setdefault(c["file"], c)
    by_symbol = {c["symbol"]: c for c in node.get("candidates", [])}
    start_here = []
    for item in (parsed.get("start_here") or [])[:5]:
        if not isinstance(item, dict):
            continue
        candidate = by_symbol.get(str(item.get("symbol") or "")) or by_file.get(str(item.get("file") or ""))
        if candidate and candidate["file"] not in {s["file"] for s in start_here}:
            start_here.append({**candidate, "why": str(item.get("why") or "").strip()[:240]})
    connects = []
    for cid in (parsed.get("connects_to") or [])[:6]:
        cid = str(cid).strip()
        if cid in known_ids and cid != node["id"] and cid not in connects:
            connects.append(cid)
    how = [str(x).strip() for x in (parsed.get("how_it_works") or []) if str(x).strip()][:6]
    questions = [str(x).strip() for x in (parsed.get("questions") or []) if str(x).strip()][:4]
    return {"what": what[:900], "how_it_works": how, "start_here": start_here, "connects_to": connects, "questions": questions}


def candidates_text(node):
    lines = [f"- {c['symbol']} ({c['file']}:{c['start_line']}-{c['end_line']}): {c['summary'] or 'no summary'}" for c in node["candidates"]]
    for d in node.get("docs", []):
        lines.append(f"- DOC {d['title']} ({d['file']}): {d['summary'] or 'documentation page'}")
    return "\n".join(lines) if lines else "- (no indexed code matched this concept)"
