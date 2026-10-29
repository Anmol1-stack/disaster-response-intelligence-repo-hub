# The new features of the hub, explained simply

Written for: the project team, to understand and demo the features added on
2026-10-25 and 2026-10-27. No technical background needed. Every statement
below was checked against the code.

The hub is a website where a volunteer developer types a question about the
Ushahidi crisis-mapping code ("Where is an incoming SMS report parsed?") and
gets the exact files and an explanation. The features below were added on top
of that. The sidebar now reads: Ask, Investigate, Code Search, API Catalog,
Concept Map, Test Dataset, History.

## Two labels that explain how the hub treated your question

They appear at the start of the row of small chips at the top of every answer
in Ask.

### 1. The question-type label

**What you see:** one of *Find code*, *Trace a flow*, *Permissions*,
*API & routes* or *Explain*, each with a small icon. Hover over it to see which
word in your question decided it and what it changed.

**What it does:** before searching, the hub sorts your question like a
librarian sorting a request, using simple word rules:

| If the question says something like | The hub treats it as |
| --- | --- |
| "who can", "permission", "role", "unauthorized" | Permissions |
| "endpoint", "route", "API", "URL" | API & routes |
| "what happens when", "steps", "flow" | Trace a flow |
| "where is", "which file", "defined", "implemented" | Find code |
| anything else | Explain |

**Why it helps:**

- **Search:** for *Permissions* questions the hub looks a little harder in the
  files that check permissions; for *API & routes* questions, in the route and
  controller files. The other types search normally.
- **Answer shape**, for all five types: *Find code* lists the exact files,
  classes and methods first; *Trace a flow* gives numbered steps and a
  flowchart; *Permissions* says who may do what and where it is checked;
  *API & routes* leads with address → controller → method; *Explain* goes from
  the purpose to the details. (Only the online Groq models follow this; the
  small offline backup model ignores it.)

### 2. The evidence label, and "Not enough evidence"

**What you see:** *Strong evidence*, *Moderate evidence*, *Weak evidence* or
*Not enough evidence*. Hovering lists the reasons: the best matching file, its
score and, after an answer, whether the citations checked out.

**What it does:** it works like a confidence meter. The hub measures how well
the best piece of code it found matches your question. If the match is very
poor, it refuses to guess: it shows a *Not enough evidence* card ("so no model
was asked") with three tips, lists the nearest code under *Closest code (not a
confident match)*, and makes no call to the AI language model, so no Groq
tokens are used. (The hub's own search still runs: that is how it finds the
closest code.)

The label is checked again after the AI answers: *Strong* needs every citation
in the answer to point at code the AI was given, and an answer that says it
"could not determine" something drops to *Weak*.

A follow-up that refers back to the previous question ("where is it
validated?") is never refused; it is answered with *Weak evidence* at worst.

**What happens then (since 2026-10-27):** the hub asks the AI one short
question: is this still about the project, the Ushahidi platform or software
in general? If yes, for example "What repository are we working on?" or "What
is OAuth?", the AI answers from its general knowledge, under a clear label
*General answer, not from the code*, with the nearest code listed below for
reference. If no, for example "Who is the Prime Minister of India?", the hub
shows *Out of scope* and does not answer. Either way the answer never
pretends to come from the repository.

## In the chip row of an answer

### 3. Thumbs up / thumbs down

At the right end of the chip row at the top of each AI answer (after *Copy*)
are two small thumb icons. Click one: it changes to *Thanks, recorded
(helpful)* or *(not helpful)*, and the rating is stored on the server. One
rating per answer.

### 4. The "cached" label

If a question is asked again exactly (same words; capital letters and spaces
do not matter, same AI model), the hub shows the earlier answer instantly and
marks it *cached*: no new AI call, no tokens. Conditions worth knowing for a
demo:

- Only the **first question of a chat** can come from the cache. Later
  questions in the same chat carry the conversation with them and are always
  answered fresh. So to show the cache, click *New chat* and ask the same
  question again.
- The cache keeps answers for 6 hours and is emptied when the server restarts.

### 5. "Matching endpoints"

When a question counts as *API & routes* and some endpoint shares a word with
it, the answer starts with a card listing up to 8 matching web addresses, each
with *Handler code* and *Route* links.

## On the result cards in Ask

These appear on the cards in Ask's *Repository Evidence* list (and on the
"closest code" cards of a refused question).

### 6. The one-line summary

At the bottom of each card's header (above the code) there is one plain
sentence saying what that code does, marked with a small sparkle. An open AI
model (Qwen2.5-Coder-3B) wrote these sentences once, in advance, for 5,687 of
the 5,697 pieces of Ushahidi code, on Kaggle's free GPUs. Hovering says it was
machine-written and not reviewed by a person. The same sentences also make the
search smarter (see "Behind the scenes").

### 7. The Impact button: "what breaks if I change this?"

**Where:** open a card; under the code, next to *Explain*, *Suggest refactor*
and *Why this result*, is *Impact*.

**What it shows** (no AI involved, instant):

- **Risk:** *low risk*, *medium risk* or *high risk*, with the reasons in plain
  words. It is a rule of thumb from the counts below, not a guarantee.
- **Callers:** other code that uses this code, marked *certain* or *likely*,
  plus a count of *possible* callers that only share the method's name.
- **API endpoints reaching it:** which web addresses end up running it.
- **Tests:** test files that mention the class by name, or test scenarios that
  call one of its web addresses. This is a text match: the hub does not run
  the tests or measure how much they cover.
- **File history:** how many times the file changed, its first and last change,
  who changed it last, the top contributors, and the three most recent changes
  with links.

**Why it helps:** during a crisis people make rushed changes. This shows,
before you edit, how many other places depend on the code and whether any test
touches it.

## New tabs in the sidebar

### 7b. Investigate: a team of AI agents on an incident

Describe a problem in plain words, for example "SMS reports from Twilio are
arriving with an empty message text", and click *Investigate*. Four AI agents
then work like a small team, one after another, each using the hub's own
tools:

- the **Finder** searches the code and the API catalog for where that data
  enters the system;
- the **Tracer** follows the code path from there, using the same impact
  analysis as the Impact button;
- the **Checker** looks up which tests cover the suspicious steps and what
  changed in those files recently;
- the **Writer** turns the findings into a short incident report with fixed
  headings: likely cause, where the data enters, the path it takes, tests that
  should catch it, recent changes, and what to check first.

Under the report you get the evidence cards the trace found, the matching
endpoints, and a collapsible section showing what each agent found. A run
takes about three minutes and at most 13 AI calls; after each run the page
shows the exact number of AI calls and tokens it used.

Switch *AI agents* off and the same evidence is gathered in a second by rules
alone, with a templated report; this is also what you get automatically when
the AI is unavailable. Built with CrewAI; the agents run through the hub's
own key chain and limits.

### 7c. Scenarios: follow a report through the code

Four ready-made stories, no typing and no class names needed: *a citizen
texts about a flash flood*, *a volunteer submits a report from the app*, *a
partner agency imports a spreadsheet of reports*, *a coordinator publishes a
checked report and partners are told*. Each is a row of numbered steps,
coloured by what happens there (request arrives, checks, logic, saved, side
effects, reply). A step says in plain words what the code does, opens the
exact lines on GitHub, shows the route and its login rules for an entry step,
and shows example data at that point. **Play the story** moves on every six
seconds; the arrow keys work too. Each step has **Impact**, **Connections**
and **Ask about it** buttons.

The web report has a **Compare** view: the same job done by the older V3 API
and today's V5 API, layer by layer, with how often each path still changes in
the git history. (The "V2" folder in the code is not an older API: it only
imports data from old Ushahidi v2 sites.)

The stories were written by hand from the code at the pinned commit; a test
checks that every step's method still exists, and every step is found in the
index (33 of 33, `reports/feature-coverage-2026-10-28.md`). No AI call.

### 8. API Catalog

A phone book of the Ushahidi server: all 215 web addresses (endpoints) it
answers, read straight from its route files. The sidebar badge shows 215 once
the tab has been opened.

Each row shows the kind of request (GET, POST, PUT, PATCH, DELETE), the
address, the code that handles it as *Controller::method* (with a grey
*inherited from …* note when the method lives in a parent class), and small
chips for its rules; a lock means a login is needed. Buttons:

- *Handler code*: opens the exact code on GitHub.
- *Route*: opens the line where the address is declared.
- *Explain*: asks the AI what the handler does; the explanation appears in the
  row (this uses Groq tokens).
- *Ask about it*: switches to Ask and types a ready-made question for you
  ("What does GET /v5/posts do, and who is allowed to call it?").

A filter box and two drop-downs (*All versions* / v5 / v3, *All methods* /
GET / POST …) narrow the list. Chips at the top count what is shown, how many
need a login, the route files read and how many are linked to code.

### 8b. Example request (in the API Catalog)

Every endpoint row has an **Example request** button. It answers "what do I
send, and what comes back?" without installing Ushahidi, and makes no AI
call. Four tabs:

- **Request:** a real request body copied from Ushahidi's own tests (the
  Behat `.feature` files), with a link to the test, who sent it and the
  status it expects. When no test sends a body, one is made from the
  validation rules (required fields only, example values) and labelled so.
- **cURL:** a ready command with the full URL, a token header when the route
  needs a login, and the body.
- **Rules:** the fields the endpoint's validation class (a Laravel form
  request such as `PostRequest`) checks, in plain words: required or not,
  "at most 255", "one of: draft, published, archived".
- **What comes back:** the class that builds the JSON reply and the status
  codes Ushahidi's tests expect (for `POST /v5/posts`: 201, 403, 422).

The reply JSON itself is not predicted: the code builds it at run time from
the saved record. Coverage at the pinned commit is in
`reports/feature-coverage-2026-10-28.md` (for example, 133 of the 215
endpoints have a passing test to copy from).

### 9. Concept Map

For someone who does not know the code's vocabulary yet. The tab opens with
10 concepts already listed, in plain words: *Reports (posts)*, *Surveys
(forms)*, *How reports come in (data sources)*, *Users, roles and
permissions*, *Collections and saved searches*, *Categories (tags)*,
*Notifications and webhooks*, *Media uploads and map layers*, *Site settings
and features*, and *How the code is organised*. Each has its own colour.

Click a concept and it opens into a briefing:

- **What it is:** two to four plain sentences.
- **How it works:** a few short bullets naming the main classes.
- **Start reading here:** two to four pieces of code with a one-line reason,
  a *Code* link to GitHub and an *Explain* button (that one uses the AI).
- **Learn next:** chips that open related concepts.
- **Ask the hub:** ready-made questions; one click puts the question into Ask.
- **Documentation:** links to the project's own documentation pages.
- **Sub-concepts:** for example *Reports* contains *Report fields and
  values*, *Map location of a report*, *Locks and revisions* and *Exporting
  reports*. Each sub-concept opens the same way. There are 21 sub-concepts.

The briefings were written once by the AI from the one-line code summaries
and saved on the server, so browsing the map makes no AI call. The concepts
themselves come from the code's folder and class names, joined with the
index, so the file counts are real. A filter box narrows the list.

### 9b. Concept Map: Connections

The Concept Map has two views. **Explanations** is the list above.
**Connections** draws how the code depends on itself, in three levels, so the
picture never becomes an unreadable ball of 1,400 files:

1. **All concepts:** one circle per concept, sized by its files; a line means
   code in one refers to code in the other (thicker = more references).
2. **One concept:** click a circle to see its 24 most connected classes, left
   to right in the order a request meets them (entry, checks, logic, data).
3. **One file:** click a class, or type a name in the search box, to see what
   uses it (left) and what it uses (right). The side panel answers "what
   breaks if I change this file?": a rule-of-thumb risk with its reasons, how
   many files depend on it directly and within two steps, by role, the API
   endpoints that lead to it, and the background work (listeners, jobs,
   console commands) in reach.

Small tags such as V3, V5, Core or Contract tell same-named classes apart.
The links come from the PHP source: imports, fully qualified names, classes
of the same namespace and the V3 container's wiring
(`service('repository.post')`). The Impact button on a code card stays the
place for one method's callers.

## Behind the scenes

- **A smarter search model.** The search model was retrained (fine-tuned) on
  11,383 practice questions that an AI wrote about the Ushahidi code, and it
  now reads each piece of code together with its one-line summary. On the 33
  test questions the correct file now comes first 66.7% of the time, up from
  51.5%. It is not a button, but it changes what every tab shows.
- **A fix for "search results only".** Some questions failed because each AI
  request reserved more reply space than Groq's free tier allows per minute.
  Every request now asks for a reply size that fits.
- **Flexible answers (2026-10-28).** The prompt chip on answers now reads
  *answer@v5*. A question no longer has to name a class or method: questions
  about the project, the platform or a concept ("What is OAuth?", "What
  repository are we working on?") are answered, using the code where it helps
  and general knowledge for the rest. Statements about the code still come
  only from the retrieved code, with citations. The AI is told to label
  general knowledge as *General background (not from the code)*; in the live
  check it did so in the technical part but not always in the simple
  summary.

## Hidden since 2026-10-29: Investigate, Scenarios, Concept Map explanations

On Anmol's request the page no longer shows the *Investigate* tab, the
*Scenarios* tab or the *Explanations* view of the Concept Map; the Concept
Map opens straight on *Connections*. Nothing was removed: the code, the API
endpoints (`/api/investigate`, `/api/scenarios`, `/api/concepts`), the tests
and the measurements above are unchanged, and the server setting
`UI_HIDDEN_FEATURES` (default `investigate,scenarios,concept-explanations`;
empty = show everything) brings them back without a rebuild.

## Built but switched off: a second code base (2026-10-29)

The hub now indexes a second disaster-response code base next to Ushahidi:
the **HOT Tasking Manager**, the tool volunteers use to split a disaster area
into OpenStreetMap mapping tasks and coordinate mapping and validation
(Python/FastAPI backend, 198 API endpoints, 1,872 indexed pieces). Everything
works for it through the API and the command line (`?repo=tasking_manager`):
Ask, Code Search, the API Catalog with example requests read from the
handlers' documentation blocks, the Concept Map and its Connections view,
Scenarios, Impact, Investigate, and its own 24-question benchmark.

On the page it is **hidden for now**: the sidebar has a "Code base" picker
that only appears when the server is started with `UI_REPO_PICKER=1`. Until
then the page is Ushahidi-only, exactly as before. With the picker on, the
choice is remembered in the browser and the Ask cards, the incident examples,
the Repository tab, the Test Dataset tab and every search follow the picked
code base (the "about" text comes from `data/about_<repo>.json`). This is
Anmol's decision of 2026-10-29: build it fully, show it later.

## Removed to keep the screen simple

- On the home screen: the badge above the title, the description, the
  repository chips and the four number tiles.
- The repository drop-downs and the sidebar's *Repositories* row: the hub now
  always searches the Ushahidi code, and *Index* shows its 5,697 pieces.
- The *Local index* column of Code Search (2026-10-27): that search still
  powers Ask, but on screen it duplicated Ask's evidence list. Code Search is
  now Sourcegraph only: exact names, symbols and paths, pinned to the indexed
  commit.
- The *Learning Path* tab (2026-10-27), replaced by the Concept Map, which
  explains instead of only listing files.
- The *Insights* tab, the sidebar status box (index size, model, vector
  store, commit, last answer) and the keyboard hints under the Ask bar
  (2026-10-27). The server still records questions and ratings; they are
  just not shown on the page.
