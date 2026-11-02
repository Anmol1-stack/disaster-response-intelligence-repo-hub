"""
Question-type routing ("query intent") for the Ask pipeline.

A rule-based classifier (no LLM call, so it costs nothing and never adds
latency) puts every question into one of five types, and the type changes
two things downstream:

1. Retrieval: types with a home in the code base give chunks from that
   home a small hybrid-score bonus (INTENT_BONUS), before the LLM
   reranker sees the candidates. Permission questions favour policy /
   authorizer / role classes, API questions favour route files and
   controllers. The patterns follow Laravel and Ushahidi naming
   conventions, not the benchmark questions.
2. The answer: the answer prompt (answer@v4) receives the type and an
   instruction for the shape of the answer - file locations first for
   "locate", numbered steps and a sequence for "flow", who may do what
   for "permission", endpoint -> controller -> method for "api".

Order matters: the first type whose rule matches wins (a domain type such
as "permission" beats the generic "locate" in "where is the role checked?").
"""

import re

# Same order of magnitude as the identifier terms of retrieval.WEIGHTS
# (exact identifier 0.10): a nudge among close candidates, never enough to
# lift an unrelated file over a strong match. Fixed before measuring.
INTENT_BONUS = 0.05

INTENTS = {
    "api": {
        "label": "API & routes",
        "description": "Which endpoint, route or controller handles a request",
        "instruction": "Lead with the endpoints involved: HTTP method and path -> controller class -> method, "
                       "each with its SOURCE. Then explain the request handling briefly.",
        "question": re.compile(r"\b(api|apis|endpoints?|routes?|routing|urls?|uris?|http|rest|restful)\b"
                               r"|/api/|\b(get|put|patch|delete|post)\s+/", re.IGNORECASE),
        "chunk": re.compile(r"(^|/)routes/|Controller\b|Controller\.php$|(^|/)backend/api/|routes\.py$"),   # *_routes.py too
    },
    "permission": {
        "label": "Permissions",
        "description": "Who may do what, and where that is checked",
        "instruction": "Answer who may do what: name the roles or permissions, the class and method that enforce the "
                       "rule, and what happens when the check fails, each with its SOURCE.",
        "question": re.compile(r"\b(permissions?|authori[sz]\w*|unauthori[sz]\w*|roles?|allowed|allows?|access|"
                               r"polic(y|ies)|privileges?|forbidden|admins?|administrators?|acl|who can|"
                               r"can a user|logged[- ]in)\b", re.IGNORECASE),
        "chunk": re.compile(r"Polic(y|ies)|Authori[sz]|Permission|Role|Acl|Guard|Gate\b|authentication|permission"),
    },
    "flow": {
        "label": "Trace a flow",
        "description": "What happens step by step",
        "instruction": "Answer as numbered steps in the order they happen, naming the class and method of each step "
                       "with its SOURCE. Make the diagram a flowchart of those steps in that order.",
        "question": re.compile(r"\b(what happens|happens (when|after|if|before)|flows?|step[- ]by[- ]step|steps|"
                               r"sequence|life ?cycle|pipeline|trace|goes through|end[- ]to[- ]end|journey)\b",
                               re.IGNORECASE),
        "chunk": None,
    },
    "locate": {
        "label": "Find code",
        "description": "Where something is defined, implemented or called",
        "instruction": "Lead with the exact locations: file, class and method with their SOURCE numbers. "
                       "Keep the explanation short.",
        "question": re.compile(r"^\s*(where|which|find|locate|in which)\b|\bwhere (is|are|does|do)\b|"
                               r"\bshow me the code\b|\b(defined|declared|implemented|implements?|implementations?|located)\b",
                               re.IGNORECASE),
        "chunk": None,
    },
    "explain": {
        "label": "Explain",
        "description": "How something works",
        "instruction": "Explain how it works, from the purpose to the important details, with SOURCE citations.",
        "question": None,
        "chunk": None,
    },
}

ORDER = ("permission", "api", "flow", "locate", "explain")


def detect_intent(question):
    """
    {"intent", "label", "description", "matched"} for one question.
    "matched" is the phrase that decided it ("" for the default type).
    """

    text = str(question or "")

    for name in ORDER:

        rule = INTENTS[name]["question"]

        match = rule.search(text) if rule is not None else None

        if match or rule is None:

            return {
                "intent": name,
                "label": INTENTS[name]["label"],
                "description": INTENTS[name]["description"],
                "matched": match.group(0).strip() if match else "",
            }

    return {"intent": "explain", "label": INTENTS["explain"]["label"], "description": INTENTS["explain"]["description"], "matched": ""}


def normalize_intent(name):
    """A known intent name, or None (unknown / empty)."""

    name = str(name or "").strip().lower()

    return name if name in INTENTS else None


def chunk_matches(intent, result):
    """True when the chunk lives where questions of this type are answered."""

    rule = (INTENTS.get(intent) or {}).get("chunk")

    if rule is None:

        return False

    text = " ".join(str(result.get(key) or "") for key in ("source", "class", "filename"))

    return bool(rule.search(text))


def intent_bonus(intent, result):
    """The hybrid-score bonus of one chunk for this question type."""

    return INTENT_BONUS if chunk_matches(intent, result) else 0.0


def answer_fields(intent):
    """Fields for the answer@v4 template."""

    entry = INTENTS.get(intent) or INTENTS["explain"]

    return {"intent_label": entry["label"], "intent_instruction": entry["instruction"]}
