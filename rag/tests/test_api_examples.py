"""api_examples.py: form-request rules, Ushahidi's Behat tests as examples, generated bodies and cURL (fixture files only)."""

import json

import api_examples as ax

CONTROLLER = """<?php
namespace Ushahidi\\Modules\\V5\\Http\\Controllers;

use Illuminate\\Http\\Request;
use Ushahidi\\Modules\\V5\\Requests\\PostRequest;
use Ushahidi\\Modules\\V5\\Http\\Resources\\Post\\PostResource;

class PostController
{
    public function store(PostRequest $request)
    {
        return new PostResource($post, 201);
    }

    public function index(Request $request)
    {
    }
}
"""

REQUEST = """<?php
namespace Ushahidi\\Modules\\V5\\Requests;

use Illuminate\\Validation\\Rule;
use Ushahidi\\Modules\\V5\\Models\\Post\\PostStatus;

class PostRequest
{
    public function rules(Request $request)
    {
        if ($request->isMethod('post')) {
            return $this->storeRules();
        } elseif ($request->isMethod('put')) {
            return [
                'title' => 'filled|max:255',
            ];
        }
        return [];
    }

    public function storeRules(): array
    {
        return [
            'form_id' => 'required|sometimes|exists:forms,id',
            'type' => ['required', Rule::in(['report', 'update', 'revision'])],
            'title' => ['required', 'max:255'],   // a comment, ignored
            'slug' => ['nullable', 'min:2', Rule::unique('posts')->ignore($this->id)],
            'status' => ['filled', Rule::in(PostStatus::all())],
            'role' => ['string', 'unique:sets,name,' . $request->route('id')],
            'post_content.*.fields' => [function ($attribute, $value, $fail) { return true; }, new StandardText],
        ];
    }
}
"""

STATUS = """<?php
namespace Ushahidi\\Modules\\V5\\Models\\Post;

class PostStatus
{
    const DRAFT = 'draft';
    const PUBLISHED = 'published';
    const ARCHIVED = 'archived';

    public static function all()
    {
        return [PostStatus::ARCHIVED, PostStatus::DRAFT, self::PUBLISHED];
    }
}
"""

FEATURE = '''@post
Feature: Posts
  Scenario: Creating a new Post
    Given that I want to make a new "Post"
    And that the oauth token is "testadminuser"
    And that the api_url is "api/v5"
    And that the request "data" is:
      """
      {"title": "A title", "type": "report", "form_id": 1}
      """
    When I request "/posts"
    Then the guzzle status code should be 201
    And the response has a "result.id" property

  Scenario: An anonymous user cannot create a post
    Given that I want to make a new "Post"
    And that the oauth token is "testanon"
    And that the api_url is "api/v5"
    And that the request "data" is:
      """
      {"title": "x"}
      """
    When I request "/posts"
    Then the guzzle status code should be 403

  Scenario: Updating a post
    Given that I want to update a "Post"
    And that the api_url is "api/v5"
    And that its "id" is "12"
    And that the request "data" is:
      """
      {"title": "New"}
      """
    When I request "/posts"
    Then the guzzle status code should be 200

  Scenario: The v3 list
    Given that I want to get all "Posts"
    When I request "/posts"
    Then the guzzle status code should be 200
'''


def checkout(tmp_path):
    files = {
        "src/Ushahidi/Modules/V5/Http/Controllers/PostController.php": CONTROLLER,
        "src/Ushahidi/Modules/V5/Requests/PostRequest.php": REQUEST,
        "src/Ushahidi/Modules/V5/Models/Post/PostStatus.php": STATUS,
        "src/Ushahidi/Modules/V5/Http/Resources/Post/PostResource.php": "<?php\nclass PostResource {}\n",
        "tests/Integration/v5/posts.v5.feature": FEATURE,
    }
    for path, text in files.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text)
    ax._FEATURES.clear()
    return tmp_path


def endpoint(method, path, action, middleware=()):
    return {"method": method, "path": path, "controller": "PostController", "action": action, "version": "v5", "middleware": list(middleware),
            "handler": {"file": "src/Ushahidi/Modules/V5/Http/Controllers/PostController.php", "start_line": 10, "end_line": 13}}


def test_the_form_request_is_found_from_the_handler_signature(tmp_path):
    root = checkout(tmp_path)
    handler = endpoint("POST", "/v5/posts", "store")["handler"]
    assert ax.request_class(root, handler, "store") == {"name": "PostRequest", "qualified": "Ushahidi\\Modules\\V5\\Requests\\PostRequest",
                                                         "file": "src/Ushahidi/Modules/V5/Requests/PostRequest.php"}
    assert ax.request_class(root, handler, "index") is None   # Illuminate's Request is not a form request
    assert ax.resource_class(root, handler, "store") == {"name": "PostResource", "file": "src/Ushahidi/Modules/V5/Http/Resources/Post/PostResource.php"}


def test_rules_follow_the_verb_branch_and_resolve_constants(tmp_path):
    root = checkout(tmp_path)
    literal, method, _ = ax.rules_array(REQUEST, "POST")
    assert method == "storeRules"
    fields = {f["field"]: f for f in ax.parse_rules(literal, root, REQUEST)}
    assert fields["type"]["allowed"] == ["report", "update", "revision"] and fields["type"]["required"]
    assert fields["form_id"]["required"] is False                       # required|sometimes: only when sent
    assert fields["status"]["allowed"] == ["archived", "draft", "published"]
    assert fields["slug"]["rules"] == ["nullable", "min:2", "unique:posts"]
    assert fields["role"]["rules"] == ["string", "unique:sets,name"]    # the concatenated route id is dropped
    assert fields["post_content.*.fields"]["custom"] == ["custom check (closure)", "StandardText"]
    put, method, _ = ax.rules_array(REQUEST, "PUT")
    assert method == "rules" and [f["field"] for f in ax.parse_rules(put, root, REQUEST)] == ["title"]
    assert ax.rules_array(REQUEST, "DELETE") is None


def test_behat_scenarios_are_matched_like_the_test_runner_builds_urls(tmp_path):
    root = checkout(tmp_path)
    scenarios = ax.feature_scenarios(root)
    assert [(s["verb"], s.get("status")) for s in scenarios] == [("POST", 201), ("POST", 403), ("PUT", 200), ("GET", 200)]
    assert ax.scenario_url(scenarios[2]) == ("v5", "/posts/12") and ax.scenario_url(scenarios[3]) == ("v3", "/posts")
    assert [s["scenario"] for s in ax.scenarios_for(endpoint("PUT", "/v5/posts/{id}", "update"), scenarios)] == ["Updating a post"]
    assert len(ax.scenarios_for(endpoint("POST", "/v5/posts", "store"), scenarios)) == 2
    assert ax.scenarios_for(endpoint("GET", "/v5/posts", "index"), scenarios) == []   # the v3 scenario is another API


def test_example_prefers_a_real_test_body_and_lists_the_outcomes(tmp_path):
    root = checkout(tmp_path)
    out = ax.example_for(endpoint("POST", "/v5/posts", "store"), root)
    assert out["body_source"] == "test" and out["body"] == {"title": "A title", "type": "report", "form_id": 1}
    assert out["test_example"]["as"] == "admin" and out["test_example"]["checks"] == ["result.id"]
    assert [(o["status"], o["as"]) for o in out["outcomes"]] == [(201, "admin"), (403, "anonymous")]
    assert out["url"] == "https://your-deployment.example/api/v5/posts" and out["needs_login"] is False
    assert "Authorization" not in out["curl"] and '"title": "A title"' in out["curl"]


def test_without_a_test_the_body_is_generated_from_the_rules(tmp_path):
    root = checkout(tmp_path)
    (tmp_path / "tests/Integration/v5/posts.v5.feature").unlink()
    ax._FEATURES.clear()
    out = ax.example_for(endpoint("POST", "/v5/posts", "store", ["auth:api"]), root)
    assert out["body_source"] == "rules" and out["body"] == {"type": "report", "title": "Flooded road near the central market"}
    assert out["test_example"] is None and out["outcomes"] == [] and "Bearer YOUR_ACCESS_TOKEN" in out["curl"]


def test_curl_escapes_single_quotes_for_the_shell():
    command = ax.curl_command("PUT", "https://x/api/v5/posts/1", {"title": "Amina's report"}, True)
    assert "Amina'\\''s report" in command and command.startswith("curl -X PUT 'https://x/api/v5/posts/1'")
    assert json.loads(ax.curl_command("POST", "u", {"a": 1}, False).split("-d '", 1)[1].rstrip("'")) == {"a": 1}


def test_sample_values_follow_rules_then_names():
    assert ax.sample_value("status", ["in:archived,draft"], ["archived", "draft"]) == "draft"
    assert ax.sample_value("form_id", ["exists:forms,id"], None) == 1
    assert ax.sample_value("author_email", ["email"], None) == "volunteer@example.org"
    assert ax.sample_value("tags", ["array"], None) == [] and ax.sample_value("x", ["boolean"], None) is True
