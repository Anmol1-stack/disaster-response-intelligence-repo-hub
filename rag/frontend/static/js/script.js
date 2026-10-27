// Disaster Response Intelligence Repo Hub — frontend
// Talks to:  POST /api/ask   GET /api/search   GET /api/sourcegraph
//            POST /api/explain   POST /api/refactor   GET /api/stats

const USHAHIDI_REPO = 'https://github.com/ushahidi/platform';
const THEME_KEY = 'drih-theme';
const SOURCEGRAPH_KEY = 'drih-sourcegraph';      // 'off' = do not call sourcegraph.com
const ACCESS_TOKEN_KEY = 'drih-access-token';    // the server's HUB_ACCESS_TOKEN, once the user gave it
const TOKEN_HEADER = 'X-Hub-Token';
const DEFAULT_RERANK_TOP_K = 25;                 // config.RERANK_TOP_K, overridden by /api/stats
const HISTORY_TURNS = 6;                         // turns sent with a follow-up (generator.HISTORY_TURNS)
const HISTORY_TURN_CHARS = 2000;                 // per-turn limit accepted by /api/ask
const ANSWER_CONTEXT_K = 3;                      // sources a Groq answer sees (rag_api.ANSWER_CONTEXT_K); each source's in_prompt says it exactly

// Hybrid score weights (retrieval.WEIGHTS); /api/stats carries the live values
const DEFAULT_WEIGHTS = { exact_identifier: 0.10, identifier: 0.03, code: 0.01, structural: 0.01, implementation: 0.02 };

// "Why this result" bar scales: the amount that fills a term's bar. Each
// term is drawn on its own scale (retrieval.score_candidate): similarity is
// 0..1, up to 3 names (file, class, method) can be spelled out, the word
// terms count matching question words (full bar at 5), implementation is
// 0 or 1. So a +0.01 bonus stays visible next to a 0.7 similarity, and a
// hybrid score above 1.0 needs no special case.
const WHY_SCALE = { similarity: 1, names: 3, words: 5, implementation: 1 };

// highlight.js language per file extension (anything else is PHP)
const LANGUAGES = { py: 'python', md: 'markdown', js: 'javascript', json: 'json', php: 'php', yml: 'yaml', yaml: 'yaml', sh: 'bash' };

let appStats = null;

// The current chat as [{role, content}], newest last. Kept in memory (the
// History tab's localStorage list is a log, not the conversation) and sent
// with every question so the model can resolve "it" / "that".
let chatTurns = [];

// Every rendered chunk (evidence, search hit, Sourcegraph match) by key, so
// buttons carry a data-key instead of JSON in an onclick attribute.
const chunkRegistry = new Map();
let chunkCounter = 0;

// explain / refactor replies per chunk + model, so re-opening is free
const toolCache = new Map();

// ------------------------------------------------------------
// Helpers
// ------------------------------------------------------------
const $ = (id) => document.getElementById(id);

function escapeHtml(text) {
    return String(text ?? '')
        .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

// Render LLM markdown and strip anything dangerous (scripts, handlers)
function renderMarkdown(text) {
    const html = window.marked ? marked.parse(String(text ?? '')) : escapeHtml(text);
    // Model output: no style attributes (an answer could draw a full-screen overlay;
    // the CSP allows inline styles) and no form controls
    return window.DOMPurify
        ? DOMPurify.sanitize(html, { FORBID_ATTR: ['style'], FORBID_TAGS: ['form', 'input', 'button', 'textarea', 'select'] })
        : escapeHtml(text);
}

// Syntax-highlight every <pre><code> inside `root`. highlight.js only adds
// <span> tags to already-escaped text, so it is safe on sanitized HTML.
function highlightCode(root) {
    if (!window.hljs) return;
    root.querySelectorAll('pre code').forEach(el => {
        if (el.dataset.highlighted) return;
        try { hljs.highlightElement(el); } catch (e) { /* leave plain text */ }
    });
}

function fmtMs(ms) {
    if (ms == null) return '–';
    return ms >= 1000 ? (ms / 1000).toFixed(1) + ' s' : Math.round(ms) + ' ms';
}

function fmtNum(n) {
    return Number(n || 0).toLocaleString();
}

// Only http(s) links may be inserted into href attributes
function safeUrl(url) {
    const text = String(url || '');
    return /^https?:\/\//i.test(text) ? escapeHtml(text) : '';
}

// A positive whole number from server data, or null. Line numbers and
// ranks go into markup, so they are re-made as numbers, never echoed.
function positiveInt(value) {
    if (value == null || value === '') return null;
    const n = Math.round(Number(value));
    return Number.isFinite(n) && n > 0 ? n : null;
}

// "L12–40" for a chunk's lines ('' when the start is unknown)
function lineLabel(start, end) {
    const first = positiveInt(start);
    const last = positiveInt(end);
    if (!first) return '';
    return `L${first}` + (last && last > first ? `–${last}` : '');
}

// The reranker window (config.RERANK_TOP_K via /api/stats)
function rerankTopK() {
    return positiveInt(appStats && appStats.rerank_top_k) || DEFAULT_RERANK_TOP_K;
}

function defaultRepo() {
    return (appStats && appStats.default_repo) || 'ushahidi';
}

// "answer@v3": the default version of a prompt from /api/stats prompt_versions,
// or the fallback when the stats have not loaded
function promptVersion(name, fallback) {
    const versions = appStats && appStats.prompt_versions;
    const entry = versions && versions[name];
    return entry && entry.default ? `${name}@${entry.default}` : fallback;
}

function indexedRepos() {
    return (appStats && appStats.repos) || {};
}

function repoInfo(repo) {
    const name = repo || defaultRepo();
    return { name, ...(indexedRepos()[name] || {}) };
}

// Link to the exact lines on GitHub at the commit the chunk was indexed from.
// Callers pass the result through safeUrl(): the base comes from /api/stats.
function githubUrl(file, start, end, repo) {
    const info = repoInfo(repo);
    const base = String(info.url || USHAHIDI_REPO).replace(/\.git$/, '').replace(/\/+$/, '');
    const commit = String(info.commit || (base === USHAHIDI_REPO && appStats ? appStats.ushahidi_commit : '') || '');
    const ref = /^[0-9a-f]{7,40}$/i.test(commit) ? commit : (base === USHAHIDI_REPO ? 'develop' : 'main');
    const path = String(file || '').split('/').map(encodeURIComponent).join('/');
    let url = `${base}/blob/${ref}/${path}`;
    // GitHub renders Markdown, where #L anchors do nothing; ?plain=1 shows the lines
    if (/\.md$/i.test(path)) url += '?plain=1';
    const first = positiveInt(start);
    const last = positiveInt(end);
    if (first) url += `#L${first}` + (last && last > first ? `-L${last}` : '');
    return url;
}

// highlight.js language from the file extension (doc chunks are Markdown)
function languageFor(file, type) {
    if (String(type || '').toLowerCase() === 'doc') return 'markdown';
    const ext = String(file || '').split('.').pop().toLowerCase();
    return Object.prototype.hasOwnProperty.call(LANGUAGES, ext) ? LANGUAGES[ext] : 'php';
}

function fileIcon(file, type) {
    const language = languageFor(file, type);
    return { markdown: 'ph-file-text', python: 'ph-file-py', javascript: 'ph-file-js', php: 'ph-file-php' }[language] || 'ph-file-code';
}

// The configured repository behind a Sourcegraph repository name
// ("github.com/ushahidi/platform" -> "ushahidi"), or '' when none matches
function repoForRepository(repository) {
    const path = String(repository || '').replace(/^github\.com\//i, '').toLowerCase();
    if (!path) return '';
    for (const [name, info] of Object.entries(indexedRepos())) {
        if (String(info.url || '').toLowerCase().includes(path)) return name;
    }
    return '';
}

let toastTimer = null;
function showToast(message, icon = 'ph-check-circle') {
    const toast = $('toast');
    if (!toast) return;
    toast.innerHTML = `<i class="ph ${icon}"></i>${escapeHtml(message)}`;
    toast.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toast.classList.remove('show'), 2200);
}

async function copyText(text, button, label) {
    try {
        await navigator.clipboard.writeText(text);
        if (button) {
            button.innerHTML = '<i class="ph ph-check"></i> Copied';
            setTimeout(() => { button.innerHTML = label; }, 1500);
        }
        showToast('Copied to the clipboard');
    } catch (e) {
        showToast('Could not access the clipboard', 'ph-warning');
    }
}

// Read the JSON body of a fetch and turn HTTP errors into a thrown Error
// carrying the server's message ({error} from the API, {detail} from pydantic)
// and the HTTP status (401 = access token missing, 429 = rate limit)
async function readJson(response) {
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
        const error = new Error(data.error || (data.detail && JSON.stringify(data.detail)) || `Server returned HTTP ${response.status}`);
        error.status = response.status;
        throw error;
    }
    return data;
}

// ------------------------------------------------------------
// API calls and the optional access token. When the operator sets
// HUB_ACCESS_TOKEN, the LLM endpoints (or every /api/* endpoint) answer
// 401 until a request carries the token in the X-Hub-Token header. The
// page then asks for it once, keeps it in this browser (localStorage) and
// sends it with every later call. Without a token on the server nothing
// changes: no header is sent and no prompt appears.
// ------------------------------------------------------------
let accessToken = '';
let tokenPrompt = null;      // the prompt on screen, shared by requests that got a 401 together
let statsNeedToken = false;  // /api/stats was refused (HUB_ACCESS_SCOPE=api): reload it once a token works

function loadAccessToken() {
    try { accessToken = localStorage.getItem(ACCESS_TOKEN_KEY) || ''; } catch (e) { accessToken = ''; }
}

function setAccessToken(token) {
    accessToken = token || '';
    try {
        if (accessToken) localStorage.setItem(ACCESS_TOKEN_KEY, accessToken);
        else localStorage.removeItem(ACCESS_TOKEN_KEY);
    } catch (e) { /* storage unavailable: the token lasts for this page only */ }
}

function askForAccessToken(rejected) {
    if (!tokenPrompt) {
        const message = rejected
            ? 'The saved access token was not accepted.\nPaste the current access token for this hub:'
            : 'This hub is protected by an access token (HUB_ACCESS_TOKEN on the server).\nPaste the token you were given (it is kept in this browser):';
        tokenPrompt = new Promise(resolve => {
            // after the current events, so 401s arriving together share one prompt
            setTimeout(() => resolve(String(window.prompt(message, '') || '').trim()), 0);
        }).finally(() => { tokenPrompt = null; });
    }
    return tokenPrompt;
}

// fetch() for this API: adds the token when there is one; on a 401 asks
// for the token (unless askToken is false) and retries once. A token that
// is still refused is forgotten, so the next request asks again.
async function apiFetch(url, options = {}, { askToken = true } = {}) {
    const send = (token) => fetch(url, {
        ...options,
        headers: { ...(options.headers || {}), ...(token ? { [TOKEN_HEADER]: token } : {}) },
    });
    let used = accessToken;
    let response = await send(used);
    if (response.status !== 401) return response;
    // another request may have got the token while this one was on its way
    if (accessToken && accessToken !== used) {
        used = accessToken;
        response = await send(used);
        if (response.status !== 401) return response;
    }
    if (!askToken) return response;
    const token = await askForAccessToken(Boolean(used));
    if (!token) return response;                    // cancelled: the caller shows the 401 message
    if (token !== accessToken) setAccessToken(token);
    response = await send(token);
    if (response.status === 401) {
        if (accessToken === token) setAccessToken('');
    } else if (statsNeedToken) {
        statsNeedToken = false;
        loadStats();                                // the status panel waited for the token too
    }
    return response;
}

// ------------------------------------------------------------
// Theme (dark by default, light on request; remembered per browser)
// ------------------------------------------------------------
function currentTheme() {
    return document.documentElement.getAttribute('data-theme') === 'light' ? 'light' : 'dark';
}

function applyTheme(theme) {
    if (theme === 'light') {
        document.documentElement.setAttribute('data-theme', 'light');
    } else {
        document.documentElement.removeAttribute('data-theme');
    }
    try { localStorage.setItem(THEME_KEY, theme); } catch (e) { /* storage unavailable */ }
    const button = $('themeToggle');
    if (button) {
        button.innerHTML = theme === 'light'
            ? '<i class="ph ph-moon"></i><span>Dark</span>'
            : '<i class="ph ph-sun"></i><span>Light</span>';
    }
}

function toggleTheme() {
    applyTheme(currentTheme() === 'light' ? 'dark' : 'light');
}

// ------------------------------------------------------------
// Tabs
// ------------------------------------------------------------
function switchTab(tabId) {
    document.querySelectorAll('.tab-content').forEach(tab => tab.classList.toggle('active', tab.id === tabId));
    document.querySelectorAll('.tab-btn').forEach(btn => btn.classList.toggle('active', btn.dataset.tab === tabId));
    if (tabId === 'catalog') loadCatalog();
    if (tabId === 'concepts') loadConcepts();
    const focus = { home: 'searchInput', codesearch: 'codeSearchInput', catalog: 'catalogFilter', concepts: 'conceptFilter', investigate: 'incidentInput' }[tabId];
    if (focus) setTimeout(() => $(focus).focus(), 50);
}

// ------------------------------------------------------------
// System status (sidebar + hero numbers + repo / model pickers)
// ------------------------------------------------------------
// Right after a (re)start the server is still loading the embedding model,
// so keep retrying for a while before declaring the index unavailable.
async function loadStats(attempt = 1) {
    try {
        // only the first attempt may ask for an access token; the retries below never prompt
        const response = await apiFetch('/api/stats', {}, { askToken: attempt === 1 });
        appStats = await readJson(response);
        window.drihStats = appStats;   // read by scripts/ui_check.py (the status box left the page)
        const repos = indexedRepos();

        // the web UI searches the default repository (Ushahidi) only
        const shownChunks = (repos[defaultRepo()] || {}).chunks ?? appStats.chunks;
        setText('statChunks', fmtNum(shownChunks) + ' chunks');
        setText('statModel', (appStats.default_model || appStats.llm_model || '').split('/').pop() || '–');
        setText('statStore', appStats.vector_store || 'chroma');
        setText('statCommit', (appStats.ushahidi_commit || '').slice(0, 8));

        const sgHost = $('sourcegraphHost');
        if (sgHost && appStats.sourcegraph) {
            sgHost.textContent = String(appStats.sourcegraph.url || '').replace(/^https?:\/\//, '') || 'sourcegraph.com';
            sgHost.title = `${appStats.sourcegraph.repo || ''} @ ${String(appStats.sourcegraph.rev || '').slice(0, 12)}`;
        }

        fillModelSelect(appStats.models || [], appStats.default_model);
        PROGRESS_STEPS[1][1] = `Reranking the top ${rerankTopK()} with the LLM`;

        if (appStats.llm_configured) {
            setStatus('ok', 'Live · LLM + search');
        } else {
            setStatus('warn', 'Search-only (no LLM key)');
        }
    } catch (error) {
        if (error.status === 401) {
            // HUB_ACCESS_SCOPE=api and no valid token yet: wait for one instead of retrying
            statsNeedToken = true;
            setStatus('bad', 'Access token needed');
        } else if (attempt < 8) {
            setStatus('warn', 'Loading index…');
            setTimeout(() => loadStats(attempt + 1), 5000);
        } else {
            setStatus('bad', 'Index not ready');
            setText('statChunks', '–');
        }
    }
}

function fillModelSelect(models, defaultModel) {
    const select = $('askModel');
    if (!select) return;
    const previous = select.value;
    const shortName = (id) => id.startsWith('ollama:') ? `${id.slice(7)} (local)` : id.split('/').pop();
    select.innerHTML = `<option value="">default · ${escapeHtml(shortName(defaultModel || 'model'))}</option>`
        + models.map(id => `<option value="${escapeHtml(id)}" title="${escapeHtml(id)}">${escapeHtml(shortName(id))}</option>`).join('');
    select.value = models.includes(previous) ? previous : '';
}

// The web UI has no repository picker any more: it always searches the
// default repository (Ushahidi); the API and CLI still take ?repo=
function selectedRepo() {
    return defaultRepo();
}

function currentModel() {
    const select = $('askModel');
    return select && select.value ? select.value : '';
}

// The sidebar status box and the input hint left the page on 2026-10-27; these
// setters keep working for any element that is still there
function setText(id, text) {
    const el = $(id);
    if (el) el.textContent = text;
}

function setStatus(level, text) {
    const dot = $('statusDot');
    if (dot) dot.className = 'status-dot ' + level;
    setText('statusText', text);
}

// ------------------------------------------------------------
// Ask (RAG answer)
// ------------------------------------------------------------
function fillSearch(text) {
    const input = $('searchInput');
    input.value = text;
    input.focus();
}

function askSuggestion(text) {
    fillSearch(text);
    askQuestion();
}

function newChat() {
    chatTurns = [];
    releaseChunks($('chatMessages'));
    $('chatMessages').innerHTML = '';
    $('chatMessages').classList.add('hidden');
    $('home').classList.remove('chat-mode');
    $('chatHeader').classList.remove('minimized');
    $('suggestionsBox').classList.remove('hidden');
    $('searchInput').placeholder = PLACEHOLDERS[0];
    setText('inputHintText', 'Answers cite real files and line numbers');
    $('searchInput').focus();
}

const PROGRESS_STEPS = [
    [0, 'Searching the index', 'ph-magnifying-glass'],
    [1200, `Reranking the top ${DEFAULT_RERANK_TOP_K} with the LLM`, 'ph-sort-ascending'],
    [4500, 'Writing the answer and drawing the diagram', 'ph-brain'],
];

function pipelineHtml() {
    return `<div class="pipeline" role="status">${PROGRESS_STEPS.map(([, label, icon], i) => `
        <div class="step ${i === 0 ? 'active' : ''}" data-step="${i}">
            <span class="step-icon"><i class="ph ${icon}"></i></span>
            <span class="typing-status">${escapeHtml(label)}</span>
            ${i === 0 ? '<span class="typing-indicator"><span></span><span></span><span></span></span>' : ''}
        </div>`).join('')}</div>`;
}

function setPipelineStep(aiMsg, index) {
    aiMsg.querySelectorAll('.step').forEach((el, i) => {
        el.classList.toggle('done', i < index);
        el.classList.toggle('active', i === index);
    });
    const dots = aiMsg.querySelector('.typing-indicator');
    const active = aiMsg.querySelector('.step.active');
    if (dots && active && !active.contains(dots)) active.appendChild(dots);
}

// The turns sent with a question: the last HISTORY_TURNS, each cut to the API limit
function historyForRequest() {
    return chatTurns.slice(-HISTORY_TURNS).map(turn => ({ role: turn.role, content: turn.content.slice(0, HISTORY_TURN_CHARS) }));
}

function rememberTurn(role, content) {
    const text = String(content || '').trim();
    if (text) chatTurns.push({ role, content: text });
}

async function askQuestion() {
    const input = $('searchInput');
    const question = input.value.trim();
    if (!question) return;
    input.value = '';

    // Switch the page into chat mode
    $('home').classList.add('chat-mode');
    $('chatHeader').classList.add('minimized');
    $('suggestionsBox').classList.add('hidden');
    const chatMessages = $('chatMessages');
    chatMessages.classList.remove('hidden');

    // User bubble
    const userMsg = document.createElement('div');
    userMsg.className = 'message user';
    userMsg.innerHTML = `
        <div class="msg-avatar"><i class="ph ph-user"></i></div>
        <div class="msg-content">${escapeHtml(question)}</div>`;
    chatMessages.appendChild(userMsg);

    // AI bubble with pipeline progress
    const aiMsgId = 'ai-msg-' + Date.now();
    const aiMsg = document.createElement('div');
    aiMsg.className = 'message ai';
    aiMsg.id = aiMsgId;
    aiMsg.innerHTML = `
        <div class="msg-avatar"><i class="ph ph-robot"></i></div>
        <div class="msg-content">${pipelineHtml()}</div>`;
    chatMessages.appendChild(aiMsg);
    chatMessages.scrollTop = chatMessages.scrollHeight;

    const timers = PROGRESS_STEPS.slice(1).map(([delay], i) => setTimeout(() => setPipelineStep(aiMsg, i + 1), delay));

    const content = aiMsg.querySelector('.msg-content');
    const started = performance.now();
    const history = historyForRequest();
    const body = { question };
    if (history.length) body.history = history;
    const repo = selectedRepo();
    if (repo) body.repo = repo;
    const model = currentModel();
    if (model) body.model = model;

    let data;
    try {
        const response = await apiFetch('/api/ask', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
        });
        data = await readJson(response);
    } catch (error) {
        timers.forEach(clearTimeout);
        // Show the real problem - never a fake answer
        content.innerHTML = renderErrorCard(error.message || 'Could not reach the server.');
        addToHistory(question, `Error: ${error.message}`);
        chatMessages.scrollTop = chatMessages.scrollHeight;
        return;
    }
    timers.forEach(clearTimeout);

    data.clientMs = Math.round(performance.now() - started);
    data.question = question;
    renderRichAnswer(aiMsgId, data);
    setText('statLatency', fmtMs((data.timings && data.timings.total_ms) || data.clientMs));

    const summary = (data.answer && data.answer.simple) || data.warning || 'Search results returned.';
    rememberTurn('user', question);
    rememberTurn('assistant', summary);
    input.placeholder = 'Ask a follow-up… ("where is it validated?" works: the last turns are sent along)';
    setText('inputHintText', `Follow-ups carry the last ${Math.min(chatTurns.length, HISTORY_TURNS)} turn${chatTurns.length === 1 ? '' : 's'} of this chat`);

    addToHistory(question, summary);
    chatMessages.scrollTop = aiMsg.offsetTop - 12;
}

function renderErrorCard(message, title = 'Something went wrong') {
    return `
        <div class="info-card error-card">
            <div class="card-header error-header"><i class="ph ph-warning"></i> ${escapeHtml(title)}</div>
            <div class="card-body">${escapeHtml(message)}</div>
        </div>`;
}

// The grounding badge: what answer.citations (generator.check_citations) says
// about the SOURCE numbers the model cited vs. the sources it actually saw
// (inPrompt = how many evidence cards were in its prompt)
function citationBadgeHtml(citations, inPrompt) {
    if (!citations) return '';
    const cited = citations.cited || [];
    const invalid = citations.invalid || [];
    const files = (citations.cited_files || []).join('\n');
    let level, icon, label, title;
    if (invalid.length) {
        level = 'bad'; icon = 'ph-seal-warning'; label = `invalid citation${invalid.length > 1 ? 's' : ''}: SOURCE ${invalid.join(', ')}`;
        title = `The answer cites SOURCE ${invalid.join(', ')}, but only ${inPrompt || ANSWER_CONTEXT_K} sources were given to the model. Treat those claims as unverified.`;
    } else if (!cited.length) {
        level = 'warn'; icon = 'ph-question'; label = 'no citations';
        title = 'The answer cites none of the retrieved sources, so nothing in it is traceable to the code shown below.';
    } else if (citations.grounded && (citations.uncited_sources || []).length === 0) {
        level = 'ok'; icon = 'ph-seal-check'; label = `grounded · all ${cited.length} sources cited`;
        title = `Every source given to the model is cited:\n${files}`;
    } else {
        level = 'ok'; icon = 'ph-seal-check'; label = `grounded · SOURCE ${cited.join(', ')}`;
        title = `Valid citations to:\n${files}\nNot cited: SOURCE ${(citations.uncited_sources || []).join(', ')}`;
    }
    return `<span class="meta-chip grounding ${level}" title="${escapeHtml(title)}"><i class="ph ${icon}"></i> ${escapeHtml(label)}</span>`;
}

// The data each rendered answer came from (feedback needs its question, type, evidence, model)
const answerData = new Map();

// ------------------------------------------------------------
// Learning path (GET /api/path) and Insights (GET /api/insights) - no LLM
// ------------------------------------------------------------
async function sendFeedback(button, rating) {
    const message = button.closest('.message');
    const data = message && answerData.get(message.id);
    if (!data) return;
    const box = button.closest('.feedback-box');
    box.querySelectorAll('button').forEach(b => { b.disabled = true; });
    try {
        await readJson(await apiFetch('/api/feedback', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                question: data.retrieval_query || '', rating,
                intent: (data.intent || {}).intent || null, evidence: (data.evidence || {}).level || null,
                model: data.llm_model || null, prompt_version: data.prompt_version || null, cached: Boolean(data.cached),
            }),
        }));
        box.innerHTML = `<span class="muted"><i class="ph ph-check"></i> Thanks, recorded (${rating === 'up' ? 'helpful' : 'not helpful'})</span>`;
    } catch (error) {
        box.querySelectorAll('button').forEach(b => { b.disabled = false; });
        showToast(error.message || 'Could not record the feedback', 'ph-warning');
    }
}

// ------------------------------------------------------------
// Investigate (POST /api/investigate): a crew of four agents over the hub's tools, or a rule-based trace
// ------------------------------------------------------------
const CREW = [
    ['finder', 'Finder', 'ph-magnifying-glass', 'finds where the data enters'],
    ['tracer', 'Tracer', 'ph-flow-arrow', 'follows the code path'],
    ['checker', 'Checker', 'ph-test-tube', 'checks tests and recent changes'],
    ['writer', 'Writer', 'ph-note-pencil', 'writes the report'],
];
let investigating = false;

function crewProgressHtml(useAi) {
    if (!useAi) return `<div class="tool-result busy"><span class="typing-indicator"><span></span><span></span><span></span></span> Tracing the incident without AI (search, endpoints, impact, history)…</div>`;
    return `<div class="crew-steps">${CREW.map(([id, name, icon, what], i) => `
        <div class="crew-step ${i === 0 ? 'active' : ''}" data-agent="${id}"><i class="ph ${icon}"></i><span class="crew-name">${name}</span><span class="crew-what">${what}</span></div>`).join('')}
        <div class="muted crew-note">The agents run one after another on the server; this usually takes one to three minutes.</div></div>`;
}

async function runInvestigation(text) {
    const incident = String(text || $('incidentInput').value || '').trim();
    if (incident.length < 10 || investigating) return;
    $('incidentInput').value = incident;
    const useAi = $('investigateAi').checked;
    investigating = true;
    setBusy($('investigateBtn'), true);
    $('investigateProgress').classList.remove('hidden');
    $('investigateProgress').innerHTML = crewProgressHtml(useAi);
    $('investigateResult').innerHTML = '';
    // the server runs the agents in sequence without streaming: advance the stepper on a timer
    let step = 0;
    const ticker = useAi ? setInterval(() => {
        step = Math.min(step + 1, CREW.length - 1);
        document.querySelectorAll('#investigateProgress .crew-step').forEach((el, i) => el.classList.toggle('active', i === step));
    }, 25000) : null;
    try {
        const response = await apiFetch('/api/investigate', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ incident, use_ai: useAi, model: currentModel() || undefined }),
        });
        const data = await readJson(response);
        renderInvestigation(data);
    } catch (error) {
        $('investigateResult').innerHTML = renderErrorCard(error.message || 'Could not reach the server.', 'Investigation failed');
    } finally {
        if (ticker) clearInterval(ticker);
        $('investigateProgress').classList.add('hidden');
        setBusy($('investigateBtn'), false);
        investigating = false;
    }
}

function renderInvestigation(d) {
    const usage = d.usage || {};
    const t = d.timings || {};
    const chips = [
        d.mode === 'agents'
            ? `<span class="meta-chip strong" title="Report written by the four AI agents"><i class="ph ph-detective"></i> AI agents</span>`
            : `<span class="meta-chip muted" title="Rule-based trace: search, endpoints, impact and history, no AI call"><i class="ph ph-list-checks"></i> rule-based trace</span>`,
        `<span class="meta-chip"><i class="ph ph-timer"></i> ${fmtMs(t.total_ms)}</span>`,
        usage.calls && usage.calls.length ? `<span class="meta-chip" title="Groq calls made by the agents"><i class="ph ph-coins"></i> ${usage.calls.length} AI calls · ${fmtNum((usage.prompt_tokens || 0) + (usage.completion_tokens || 0))} tokens</span>` : '',
        d.llm_model ? `<span class="meta-chip" title="${escapeHtml(d.llm_model)}"><i class="ph ph-robot"></i> ${escapeHtml(String(d.llm_model).split('/').pop())}</span>` : '',
        d.prompt_version ? `<span class="meta-chip" title="Prompt version of the crew"><i class="ph ph-scroll"></i> ${escapeHtml(d.prompt_version)}</span>` : '',
        intentChipHtml(d.intent),
    ].join('');
    let html = `<div class="answer-meta">${chips}</div>`;
    if (d.warning) {
        html += `<div class="info-card warning-card"><div class="card-header warning-header"><i class="ph ph-warning-circle"></i> Note</div><div class="card-body">${escapeHtml(d.warning)}</div></div>`;
    }
    html += `<div class="info-card simple-card"><div class="card-header blue-header"><i class="ph ph-clipboard-text"></i> Incident report</div>
        <div class="card-body markdown-body" data-copy>${renderMarkdown(d.report || '')}</div></div>`;
    html += endpointsCardHtml(d.endpoints);
    const evidence = d.evidence || [];
    if (evidence.length) {
        html += `<div class="info-card sources-container green-card"><div class="card-header green-header"><i class="ph ph-file-code"></i> Evidence the trace found <span class="pill">${evidence.length} chunks</span></div>
            <div class="sources-list">${evidence.map((s, i) => sourceItemHtml(s, i + 1, { actions: true, why: false })).join('')}</div></div>`;
    }
    if (d.steps && d.steps.length) {
        html += `<div class="info-card crew-card"><div class="card-header"><i class="ph ph-users-three"></i> What each agent found</div><div class="card-body">
            ${d.steps.map(s => `<details class="crew-detail"><summary><i class="ph ${(CREW.find(c => c[0] === s.agent) || [])[2] || 'ph-user'}"></i> ${escapeHtml(s.role)}</summary><div class="markdown-body">${renderMarkdown(s.output || '')}</div></details>`).join('')}
        </div></div>`;
    }
    const box = $('investigateResult');
    box.innerHTML = html;
    highlightCode(box);
}

// ------------------------------------------------------------
// Concept Map (GET /api/concepts, GET /api/concepts/{id}): the code base explained concept by concept
// ------------------------------------------------------------
let conceptOutline = null;
const conceptDetails = new Map();
const CONCEPT_COLORS = ['var(--teal)', 'var(--violet)', 'var(--blue)', 'var(--green)', 'var(--orange)', 'var(--accent)', 'var(--red)'];

function conceptCardHtml(node, color, depth) {
    const subs = (node.children || []).length;
    const counts = `<span class="concept-count" title="indexed code files">${fmtNum(node.files)} files</span>`
        + (subs ? `<span class="concept-count" title="sub-concepts">${subs} sub-concept${subs === 1 ? '' : 's'}</span>` : '');
    return `
        <article class="concept-card depth-${depth}" data-concept="${escapeHtml(node.id)}" style="--c: ${color}">
            <button type="button" class="concept-head" data-action="concept-toggle" aria-expanded="false">
                <span class="concept-dot"></span>
                <span class="concept-title">
                    <span class="concept-name">${escapeHtml(node.name)}</span>
                    <span class="concept-tagline">${escapeHtml(node.tagline)}</span>
                </span>
                <span class="concept-counts">${counts}</span>
                <i class="ph ph-caret-down concept-caret"></i>
            </button>
            <div class="concept-body hidden"></div>
        </article>`;
}

function startHereRowHtml(item, repo) {
    const href = safeUrl(githubUrl(item.file, item.start_line, item.end_line, repo));
    return `
        <div class="concept-row" data-file="${escapeHtml(item.file)}" data-start="${Number(item.start_line) || 1}" data-end="${Number(item.end_line) || 1}" data-repo="${escapeHtml(repo)}">
            <div class="concept-row-main">
                <code class="concept-symbol">${escapeHtml(item.symbol)}</code>
                <span class="muted">${escapeHtml(item.file)}${item.start_line ? ` · L${item.start_line}-${item.end_line}` : ''}</span>
            </div>
            ${item.why ? `<div class="concept-why">${escapeHtml(item.why)}</div>` : (item.summary ? `<div class="concept-why muted">${escapeHtml(item.summary)}</div>` : '')}
            <div class="source-actions">
                ${href ? `<a class="source-link" href="${href}" target="_blank" rel="noopener"><i class="ph ph-github-logo"></i> Code</a>` : ''}
                <button type="button" data-action="concept-explain" title="Ask the AI to explain this code (uses tokens)"><i class="ph ph-sparkle"></i> Explain</button>
            </div>
            <div class="tool-slot"></div>
        </div>`;
}

function conceptBodyHtml(d, color, depth) {
    const b = d.briefing;
    const repo = d.repo || defaultRepo();
    let html = '';
    if (b) {
        html += `<div class="concept-section"><h4>What it is</h4><p>${escapeHtml(b.what)}</p></div>`;
        if (b.how_it_works && b.how_it_works.length) {
            html += `<div class="concept-section"><h4>How it works</h4><ul>${b.how_it_works.map(x => `<li>${escapeHtml(x)}</li>`).join('')}</ul></div>`;
        }
        if (b.start_here && b.start_here.length) {
            html += `<div class="concept-section"><h4>Start reading here</h4>${b.start_here.map(x => startHereRowHtml(x, repo)).join('')}</div>`;
        }
        if (b.connects_to && b.connects_to.length) {
            const names = conceptNames();
            html += `<div class="concept-section"><h4>Learn next</h4><div class="concept-chips">${b.connects_to.map(id => `<button type="button" class="chip-btn" data-action="concept-open" data-target="${escapeHtml(id)}"><i class="ph ph-arrow-right"></i> ${escapeHtml(names[id] || id)}</button>`).join('')}</div></div>`;
        }
        if (b.questions && b.questions.length) {
            html += `<div class="concept-section"><h4>Ask the hub</h4><div class="concept-chips">${b.questions.map(q => `<button type="button" class="chip-btn" data-action="concept-ask" data-question="${escapeHtml(q)}"><i class="ph ph-chat-circle-dots"></i> ${escapeHtml(q)}</button>`).join('')}</div></div>`;
        }
    } else {
        html += `<p class="muted"><i class="ph ph-info"></i> No written briefing for this concept yet; here is the code it is made of.</p>`;
        html += `<div class="concept-section"><h4>Key code</h4>${(d.candidates || []).slice(0, 6).map(x => startHereRowHtml(x, repo)).join('') || '<p class="muted">Nothing indexed.</p>'}</div>`;
    }
    if (d.docs && d.docs.length) {
        html += `<div class="concept-section"><h4>Documentation</h4><ul>${d.docs.map(x => { const href = safeUrl(githubUrl(x.file, 1, 1, repo)); return `<li>${href ? `<a href="${href}" target="_blank" rel="noopener">${escapeHtml(x.title)}</a>` : escapeHtml(x.title)}${x.summary ? ` <span class="muted">${escapeHtml(x.summary)}</span>` : ''}</li>`; }).join('')}</ul></div>`;
    }
    if (d.children && d.children.length) {
        html += `<div class="concept-section"><h4>Sub-concepts</h4><div class="concept-children">${d.children.map(c => conceptCardHtml(c, color, depth + 1)).join('')}</div></div>`;
    }
    return html;
}

function conceptNames() {
    const names = {};
    const walk = (nodes) => (nodes || []).forEach(n => { names[n.id] = n.name; walk(n.children); });
    walk(conceptOutline && conceptOutline.concepts);
    return names;
}

async function loadConcepts() {
    if (conceptOutline) return;
    try {
        conceptOutline = await readJson(await apiFetch('/api/concepts'));
        const top = conceptOutline.concepts || [];
        const total = Object.keys(conceptNames()).length;
        $('conceptMeta').innerHTML = `<span class="meta-chip strong"><i class="ph ph-compass"></i> ${top.length} concepts · ${total - top.length} sub-concepts</span>
            <span class="meta-chip" title="Briefings are written once by an AI from the code's summaries and kept on the server, so browsing them costs nothing"><i class="ph ph-book-open"></i> ${conceptOutline.briefings} briefings</span>`;
        $('conceptMap').innerHTML = top.map((n, i) => conceptCardHtml(n, CONCEPT_COLORS[i % CONCEPT_COLORS.length], 0)).join('');
    } catch (error) {
        $('conceptMap').innerHTML = renderErrorCard(error.message || 'Could not load the concepts.', 'Concept map unavailable');
    }
}

async function toggleConcept(card, open) {
    const head = card.querySelector(':scope > .concept-head');
    const body = card.querySelector(':scope > .concept-body');
    const willOpen = open == null ? body.classList.contains('hidden') : open;
    if (!willOpen) {
        body.classList.add('hidden');
        head.setAttribute('aria-expanded', 'false');
        card.classList.remove('open');
        return;
    }
    body.classList.remove('hidden');
    head.setAttribute('aria-expanded', 'true');
    card.classList.add('open');
    if (card.dataset.loaded) return;
    const id = card.dataset.concept;
    const depth = Number((card.className.match(/depth-(\d+)/) || [])[1] || 0);
    body.innerHTML = `<div class="tool-result busy"><span class="typing-indicator"><span></span><span></span><span></span></span> Opening the briefing…</div>`;
    try {
        let detail = conceptDetails.get(id);
        if (!detail) {
            detail = await readJson(await apiFetch(`/api/concepts/${encodeURIComponent(id)}`));
            conceptDetails.set(id, detail);
        }
        body.innerHTML = conceptBodyHtml(detail, getComputedStyle(card).getPropertyValue('--c').trim() || 'var(--teal)', depth);
        card.dataset.loaded = 'true';
    } catch (error) {
        body.innerHTML = renderErrorCard(error.message || 'Could not open this concept.', 'Concept unavailable');
    }
}

async function openConcept(id) {
    let card = document.querySelector(`#conceptMap .concept-card[data-concept="${CSS.escape(id)}"]`);
    if (!card) {
        // a sub-concept: open its parent first, then it appears
        const parent = (conceptOutline.concepts || []).find(n => (n.children || []).some(c => c.id === id));
        if (parent) {
            const parentCard = document.querySelector(`#conceptMap .concept-card[data-concept="${CSS.escape(parent.id)}"]`);
            if (parentCard) await toggleConcept(parentCard, true);
            card = document.querySelector(`#conceptMap .concept-card[data-concept="${CSS.escape(id)}"]`);
        }
    }
    if (!card) return;
    await toggleConcept(card, true);
    card.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

function filterConcepts() {
    const words = $('conceptFilter').value.toLowerCase().split(/\s+/).filter(Boolean);
    document.querySelectorAll('#conceptMap > .concept-card').forEach(card => {
        const text = card.querySelector('.concept-title').textContent.toLowerCase();
        const node = (conceptOutline.concepts || []).find(n => n.id === card.dataset.concept) || {};
        const childText = (node.children || []).map(c => `${c.name} ${c.tagline}`).join(' ').toLowerCase();
        card.classList.toggle('hidden', words.length > 0 && !words.every(w => text.includes(w) || childText.includes(w)));
    });
}

// ------------------------------------------------------------
// API Catalog (GET /api/catalog): endpoint -> controller -> method, read from the route files
// ------------------------------------------------------------
let catalogData = null;
const catalogChunks = new Map();
const METHOD_CLASS = { GET: 'm-get', POST: 'm-post', PUT: 'm-put', PATCH: 'm-patch', DELETE: 'm-delete' };

function endpointKey(e) {
    return `${e.method} ${e.path} ${e.controller}@${e.action}`;
}

function handlerLabel(e) {
    if (!e.controller) return '<span class="muted">no controller</span>';
    if (e.controller === 'closure') return '<span class="muted">inline function</span>';
    const inherited = e.handler && e.handler.inherited_from ? ` <span class="catalog-note" title="${escapeHtml(e.controller)} does not define ${escapeHtml(e.action)} itself: the code is in its parent class">inherited from ${escapeHtml(e.handler.inherited_from)}</span>` : '';
    return `<span class="catalog-handler">${escapeHtml(e.controller)}::${escapeHtml(e.action || '?')}</span>${inherited}`;
}

function middlewareChips(list) {
    return (list || []).map(m => {
        const auth = /^auth/.test(m);
        const title = auth ? 'Login required (authenticated API token)' : (/^scope:/.test(m) ? 'OAuth scope the client token must have' : 'Middleware');
        return `<span class="mw-chip ${auth ? 'auth' : ''}" title="${escapeHtml(title)}">${auth ? '<i class="ph ph-lock-simple"></i> ' : ''}${escapeHtml(m)}</span>`;
    }).join('');
}

function endpointRowHtml(e, compact = false) {
    const key = endpointKey(e);
    const h = e.handler;
    if (h) catalogChunks.set(key, { file: h.file, start_line: h.start_line, end_line: h.end_line, repo: defaultRepo(), class: e.controller, method: e.action, type: 'method' });
    const code = h ? safeUrl(githubUrl(h.file, h.start_line, h.end_line, defaultRepo())) : '';
    const route = safeUrl(githubUrl(e.route_file, e.route_line, e.route_line, defaultRepo()));
    const buttons = [
        code ? `<a class="source-link" href="${code}" target="_blank" rel="noopener" title="${escapeHtml(h.file)} lines ${h.start_line}-${h.end_line}"><i class="ph ph-github-logo"></i> Handler code</a>` : '',
        route ? `<a class="source-link" href="${route}" target="_blank" rel="noopener" title="Where the route is declared: ${escapeHtml(e.route_file)}:${e.route_line}"><i class="ph ph-signpost"></i> Route</a>` : '',
        h && !compact && !h.class_only ? `<button type="button" data-action="catalog-explain" title="Ask the LLM what this handler does"><i class="ph ph-sparkle"></i> Explain</button>` : '',
        !compact ? `<button type="button" data-action="catalog-ask" title="Put a question about this endpoint into Ask"><i class="ph ph-chat-circle-dots"></i> Ask about it</button>` : '',
    ].join('');
    return `
        <div class="catalog-row" data-key="${escapeHtml(key)}">
            <div class="catalog-main">
                <span class="http-method ${METHOD_CLASS[e.method] || ''}">${escapeHtml(e.method)}</span>
                <code class="catalog-path">${escapeHtml(e.path)}</code>
                <i class="ph ph-arrow-right catalog-arrow"></i>
                ${handlerLabel(e)}
            </div>
            <div class="catalog-sub">${middlewareChips(e.middleware)}<span class="spacer"></span><div class="source-actions">${buttons}</div></div>
            <div class="tool-slot"></div>
        </div>`;
}

async function loadCatalog() {
    if (catalogData) return renderCatalog();
    try {
        catalogData = await readJson(await apiFetch('/api/catalog'));
        $('navCatalogCount').textContent = fmtNum(catalogData.count || 0);
        renderCatalog();
    } catch (error) {
        $('catalogList').innerHTML = renderErrorCard(error.message || 'Could not load the catalog.', 'API catalog unavailable');
    }
}

function renderCatalog() {
    if (!catalogData) return;
    const words = $('catalogFilter').value.toLowerCase().split(/\s+/).filter(Boolean);
    const version = $('catalogVersion').value;
    const method = $('catalogMethod').value;
    const shown = (catalogData.endpoints || []).filter(e => {
        if (version && e.version !== version) return false;
        if (method && e.method !== method) return false;
        const text = `${e.method} ${e.path} ${e.controller} ${e.action} ${(e.middleware || []).join(' ')} ${e.handler ? e.handler.file : ''}`.toLowerCase();
        return words.every(w => text.includes(w));
    });
    const auth = shown.filter(e => (e.middleware || []).some(m => /^auth/.test(m))).length;
    $('catalogMeta').innerHTML = `<span class="meta-chip strong"><i class="ph ph-plugs-connected"></i> ${shown.length} of ${catalogData.count} endpoints</span>
        <span class="meta-chip" title="Endpoints whose route group requires a logged-in user"><i class="ph ph-lock-simple"></i> ${auth} need a login</span>
        <span class="meta-chip" title="Route files read: ${escapeHtml((catalogData.route_files || []).join(', '))}"><i class="ph ph-files"></i> ${(catalogData.route_files || []).length} route files</span>
        <span class="meta-chip" title="Endpoints whose handler method was found in the index"><i class="ph ph-link"></i> ${catalogData.resolved} linked to code</span>`;
    $('catalogList').innerHTML = shown.length
        ? shown.map(e => endpointRowHtml(e)).join('')
        : '<div class="empty-state"><i class="ph ph-funnel-x"></i>No endpoint matches this filter.</div>';
}

function endpointsCardHtml(endpoints) {
    if (!endpoints || !endpoints.length) return '';
    return `
        <div class="info-card catalog-card">
            <div class="card-header"><i class="ph ph-plugs-connected"></i> Matching endpoints <span class="pill">from the route files</span></div>
            <div class="card-body catalog-list compact">${endpoints.map(e => endpointRowHtml(e, true)).join('')}</div>
        </div>`;
}

// Question type from intent.py (the server routes every question): a chip that says what the
// hub took the question for and what that changed
const INTENT_ICONS = { permission: 'ph-shield-check', api: 'ph-plugs-connected', flow: 'ph-flow-arrow', locate: 'ph-map-pin', explain: 'ph-lightbulb' };
const INTENT_EFFECTS = {
    permission: 'Policy, authorizer and role classes got a small ranking bonus, and the answer focuses on who may do what and where it is checked.',
    api: 'Route files and controllers got a small ranking bonus, and the answer leads with endpoint → controller → method.',
    flow: 'The answer is written as numbered steps in the order they happen.',
    locate: 'The answer leads with the exact files, classes and methods.',
    explain: 'The answer explains how it works, from the purpose to the details.',
};

function intentChipHtml(intent) {
    if (!intent || !intent.intent) return '';
    const name = String(intent.intent);
    const why = intent.matched ? `Detected from “${intent.matched}”. ` : 'No specific type matched, so it is treated as an explanation. ';
    const title = `Question type: ${intent.label} (${intent.description || ''}). ${why}${INTENT_EFFECTS[name] || ''}`;
    return `<span class="meta-chip intent" title="${escapeHtml(title)}"><i class="ph ${INTENT_ICONS[name] || 'ph-question'}"></i> ${escapeHtml(intent.label || name)}</span>`;
}

// Evidence strength from rag_api.assess_evidence (confidence scoring)
const EVIDENCE_STYLES = { strong: ['ok', 'ph-seal-check'], moderate: ['', 'ph-gauge'], weak: ['warn', 'ph-warning'], insufficient: ['bad', 'ph-prohibit'] };

function evidenceChipHtml(evidence) {
    if (!evidence || !evidence.level) return '';
    const [style, icon] = EVIDENCE_STYLES[evidence.level] || ['', 'ph-gauge'];
    const title = `${evidence.label}: ${(evidence.reasons || []).join('; ')}.\nThe level comes from how well the best retrieved code matches (thresholds calibrated on answerable and unanswerable questions) and, for an answer, from its citations.`;
    return `<span class="meta-chip grounding evidence ${style}" title="${escapeHtml(title)}"><i class="ph ${icon}"></i> ${escapeHtml(evidence.label)}</span>`;
}

// data = { answer: {simple, technical, diagram_type, diagram_code, fallback_diagram_code, citations} | null,
//          sources: [{id, repo, file, start_line, end_line, class, method, type, score, content, why, in_prompt}],
//          llm_used, llm_provider, llm_model, prompt_version, retrieval_query, retrieval_context, warning, repo, timings }
// in_prompt: the model read this chunk (as SOURCE n): the first 3 for a Groq answer, the first 2 for the
// local model, none without an answer. retrieval_context: the previous question, added to the search
// embedding of a follow-up that refers back to it (null otherwise).
function renderRichAnswer(aiMsgId, data) {
    answerData.set(aiMsgId, data);
    const container = document.querySelector(`#${aiMsgId} .msg-content`);
    const answer = data.answer || {};
    const sources = data.sources || [];
    const t = data.timings || {};
    const topK = rerankTopK();
    // evidence cards whose code the model read, as SOURCE 1..inPrompt
    const inPrompt = sources.filter(s => s.in_prompt === true).length;

    let html = `<div class="answer-meta">`;
    html += intentChipHtml(data.intent) + evidenceChipHtml(data.evidence);
    if (data.general) html += `<span class="meta-chip grounding warn" title="Nothing in the indexed code matched the question, so the model answered from its general knowledge; nothing in this answer is verified against the repository"><i class="ph ph-globe"></i> general knowledge</span>`;
    html += `<span class="meta-chip strong"><i class="ph ph-timer"></i> ${fmtMs(t.total_ms ?? data.clientMs)}</span>`;
    if (t.retrieval_ms != null) html += `<span class="meta-chip" title="vector + hybrid search"><i class="ph ph-magnifying-glass"></i> search ${fmtMs(t.retrieval_ms)}</span>`;
    if (data.llm_used) {
        // The local model never reranks and a Groq rerank is skipped when every key
        // failed: the chip follows what the "why" data says, not llm_used
        if (sources.some(s => s.why && s.why.reranked_by_llm)) {
            html += `<span class="meta-chip" title="LLM reranking of the top ${topK} hybrid candidates"><i class="ph ph-sort-ascending"></i> rerank ${fmtMs(t.rerank_ms)}</span>`;
        } else {
            html += `<span class="meta-chip muted" title="The LLM reranker did not run (the local model never reranks; a Groq rerank is skipped when every key failed): the evidence is in hybrid-score order"><i class="ph ph-sort-ascending"></i> no reranking</span>`;
        }
        html += `<span class="meta-chip" title="LLM answer generation"><i class="ph ph-brain"></i> answer ${fmtMs(t.generation_ms)}</span>`;
    }
    html += `<span class="meta-chip"><i class="ph ph-files"></i> ${sources.length} sources</span>`;
    if (data.llm_model) {
        html += `<span class="meta-chip" title="Model that wrote this answer (${escapeHtml(data.llm_model)})"><i class="ph ph-robot"></i> ${escapeHtml(String(data.llm_model).split('/').pop())}</span>`;
    }
    if (data.prompt_version) {
        html += `<span class="meta-chip" title="Prompt template version: ${escapeHtml(promptVersion('answer', 'answer@v4'))} is the default (names the repository and its languages; a follow-up adds the conversation to the same template), ${escapeHtml(promptVersion('local_answer', 'local_answer@v2'))} the local model's compact prompt"><i class="ph ph-scroll"></i> ${escapeHtml(data.prompt_version)}</span>`;
    }
    if (data.llm_provider && String(data.llm_provider).startsWith('ollama')) {
        html += `<span class="meta-chip strong" title="Answered by the local model on the server's CPU (the note below says why)"><i class="ph ph-cpu"></i> local ${escapeHtml(String(data.llm_provider).split(':').slice(1).join(':'))}</span>`;
    } else if (data.llm_provider && String(data.llm_provider).startsWith('groq#')) {
        html += `<span class="meta-chip" title="Which Groq key answered"><i class="ph ph-key"></i> key ${escapeHtml(String(data.llm_provider).slice(5))}</span>`;
    }
    if (answer.citations) html += citationBadgeHtml(answer.citations, inPrompt);
    if (data.cached) html += `<span class="meta-chip" title="Served from the answer cache: this question was answered at ${escapeHtml(data.cached_at || '')} (UTC). No new LLM call and no tokens; the times shown are from that first answer."><i class="ph ph-lightning"></i> cached</span>`;
    if (answer.simple) html += `<button type="button" class="icon-btn" data-action="copy-answer" title="Copy the answer as text"><i class="ph ph-copy"></i> Copy</button>`;
    if (answer.simple || data.abstained) {
        html += `<span class="feedback-box" title="Was this helpful? Ratings are recorded on the server">
            <button type="button" class="icon-btn" data-action="feedback-up" aria-label="Helpful"><i class="ph ph-thumbs-up"></i></button>
            <button type="button" class="icon-btn" data-action="feedback-down" aria-label="Not helpful"><i class="ph ph-thumbs-down"></i></button></span>`;
    }
    html += `</div>`;

    if (data.retrieval_context) {
        html += `<div class="retrieval-note" title="A short follow-up embeds badly alone, so the previous question was added to the search embedding only; identifier matching, reranking and the answer used your exact question"><i class="ph ph-arrows-merge"></i> Follow-up: the previous question was added to the search (embedding only): <em>${escapeHtml(data.retrieval_context)}</em></div>`;
    }

    html += `<div class="answer-stack">`;

    if (data.general) {
        html += `
            <div class="info-card warning-card general-card">
                <div class="card-header warning-header"><i class="ph ph-globe"></i> General answer · not from the code</div>
                <div class="card-body">${escapeHtml(data.warning || '')}</div>
            </div>`;
    } else if (data.out_of_scope) {
        html += `
            <div class="info-card warning-card abstain-card">
                <div class="card-header warning-header"><i class="ph ph-prohibit"></i> Out of scope</div>
                <div class="card-body"><p>${escapeHtml(data.warning || '')}</p></div>
            </div>`;
    } else if (data.abstained) {
        html += `
            <div class="info-card warning-card abstain-card">
                <div class="card-header warning-header"><i class="ph ph-prohibit"></i> Not enough evidence</div>
                <div class="card-body">
                    <p>${escapeHtml(data.warning || '')}</p>
                    <ul class="abstain-tips">
                        <li>Name the feature, class or file you mean (for example <em>PostController</em> or <em>data sources</em>).</li>
                        <li>Check that the question is about the Ushahidi platform code.</li>
                        <li>Use <strong>Code Search</strong> to browse the closest matches instantly.</li>
                    </ul>
                </div>
            </div>`;
    } else if (data.warning) {
        html += `
            <div class="info-card warning-card">
                <div class="card-header warning-header"><i class="ph ph-warning-circle"></i> ${data.llm_used ? 'Note' : 'Search results only'}</div>
                <div class="card-body">${escapeHtml(data.warning)}</div>
            </div>`;
    }

    html += endpointsCardHtml(data.endpoints);

    if (answer.simple) {
        html += `
            <div class="info-card simple-card">
                <div class="card-header blue-header"><i class="ph ${data.general ? 'ph-globe' : 'ph-info'}"></i> ${data.general ? 'Answer (general knowledge)' : 'AI Summary'}</div>
                <div class="card-body markdown-body" data-copy data-cite-links>${renderMarkdown(answer.simple)}</div>
            </div>`;
    }

    if (answer.technical) {
        html += `
            <div class="info-card technical-card">
                <div class="card-header violet-header"><i class="ph ph-code"></i> Technical Details</div>
                <div class="card-body markdown-body" data-copy data-cite-links>${renderMarkdown(answer.technical)}</div>
            </div>`;
    }

    const hasDiagram = Boolean(answer.diagram_code || answer.fallback_diagram_code);
    if (hasDiagram) {
        html += `
            <div class="info-card diagram-container teal-card" style="display: none;">
                <div class="card-header teal-header">
                    <i class="ph ph-tree-structure"></i> Architecture Visualization
                    <div class="card-actions"><button type="button" class="card-action" data-action="open-diagram"><i class="ph ph-arrows-out"></i> Expand</button></div>
                </div>
                <div class="card-body mermaid"></div>
            </div>`;
    }

    if (sources.length > 0) {
        html += `
            <div class="info-card sources-container green-card">
                <div class="card-header green-header" data-action="toggle-sources" role="button" tabindex="0" aria-expanded="${answer.simple ? 'false' : 'true'}">
                    <i class="ph ph-file-code"></i> ${data.abstained ? 'Closest code (not a confident match)' : 'Repository Evidence'}
                    <span class="pill">${sources.length} retrieved chunks</span>
                    ${inPrompt
                        ? `<span class="pill" title="SOURCE 1-${inPrompt} were in the model's prompt; the rest are shown for context">${inPrompt} sent to the model</span>`
                        : '<span class="pill" title="No model read these chunks: search results only">not sent to a model</span>'}
                    <i class="ph ph-caret-down caret"></i>
                </div>
                <div class="sources-list ${answer.simple ? 'hidden' : ''}">
                    ${sources.map((s, i) => sourceItemHtml(s, i + 1, { actions: true, why: true, llmContext: s.in_prompt === true })).join('')}
                </div>
            </div>`;
    }

    html += `</div>`;
    container.innerHTML = html;
    linkCitations(container);
    highlightCode(container);

    if (hasDiagram) {
        // LLM diagram first; the backup built from retrieved code if it fails
        renderDiagram(container, [answer.diagram_code, answer.fallback_diagram_code]);
    }
}

// Turn "(SOURCE 2)" / "SOURCE 2" in the rendered answer into links that
// open evidence card 2. Works on text nodes of the sanitized DOM, so no
// markup the model wrote can be affected.
const CITATION_PATTERN = /\(?\bSOURCE\s+(\d{1,2})\b\)?/g;

function linkCitations(container) {
    container.querySelectorAll('[data-cite-links]').forEach(body => {
        const walker = document.createTreeWalker(body, NodeFilter.SHOW_TEXT);
        const nodes = [];
        while (walker.nextNode()) {
            if (CITATION_PATTERN.test(walker.currentNode.nodeValue)) nodes.push(walker.currentNode);
            CITATION_PATTERN.lastIndex = 0;
        }
        nodes.forEach(node => {
            if (node.parentElement && node.parentElement.closest('a, code, pre')) return;
            const fragment = document.createDocumentFragment();
            let last = 0;
            const text = node.nodeValue;
            for (const match of text.matchAll(CITATION_PATTERN)) {
                fragment.appendChild(document.createTextNode(text.slice(last, match.index)));
                const link = document.createElement('a');
                link.href = '#';
                link.className = 'cite';
                link.dataset.cite = match[1];
                link.title = `Open evidence card ${match[1]}`;
                link.textContent = match[0];
                fragment.appendChild(link);
                last = match.index + match[0].length;
            }
            fragment.appendChild(document.createTextNode(text.slice(last)));
            node.parentNode.replaceChild(fragment, node);
        });
    });
}

function jumpToSource(link) {
    const message = link.closest('.msg-content');
    const item = message && message.querySelector(`.source-item[data-rank="${link.dataset.cite}"]`);
    if (!item) {
        showToast(`SOURCE ${link.dataset.cite} is not among the shown evidence`, 'ph-warning');
        return;
    }
    const list = item.closest('.sources-list');
    if (list && list.classList.contains('hidden')) toggleSources(list.previousElementSibling);
    item.open = true;
    item.scrollIntoView({ behavior: 'smooth', block: 'center' });
    item.classList.remove('flash');
    if (item.dataset.inPrompt !== 'true') {
        // shown for context, but the model never read it: not marked as the cited code
        showToast(`SOURCE ${link.dataset.cite} was not in the model's prompt: the citation cannot point at code it read`, 'ph-warning');
        return;
    }
    requestAnimationFrame(() => item.classList.add('flash'));
}

// ------------------------------------------------------------
// Evidence items (shared by the answer's evidence list, Code Search and
// the Sourcegraph panel). The chunk is kept in chunkRegistry; buttons
// reference it by data-key and one delegated click handler serves them.
// ------------------------------------------------------------
function registerChunk(s) {
    const key = String(++chunkCounter);
    chunkRegistry.set(key, s);
    return key;
}

// Forget the chunks of items about to be replaced, so the registry only
// holds what is on the page (it would otherwise grow with every search)
function releaseChunks(root) {
    if (!root) return;
    root.querySelectorAll('.source-item[data-key]').forEach(el => chunkRegistry.delete(el.dataset.key));
}

// Identity of a chunk for the explain / refactor cache
function chunkIdentity(s) {
    if (s.id != null && !s.url) return `id:${s.id}`;
    return `${s.repo || repoForRepository(s.repository) || '?'}:${s.file}:${s.start_line}-${s.end_line}`;
}

function typeBadge(type) {
    const text = String(type || '').toLowerCase();
    if (!text) return '';
    const [kind, detail] = text.split(':');
    const label = detail ? `${kind} · ${detail}` : kind;
    return `<span class="source-type ${escapeHtml(kind)}" title="${escapeHtml(detail ? `Sourcegraph ${kind} match (${detail})` : `${kind} chunk`)}">${escapeHtml(label)}</span>`;
}

// options: actions (Explain / Suggest refactor), why ("why this result"),
// llmContext (the API marked this chunk in_prompt: the model read it), external (Sourcegraph hit)
function sourceItemHtml(s, rank, options = {}) {
    const opts = { actions: true, why: true, llmContext: false, ...(typeof options === 'boolean' ? { actions: options } : options) };
    const external = Boolean(s.url);
    const key = registerChunk(s);
    const lines = lineLabel(s.start_line, s.end_line);
    const matches = positiveInt(s.matches);
    const context = [s.class, s.method].filter(Boolean).join('::');
    const pct = Math.max(4, Math.min(100, Math.round((s.score || 0) * 100)));
    const file = String(s.file || '');
    const slash = file.lastIndexOf('/');
    const dir = slash >= 0 ? file.slice(0, slash + 1) : '';
    const name = slash >= 0 ? file.slice(slash + 1) : file;
    const type = String(s.type || '').toLowerCase();
    const language = external && type === 'content' ? 'plaintext' : languageFor(file, type);
    const repo = external ? repoForRepository(s.repository) : (s.repo || defaultRepo());
    // only results from a repository other than the default one get a badge
    const multiRepo = Boolean(repo) && repo !== defaultRepo();

    let repoBadge = '';
    if (external && s.repository) {
        repoBadge = `<span class="source-repo external" title="Sourcegraph repository">${escapeHtml(String(s.repository).replace(/^github\.com\//, ''))}</span>`;
    } else if (!external && multiRepo) {
        repoBadge = `<span class="source-repo" title="Indexed repository">${escapeHtml(repo)}</span>`;
    }

    // Both hrefs go through safeUrl(): a repository URL from /api/stats or a
    // Sourcegraph deep link must be http(s), never javascript: or data:
    const href = external ? safeUrl(s.url) : safeUrl(githubUrl(file, s.start_line, s.end_line, repo));
    let link = '';
    if (href && external) {
        link = `<a class="source-link" href="${href}" target="_blank" rel="noopener" title="Open this match on Sourcegraph"><i class="ph ph-arrow-square-out"></i> Sourcegraph</a>`;
    } else if (href) {
        link = `<a class="source-link" href="${href}" target="_blank" rel="noopener" title="Open these lines on GitHub at the indexed commit"><i class="ph ph-github-logo"></i> GitHub</a>`;
    }

    // Sourcegraph "path" matches have no code to explain
    const canExplain = opts.actions && file && s.start_line && type !== 'path';
    const buttons = [];
    if (canExplain) {
        buttons.push(`<button type="button" data-action="explain" title="Ask the LLM what this code does (prompt ${escapeHtml(promptVersion('explain', 'explain@v1'))})"><i class="ph ph-sparkle"></i> Explain</button>`);
        buttons.push(`<button type="button" data-action="refactor" title="Ask the LLM for one small refactor as a unified diff (prompt ${escapeHtml(promptVersion('refactor', 'refactor@v1'))})"><i class="ph ph-git-diff"></i> Suggest refactor</button>`);
    }
    if (opts.actions && !external && file && s.start_line) {
        buttons.push(`<button type="button" data-action="impact" title="What could break if this code changes: callers, API endpoints, tests and file history (no LLM)"><i class="ph ph-tree-structure"></i> Impact</button>`);
    }
    if (opts.why && s.why) {
        buttons.push(`<button type="button" class="why-btn" data-action="why" title="How the hybrid score and the ranks came about"><i class="ph ph-chart-bar-horizontal"></i> Why this result</button>`);
    }
    const actions = buttons.length ? `<div class="source-actions">${buttons.join('')}</div>` : '';

    return `
        <details class="source-item ${external ? 'external' : ''}" data-key="${key}" data-rank="${rank}" data-in-prompt="${opts.llmContext ? 'true' : 'false'}">
            <summary>
                <div class="source-top">
                    <span class="source-rank" title="${opts.llmContext ? `SOURCE ${rank}: in the model's prompt` : `rank ${rank}`}">${rank}</span>
                    ${opts.llmContext ? `<span class="source-llm" title="Sent to the model as SOURCE ${rank}: a (SOURCE ${rank}) citation in the answer points at this code">in prompt</span>` : ''}
                    <span class="source-file"><i class="ph ${fileIcon(file, type)}"></i><span class="dir">${escapeHtml(dir).replace(/\//g, '/<wbr>')}</span><span class="name">${escapeHtml(name)}</span></span>
                    ${lines ? `<span class="source-lines">${lines}</span>` : ''}
                    ${repoBadge}
                    ${link}
                </div>
                <div class="source-bottom">
                    ${context ? `<span class="source-context">${escapeHtml(context)}</span>` : ''}
                    ${typeBadge(type)}
                    ${external && matches ? `<span class="source-matches">${matches} matching line${matches === 1 ? '' : 's'}</span>` : ''}
                    ${s.score != null ? `<span class="score" title="hybrid score (semantic similarity + identifier / code / structural bonuses)"><span class="score-bar"><span style="width:${pct}%"></span></span>${Number(s.score).toFixed(2)}</span>` : ''}
                </div>
                ${summaryHtml(s.summary)}
            </summary>
            <pre class="source-code"><code class="language-${language}">${escapeHtml(s.content)}</code></pre>
            ${actions}
            <div class="why-slot"></div>
            <div class="tool-slot"></div>
        </details>`;
}

// One delegated handler for every data-action button and citation link
document.addEventListener('click', (event) => {
    const cite = event.target.closest('a.cite');
    if (cite) {
        event.preventDefault();
        jumpToSource(cite);
        return;
    }
    const button = event.target.closest('[data-action]');
    if (!button) return;
    event.preventDefault();
    runAction(button);
});

// The two toggles are divs with role="button" (not <button>s), so Enter and
// Space must do what a click does
document.addEventListener('keydown', (event) => {
    if (event.key !== 'Enter' && event.key !== ' ') return;
    const target = event.target.closest ? event.target.closest('[data-action][role="button"]') : null;
    if (!target) return;
    event.preventDefault();
    runAction(target);
});

function runAction(button) {
    const item = button.closest('.source-item');
    const chunk = item && chunkRegistry.get(item.dataset.key);
    switch (button.dataset.action) {
        case 'explain':
        case 'refactor':
            if (chunk) runTool(button.dataset.action, item, chunk, button);
            break;
        case 'why':
            if (chunk) toggleWhy(item, chunk, button);
            break;
        case 'impact':
            if (chunk) runImpact(item, chunk, button);
            break;
        case 'copy-diff':
            copyText(button.closest('.tool-result').querySelector('pre code').innerText, button, '<i class="ph ph-copy"></i> Copy diff');
            break;
        case 'copy-explanation':
            copyText(button.closest('.tool-result').querySelector('.markdown-body').innerText, button, '<i class="ph ph-copy"></i> Copy');
            break;
        case 'close-tool':
            button.closest('.tool-result').remove();
            break;
        case 'copy-answer':
            copyAnswer(button);
            break;
        case 'open-diagram':
            openDiagramModal(button);
            break;
        case 'toggle-sources':
            toggleSources(button);
            break;
        case 'feedback-up':
        case 'feedback-down':
            sendFeedback(button, button.dataset.action === 'feedback-up' ? 'up' : 'down');
            break;
        case 'concept-toggle':
            toggleConcept(button.closest('.concept-card'));
            break;
        case 'concept-open':
            openConcept(button.dataset.target);
            break;
        case 'concept-ask':
            switchTab('home');
            fillSearch(button.dataset.question || '');
            break;
        case 'concept-explain': {
            const row = button.closest('.concept-row');
            if (row) {
                runTool('explain', row, { file: row.dataset.file, start_line: Number(row.dataset.start), end_line: Number(row.dataset.end), repo: row.dataset.repo, type: 'method' }, button);
            }
            break;
        }
        case 'catalog-explain': {
            const row = button.closest('.catalog-row');
            const handler = row && catalogChunks.get(row.dataset.key);
            if (handler) runTool('explain', row, handler, button);
            break;
        }
        case 'catalog-ask': {
            const row = button.closest('.catalog-row');
            if (row) {
                const [method, path] = row.dataset.key.split(' ');
                switchTab('home');
                fillSearch(`What does ${method} ${path} do, and who is allowed to call it?`);
            }
            break;
        }
        case 'toggle-history': {
            const hidden = button.nextElementSibling.classList.toggle('hidden');
            button.setAttribute('aria-expanded', String(!hidden));
            break;
        }
        default:
            break;
    }
}

// ------------------------------------------------------------
// Explainability: "why this result"
// ------------------------------------------------------------
// why = {similarity, distance, exact_identifier_score, identifier_matches,
//        code_matches, structural_matches, implementation_score,
//        semantic_rank, hybrid_rank, final_rank, reranked_by_llm}
// score = similarity + 0.10*exact + 0.03*|identifiers| + 0.01*|code|
//         + 0.01*|structural| + 0.02*implementation  (retrieval.WEIGHTS)
// Each bar shows its term on that term's own scale (WHY_SCALE); the number
// beside it is what the term added to the hybrid score.
function whyPanelHtml(s) {
    const why = s.why || {};
    const w = { ...DEFAULT_WEIGHTS, ...((appStats && appStats.weights) || {}) };
    const num = (value) => (Number.isFinite(Number(value)) ? Number(value) : 0);
    const words = (list) => (Array.isArray(list) ? list.map(String) : []);
    const identifiers = words(why.identifier_matches);
    const codeWords = words(why.code_matches);
    const structural = words(why.structural_matches);
    const similarity = num(why.similarity);
    const exact = num(why.exact_identifier_score);
    const implementation = num(why.implementation_score);
    const wordsTerm = (label, list, weight, where, tone) => ({
        label, tone, amount: list.length, scale: WHY_SCALE.words, value: num(weight) * list.length,
        note: list.join(', '),
        detail: list.length
            ? `${list.length} × ${num(weight)}: question words found in ${where} (bar full at ${WHY_SCALE.words} words)`
            : `no question word appears in ${where}`,
    });
    const terms = [
        {
            label: 'Semantic similarity', tone: 'teal', base: true, amount: similarity, scale: WHY_SCALE.similarity, value: similarity,
            note: `1 − cosine distance ${num(why.distance).toFixed(3)}`,
            detail: 'Cosine similarity of the question and chunk embeddings: the base of the hybrid score (bar: 0 to 1)',
        },
        {
            label: 'Exact identifier', tone: 'amber', amount: exact, scale: WHY_SCALE.names, value: num(w.exact_identifier) * exact,
            note: exact ? `${exact} of ${WHY_SCALE.names} names spelled out` : '',
            detail: exact
                ? `${exact} × ${num(w.exact_identifier)}: every word of the file, class or method name appears in the question (bar: 0 to ${WHY_SCALE.names} names)`
                : 'no file, class or method name is fully spelled out in the question',
        },
        wordsTerm('Identifier words', identifiers, w.identifier, 'the file / class / method / namespace names', 'violet'),
        wordsTerm('Code words', codeWords, w.code, 'the code body', 'blue'),
        wordsTerm('Structural', structural, w.structural, 'calls, parameter types and assignments', 'pink'),
        {
            label: 'Implementation', tone: 'green', amount: implementation, scale: WHY_SCALE.implementation, value: num(w.implementation) * implementation,
            note: implementation ? 'concrete method / function' : '',
            detail: implementation
                ? `${num(w.implementation)}: a concrete (non-abstract) method or function`
                : 'not a concrete method or function (interface, abstract method, file or doc chunk)',
        },
    ];
    const bonus = terms.slice(1).reduce((sum, term) => sum + term.value, 0);
    const score = Number.isFinite(Number(s.score)) && s.score != null ? Number(s.score) : similarity + bonus;
    const bars = terms.map(term => {
        const fill = Math.max(0, Math.min(100, (term.amount / term.scale) * 100));
        const sign = !term.base && term.value > 0 ? '+' : '';
        return `
            <div class="why-row ${term.value > 0 ? '' : 'zero'}" title="${escapeHtml(term.detail)}">
                <span class="why-label">${escapeHtml(term.label)}</span>
                <span class="why-bar"><span class="why-fill ${term.tone}" style="width:${fill.toFixed(1)}%"></span></span>
                <span class="why-value">${sign}${term.value.toFixed(3)}</span>
                ${term.value > 0 && term.note ? `<span class="why-note">${escapeHtml(term.note)}</span>` : ''}
            </div>`;
    }).join('');

    const semanticRank = positiveInt(why.semantic_rank);
    const hybridRank = positiveInt(why.hybrid_rank);
    const finalRank = positiveInt(why.final_rank);
    const ranks = [
        ['semantic', semanticRank, 'rank by vector similarity alone'],
        ['hybrid', hybridRank, 'rank after the identifier / code / structural bonuses'],
        ['final', finalRank, 'rank shown to you (after the LLM reranker when it ran)'],
    ].map(([name, rank, title], i) => `<span class="rank-step">${i ? '<i class="ph ph-arrow-right"></i>' : ''}<span class="rank-chip" title="${escapeHtml(title)}">${name} <strong>${rank ? '#' + rank : '–'}</strong></span></span>`).join('');

    let moved = '';
    if (why.reranked_by_llm) {
        const delta = hybridRank && finalRank ? hybridRank - finalRank : 0;
        const text = delta > 0 ? `moved up ${delta} by the LLM reranker` : delta < 0 ? `moved down ${-delta} by the LLM reranker` : 'position confirmed by the LLM reranker';
        moved = `<span class="rank-chip llm ${delta > 0 ? 'up' : delta < 0 ? 'down' : ''}" title="The top ${rerankTopK()} hybrid candidates were reordered by the LLM"><i class="ph ${delta > 0 ? 'ph-trend-up' : delta < 0 ? 'ph-trend-down' : 'ph-equals'}"></i> ${text}</span>`;
    } else if (finalRank) {
        moved = `<span class="rank-chip" title="Either no LLM was used (Code Search never uses one) or this chunk was outside the reranked window">not reranked by the LLM</span>`;
    }

    return `
        <div class="why-panel">
            <div class="why-head"><i class="ph ph-chart-bar-horizontal"></i> Why this result
                <span class="why-total" title="similarity ${similarity.toFixed(3)} + bonuses ${bonus.toFixed(3)}">hybrid score <strong>${score.toFixed(3)}</strong></span></div>
            <div class="why-bars">${bars}</div>
            <p class="why-legend">Bars: each term on its own scale (similarity 0–1, names 0–${WHY_SCALE.names}, words 0–${WHY_SCALE.words}, implementation 0–1). Numbers: what the term adds to the hybrid score.</p>
            <div class="why-ranks">${ranks}${moved}</div>
        </div>`;
}

function toggleWhy(item, chunk, button) {
    const slot = item.querySelector('.why-slot');
    if (slot.innerHTML.trim()) {
        slot.innerHTML = '';
        button.classList.remove('active');
        return;
    }
    slot.innerHTML = whyPanelHtml(chunk);
    button.classList.add('active');
}

// ------------------------------------------------------------
// One-line description written at index time by an open code model (it is part of what the
// search embeds); shown without the "This method ..." opener the model likes to use
function summaryHtml(summary) {
    let text = String(summary || '').trim();
    if (!text) return '';
    text = text.replace(/^This (PHP )?(method|function|class|constructor|controller|code|interface|trait|file|section|documentation|test|policy|command|query|usecase|use case)( method)?\s+/i, '');
    text = text.charAt(0).toUpperCase() + text.slice(1);
    return `<div class="source-summary" title="Written when the code was indexed by an open code model (Qwen2.5-Coder-3B) and embedded with it to improve search; not reviewed by a person"><i class="ph ph-sparkle"></i> ${escapeHtml(text)}</div>`;
}

// Impact analysis (GET /api/impact): callers, endpoints, tests, history - no LLM
const impactCache = new Map();
const RISK_STYLES = { high: 'bad', medium: 'warn', low: 'ok' };

async function runImpact(item, chunk, button) {
    const slot = item.querySelector('.tool-slot');
    const params = new URLSearchParams({ file: chunk.file, start_line: chunk.start_line || 1 });
    if (chunk.repo) params.set('repo', chunk.repo);
    const key = params.toString();
    if (impactCache.has(key)) { slot.innerHTML = impactHtml(impactCache.get(key)); return; }
    setBusy(button, true);
    slot.innerHTML = `<div class="tool-result busy"><span class="typing-indicator"><span></span><span></span><span></span></span> Tracing callers, endpoints, tests and history…</div>`;
    try {
        const data = await readJson(await apiFetch(`/api/impact?${params}`));
        impactCache.set(key, data);
        slot.innerHTML = impactHtml(data);
    } catch (error) {
        slot.innerHTML = `<div class="tool-result error">${renderErrorCard(error.message || 'Could not reach the server.', 'Impact analysis failed')}</div>`;
    } finally {
        setBusy(button, false);
    }
}

function codeLink(file, start, end, repo, label) {
    const href = safeUrl(githubUrl(file, start, end, repo));
    return href ? `<a href="${href}" target="_blank" rel="noopener">${label}</a>` : label;
}

function impactHtml(d) {
    const t = d.target || {};
    const repo = d.repo || defaultRepo();
    const name = t.method ? `${t.class || ''}::${t.method}` : (t.class || t.source || 'this code');
    const callers = (d.callers || []).map(c => `<li><span class="pill ${c.certainty === 'certain' ? 'pill-teal' : ''}" title="${c.certainty === 'certain' ? 'A call on $this / self / the class itself, in the same class or one that extends or uses it' : 'A call on a parameter declared with this class as its type'}">${escapeHtml(c.certainty)}</span> ${codeLink(c.file, c.start_line, c.end_line, repo, `${escapeHtml(c.class)}::${escapeHtml(c.method)}`)} <span class="muted">${escapeHtml(c.file)}:${c.start_line}</span></li>`).join('');
    const possible = d.possible_callers ? `<p class="muted">${d.possible_callers} more place${d.possible_callers === 1 ? '' : 's'} call a method with the same name on another object${d.common_name ? ' (a very common method name, so most are unrelated)' : ''}: ${(d.possible_sample || []).slice(0, 4).map(c => `${escapeHtml(c.class)}::${escapeHtml(c.method)}`).join(', ')}${d.possible_callers > 4 ? '…' : ''}</p>` : '';
    const endpoints = (d.endpoints || []).map(e => `<li><span class="http-method ${METHOD_CLASS[e.method] || ''}">${escapeHtml(e.method)}</span> <code>${escapeHtml(e.path)}</code>${e.via ? ` <span class="muted">via ${escapeHtml(e.via)}</span>` : ''}</li>`).join('');
    const tests = (d.tests || []).map(x => `<li>${codeLink(x.file, 1, 1, repo, escapeHtml(x.file.split('/').pop()))} <span class="muted">${x.mentions === 'endpoint' ? `requests ${escapeHtml(x.endpoint || '')}` : x.mentions === 'both' ? 'names the class and the method' : 'names the class'}</span></li>`).join('');
    const h = d.history;
    const commitUrl = (sha) => safeUrl(`${String((indexedRepos()[repo] || {}).url || 'https://github.com/ushahidi/platform').replace(/\/$/, '')}/commit/${sha}`);
    const history = h ? `
        <p>Changed in <strong>${h.commits}</strong> commit${h.commits === 1 ? '' : 's'} from ${escapeHtml(h.first)} to ${escapeHtml(h.last)}; last by ${escapeHtml(h.last_author)}.
        ${(h.top_authors || []).length ? `Top contributors: ${(h.top_authors || []).map(([n, c]) => `${escapeHtml(n)} (${c})`).join(', ')}.` : ''}</p>
        <ul>${(h.recent || []).map(r => `<li><a href="${commitUrl(r.sha)}" target="_blank" rel="noopener"><code>${escapeHtml(r.sha.slice(0, 7))}</code></a> ${escapeHtml(r.date)} · ${escapeHtml(r.author)} · ${escapeHtml(r.subject)}</li>`).join('')}</ul>` : '<p class="muted">No history recorded for this file.</p>';
    const section = (icon, title, count, body, empty) => `
        <div class="impact-section"><h4><i class="ph ${icon}"></i> ${title} <span class="pill">${count}</span></h4>${count ? `<ul>${body}</ul>` : `<p class="muted">${empty}</p>`}</div>`;
    return `
        <div class="tool-result impact-result">
            <div class="tool-meta">
                <span class="tool-title"><i class="ph ph-tree-structure"></i> Impact of changing <code>${escapeHtml(name)}</code></span>
                <span class="meta-chip grounding ${RISK_STYLES[d.risk] || ''}" title="A rule of thumb from the counts below, not a guarantee"><i class="ph ph-gauge"></i> ${escapeHtml(String(d.risk || '?'))} risk</span>
                <span class="spacer"></span>
                <button type="button" class="icon-btn" data-action="close-tool" title="Close"><i class="ph ph-x"></i></button>
            </div>
            <div class="tool-body impact-body">
                <ul class="impact-reasons">${(d.reasons || []).map(r => `<li>${escapeHtml(r)}</li>`).join('')}</ul>
                ${section('ph-arrow-bend-up-left', 'Callers', (d.callers || []).length, callers, 'No certain or likely caller in the index.')}
                ${possible}
                ${section('ph-plugs-connected', 'API endpoints reaching it', (d.endpoints || []).length, endpoints, 'No route leads here directly or through a known caller.')}
                ${section('ph-test-tube', 'Tests', (d.tests || []).length, tests, 'No test file names the class or requests its endpoints.')}
                <div class="impact-section"><h4><i class="ph ph-git-commit"></i> File history</h4>${history}</div>
            </div>
        </div>`;
}

// Explain / Suggest refactor (POST /api/explain, POST /api/refactor)
// ------------------------------------------------------------
function chunkRequestBody(s, model) {
    const body = {};
    if (s.id != null && !s.url) {
        body.chunk_id = String(s.id);
    } else {
        body.file = s.file;
        body.start_line = Number(s.start_line) || 1;
        body.end_line = Number(s.end_line) || body.start_line;
        const repo = s.url ? repoForRepository(s.repository) : s.repo;
        if (repo) body.repo = repo;
    }
    if (model) body.model = model;
    return body;
}

function setBusy(button, busy) {
    button.disabled = busy;
    button.classList.toggle('busy', busy);
}

async function runTool(kind, item, chunk, button) {
    const slot = item.querySelector('.tool-slot');
    const model = currentModel();
    const cacheKey = `${kind}|${chunkIdentity(chunk)}|${model}`;
    if (toolCache.has(cacheKey)) {
        renderToolResult(slot, kind, toolCache.get(cacheKey), true);
        return;
    }
    setBusy(button, true);
    slot.innerHTML = `<div class="tool-result busy"><span class="typing-indicator"><span></span><span></span><span></span></span> ${kind === 'explain' ? 'Asking the LLM to explain this code…' : 'Asking the LLM for a refactor diff…'}</div>`;
    try {
        const response = await apiFetch(`/api/${kind}`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(chunkRequestBody(chunk, model)),
        });
        const data = await readJson(response);
        toolCache.set(cacheKey, data);
        renderToolResult(slot, kind, data, false);
    } catch (error) {
        slot.innerHTML = `<div class="tool-result error">${renderErrorCard(error.message || 'Could not reach the server.', kind === 'explain' ? 'Explain failed' : 'Refactor failed')}</div>`;
    } finally {
        setBusy(button, false);
    }
}

function renderToolResult(slot, kind, data, cached) {
    const meta = `
        <div class="tool-meta">
            <span class="tool-title"><i class="ph ${kind === 'explain' ? 'ph-sparkle' : 'ph-git-diff'}"></i> ${kind === 'explain' ? 'Explanation' : 'Refactor proposal'}</span>
            ${data.llm_model ? `<span class="meta-chip" title="${escapeHtml(data.llm_model)}"><i class="ph ph-robot"></i> ${escapeHtml(String(data.llm_model).split('/').pop())}</span>` : ''}
            ${data.prompt_version ? `<span class="meta-chip" title="Prompt template version"><i class="ph ph-scroll"></i> ${escapeHtml(data.prompt_version)}</span>` : ''}
            ${data.timings && data.timings.generation_ms != null ? `<span class="meta-chip"><i class="ph ph-timer"></i> ${fmtMs(data.timings.generation_ms)}</span>` : ''}
            ${cached ? '<span class="meta-chip" title="Shown from this page’s cache, no new LLM call">cached</span>' : ''}
            <span class="spacer"></span>
            ${kind === 'explain'
                ? '<button type="button" class="icon-btn" data-action="copy-explanation"><i class="ph ph-copy"></i> Copy</button>'
                : '<button type="button" class="icon-btn" data-action="copy-diff"><i class="ph ph-copy"></i> Copy diff</button>'}
            <button type="button" class="icon-btn" data-action="close-tool" title="Close"><i class="ph ph-x"></i></button>
        </div>`;

    let body;
    if (kind === 'explain') {
        body = `<div class="markdown-body tool-body">${renderMarkdown(data.explanation)}</div>`;
    } else {
        body = `
            ${data.rationale ? `<div class="markdown-body tool-body">${renderMarkdown(data.rationale)}</div>` : ''}
            <pre class="source-code diff-code"><code class="language-diff">${escapeHtml(data.diff)}</code></pre>
            <p class="tool-note"><i class="ph ph-info"></i> A proposal, not an applied change: review it against the file before using it.</p>`;
    }
    slot.innerHTML = `<div class="tool-result ${kind}">${meta}${body}</div>`;
    highlightCode(slot);
}

function copyAnswer(button) {
    const card = button.closest('.msg-content');
    const text = Array.from(card.querySelectorAll('[data-copy]')).map(el => el.innerText).join('\n\n');
    copyText(text, button, '<i class="ph ph-copy"></i> Copy');
}

// ------------------------------------------------------------
// Diagrams
// ------------------------------------------------------------
// Mermaid must measure text while drawing, which fails inside a hidden
// element. So draw with mermaid.render() (its own temporary element),
// then insert the finished SVG and show the card.
let diagramCounter = 0;

async function renderDiagram(container, candidates) {
    const containerEl = container.querySelector('.diagram-container');
    const mermaidEl = container.querySelector('.mermaid');

    if (!window.mermaid) {
        console.warn('Mermaid library did not load - diagram not shown');
        containerEl.remove();
        return;
    }

    // "strict" stops LLM-generated diagrams from running scripts
    mermaid.initialize({ startOnLoad: false, theme: currentTheme() === 'light' ? 'neutral' : 'dark', securityLevel: 'strict' });

    for (const candidate of candidates) {
        if (!candidate) continue;

        // The LLM sometimes wraps the code in ```mermaid fences anyway
        const code = String(candidate)
            .replace(/^\s*```(?:mermaid)?\s*/i, '')
            .replace(/\s*```\s*$/, '')
            .trim();

        const id = 'diagram-svg-' + (++diagramCounter);
        try {
            const { svg } = await mermaid.render(id, code);
            mermaidEl.innerHTML = svg;   // securityLevel 'strict' already sanitized it
            containerEl.style.display = 'block';
            return;
        } catch (e) {
            console.warn('Mermaid diagram could not be rendered, trying backup', e);
            document.getElementById('d' + id)?.remove();
            document.getElementById(id)?.remove();
        }
    }

    // Neither the LLM diagram nor the backup could be drawn
    containerEl.remove();
}

function openDiagramModal(button) {
    const svg = button.closest('.diagram-container').querySelector('.mermaid').innerHTML;
    const modal = $('diagramModal');
    modal.querySelector('.modal-body').innerHTML = svg;
    modal.classList.remove('hidden');
}

function closeDiagramModal() {
    const modal = $('diagramModal');
    modal.classList.add('hidden');
    modal.querySelector('.modal-body').innerHTML = '';
}

window.toggleSources = function (header) {
    const list = header.nextElementSibling;
    const caret = header.querySelector('.caret');
    list.classList.toggle('hidden');
    const open = !list.classList.contains('hidden');
    caret.style.transform = open ? 'rotate(180deg)' : 'rotate(0deg)';
    header.setAttribute('aria-expanded', String(open));
};

// ------------------------------------------------------------
// Code Search: Sourcegraph (the local index serves Ask and /api/search)
// and rendered independently so the local results never wait for the network
// ------------------------------------------------------------
function sourcegraphEnabled() {
    const toggle = $('sourcegraphToggle');
    return toggle ? toggle.checked : true;
}

// The panel's "off" state (switch off, remembered in this browser)
function showSourcegraphOff() {
    $('sourcegraphMeta').innerHTML = '';
    $('sourcegraphQuery').innerHTML = '';
    releaseChunks($('sourcegraphResults'));
    $('sourcegraphResults').innerHTML = `<div class="empty-state"><i class="ph ph-wifi-slash"></i>Sourcegraph is off. Flip the switch to query sourcegraph.com again, or use Ask for plain-English questions.</div>`;
}

function restoreSourcegraphToggle() {
    const toggle = $('sourcegraphToggle');
    if (!toggle) return;
    try { toggle.checked = localStorage.getItem(SOURCEGRAPH_KEY) !== 'off'; } catch (e) { /* storage unavailable */ }
    toggle.addEventListener('change', () => {
        try { localStorage.setItem(SOURCEGRAPH_KEY, toggle.checked ? 'on' : 'off'); } catch (e) { /* ignore */ }
        $('sourcegraphPanel').classList.toggle('disabled', !toggle.checked);
        if (!toggle.checked) {
            showSourcegraphOff();
        } else if ($('codeSearchInput').value.trim()) {
            runSourcegraphSearch($('codeSearchInput').value.trim(), $('codeSearchK').value);
        }
    });
    $('sourcegraphPanel').classList.toggle('disabled', !toggle.checked);
    if (!toggle.checked) showSourcegraphOff();
}

function runCodeSearch() {
    const query = $('codeSearchInput').value.trim();
    const k = $('codeSearchK').value;
    if (!query) return;
    // The local-index column left the page on 2026-10-27 (Ask and /api/search keep the local search)
    if (sourcegraphEnabled()) {
        runSourcegraphSearch(query, k);
    } else {
        showSourcegraphOff();
    }
}

// Each search bumps its counter; a reply that arrives after a newer search
// started is dropped, so a slow answer never overwrites a newer one
let sourcegraphSeq = 0;

// Sourcegraph response = { question, formulation: {intent, identifiers, keywords, phrases, file, queries},
//   attempts: [{query, match_count}], query, results: [{file, repository, start_line, end_line, class,
//   method, type, content, url, matches?}], match_count, duration_ms, limit_hit, skipped, url, warning }
async function runSourcegraphSearch(query, k) {
    const meta = $('sourcegraphMeta');
    const box = $('sourcegraphQuery');
    const list = $('sourcegraphResults');
    const seq = ++sourcegraphSeq;
    meta.innerHTML = `<span class="typing-indicator"><span></span><span></span><span></span></span> Asking Sourcegraph… (the public instance can take a while when throttled)`;
    box.innerHTML = '';
    const started = performance.now();
    try {
        const params = new URLSearchParams({ q: query, k });
        const data = await readJson(await apiFetch(`/api/sourcegraph?${params}`));
        // dropped when a newer search started or the switch was turned off meanwhile
        if (seq !== sourcegraphSeq || !sourcegraphEnabled()) return;
        const ms = Math.round(performance.now() - started);
        const results = data.results || [];
        const formulation = data.formulation || {};
        const attempts = data.attempts || [];
        const openUrl = safeUrl(data.url);

        meta.innerHTML = `<span class="meta-chip strong"><i class="ph ph-graph"></i> ${results.length} shown · ${fmtNum(data.match_count)} match${data.match_count === 1 ? '' : 'es'}</span>
                          <span class="meta-chip" title="time reported by the Sourcegraph server for the winning query"><i class="ph ph-timer"></i> server ${fmtMs(data.duration_ms)}</span>
                          <span class="meta-chip" title="round trip from this page"><i class="ph ph-globe"></i> total ${fmtMs(ms)}</span>
                          ${data.limit_hit ? '<span class="meta-chip" title="Sourcegraph stopped early at the requested count">limit hit</span>' : ''}
                          ${openUrl ? `<a class="meta-chip link" href="${openUrl}" target="_blank" rel="noopener" title="Run the same query on the Sourcegraph web UI"><i class="ph ph-arrow-square-out"></i> Open in Sourcegraph</a>` : ''}`;

        box.innerHTML = `
            <div class="sg-query-head"><span class="k">Formulated query</span>${formulation.intent ? `<span class="tag tag-violet" title="Detected intent: definition = type:symbol, usage = content search, path = type:path">${escapeHtml(formulation.intent)}</span>` : ''}</div>
            <code class="sg-query-text">${escapeHtml(data.query || '')}</code>
            ${attempts.length > 1 ? `<details class="sg-attempts"><summary>${attempts.length} queries tried (fallbacks until one matched)</summary><ol>${attempts.map(a => `<li class="${a.query === data.query ? 'used' : ''}"><code>${escapeHtml(a.query)}</code><span>${fmtNum(a.match_count)} match${a.match_count === 1 ? '' : 'es'}</span></li>`).join('')}</ol></details>` : ''}
            ${(formulation.identifiers || []).length || (formulation.keywords || []).length ? `<div class="sg-terms">${(formulation.identifiers || []).map(t => `<span class="term id" title="identifier found in the question">${escapeHtml(t)}</span>`).join('')}${(formulation.keywords || []).map(t => `<span class="term" title="keyword">${escapeHtml(t)}</span>`).join('')}</div>` : ''}`;

        let html = '';
        if (data.warning) {
            html += `<div class="info-card warning-card"><div class="card-header warning-header"><i class="ph ph-warning-circle"></i> Sourcegraph note</div><div class="card-body">${escapeHtml(data.warning)}</div></div>`;
        }
        if (results.length) {
            html += results.map((s, i) => sourceItemHtml(s, i + 1, { actions: true, why: false, external: true })).join('');
        } else if (!data.warning) {
            html += `<div class="empty-state"><i class="ph ph-graph"></i>No Sourcegraph match for these queries.</div>`;
        }
        releaseChunks(list);
        list.innerHTML = html;
        highlightCode(list);
    } catch (error) {
        if (seq !== sourcegraphSeq || !sourcegraphEnabled()) return;
        meta.innerHTML = '';
        releaseChunks(list);
        list.innerHTML = `<div class="info-card warning-card"><div class="card-header warning-header"><i class="ph ph-wifi-slash"></i> Sourcegraph unavailable</div><div class="card-body">${escapeHtml(error.message)}<br><small>Flip the switch above to stop asking Sourcegraph; Ask still searches the local index.</small></div></div>`;
    }
}

// ------------------------------------------------------------
// History: saved in localStorage so it survives a page refresh.
// Wrapped in try/catch because storage can be unavailable.
// ------------------------------------------------------------
const HISTORY_KEY = 'drih-chat-history-v1';
const HISTORY_LIMIT = 100;

function loadSavedHistory() {
    try {
        const saved = JSON.parse(localStorage.getItem(HISTORY_KEY) || '[]');
        return Array.isArray(saved) ? saved : [];
    } catch (e) {
        return [];
    }
}

function saveHistoryEntry(question, answer) {
    try {
        const saved = loadSavedHistory();
        saved.push({ question, answer, time: new Date().toISOString() });
        localStorage.setItem(HISTORY_KEY, JSON.stringify(saved.slice(-HISTORY_LIMIT)));
    } catch (e) {
        console.warn('Could not save chat history', e);
    }
}

function addToHistory(question, answer) {
    saveHistoryEntry(question, answer);
    renderHistoryItem(question, answer, new Date().toISOString());
}

function renderHistoryItem(question, answer, time) {
    const historyList = $('chatHistoryList');
    const emptyState = historyList.querySelector('.empty-state');
    if (emptyState) emptyState.remove();

    const when = time ? new Date(time).toLocaleString() : '';
    const item = document.createElement('div');
    item.className = 'history-item';
    item.innerHTML = `
        <div class="history-item-q" style="cursor: pointer;" data-action="toggle-history" role="button" tabindex="0" aria-expanded="false">
            <i class="ph ph-user"></i> ${escapeHtml(question)}
            <span class="history-time">${escapeHtml(when)}</span>
            <i class="ph ph-caret-down"></i>
        </div>
        <div class="history-item-a hidden" style="margin-top: 0.8rem; padding-top: 0.8rem; border-top: 1px solid var(--border);">
            <i class="ph ph-robot"></i>
            <div style="flex: 1;" class="markdown-body">${renderMarkdown(answer)}</div>
        </div>`;
    historyList.prepend(item);
    updateHistoryCount();
}

function updateHistoryCount() {
    const n = document.querySelectorAll('#chatHistoryList .history-item').length;
    $('historyCount').textContent = `${n} saved`;
    const nav = $('navHistoryCount');
    if (nav) nav.textContent = String(n);
}

function clearHistory() {
    try { localStorage.removeItem(HISTORY_KEY); } catch (e) { /* ignore */ }
    $('chatHistoryList').innerHTML = '<div class="empty-state"><i class="ph ph-clock-counter-clockwise"></i>No questions asked yet. Start on the Ask tab.</div>';
    updateHistoryCount();
    showToast('History cleared', 'ph-trash');
}

// ------------------------------------------------------------
// Init
// ------------------------------------------------------------
const PLACEHOLDERS = [
    'Ask anything about the indexed code…',
    'Where is an incoming SMS report parsed?',
    'How does the V5 posts API check permissions?',
    'What does the UpdateUsecase do?',
    'Which data source plugins exist?',
];

// The page's buttons. The server's Content-Security-Policy blocks inline
// event-handler attributes (onclick and the like), so every control is
// wired here; generated markup uses data-action and the delegated handler.
function wireControls() {
    document.querySelectorAll('.tab-btn[data-tab]').forEach(btn => btn.addEventListener('click', () => switchTab(btn.dataset.tab)));
    $('brandLink').addEventListener('click', (e) => { e.preventDefault(); switchTab('home'); });
    $('themeToggle').addEventListener('click', toggleTheme);
    $('newChatBtn').addEventListener('click', newChat);
    $('askSendBtn').addEventListener('click', askQuestion);
    $('codeSearchSendBtn').addEventListener('click', runCodeSearch);
    $('catalogFilter').addEventListener('input', renderCatalog);
    $('catalogVersion').addEventListener('change', renderCatalog);
    $('catalogMethod').addEventListener('change', renderCatalog);
    $('clearHistoryBtn').addEventListener('click', clearHistory);
    $('diagramModal').addEventListener('click', closeDiagramModal);
    document.querySelectorAll('.qcard[data-question]').forEach(card => card.addEventListener('click', () => askSuggestion(card.dataset.question)));
}

document.addEventListener('DOMContentLoaded', () => {
    loadAccessToken();
    wireControls();
    applyTheme(currentTheme());
    loadStats();
    restoreSourcegraphToggle();

    // Restore saved history (oldest first, so the newest ends up on top)
    loadSavedHistory().forEach(entry => renderHistoryItem(entry.question, entry.answer, entry.time));
    updateHistoryCount();

    $('searchInput').addEventListener('keypress', (e) => { if (e.key === 'Enter') askQuestion(); });
    $('codeSearchInput').addEventListener('keypress', (e) => { if (e.key === 'Enter') runCodeSearch(); });
    $('conceptFilter').addEventListener('input', filterConcepts);
    $('investigateBtn').addEventListener('click', () => runInvestigation());
    $('incidentInput').addEventListener('keydown', (e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) runInvestigation(); });
    document.querySelectorAll('#investigate [data-incident]').forEach(chip => chip.addEventListener('click', () => runInvestigation(chip.dataset.incident)));

    // Rotate example questions in the empty, unfocused search box (not
    // once a conversation is running: the placeholder then says "follow-up")
    let placeholderIndex = 0;
    setInterval(() => {
        const input = $('searchInput');
        if (document.activeElement === input || input.value || chatTurns.length) return;
        placeholderIndex = (placeholderIndex + 1) % PLACEHOLDERS.length;
        input.placeholder = PLACEHOLDERS[placeholderIndex];
    }, 3500);

    // Test Dataset questions are clickable
    document.querySelectorAll('.dataset-list li').forEach(li => {
        li.addEventListener('click', () => {
            switchTab('home');
            fillSearch(li.innerText.trim());
            askQuestion();
        });
    });

    // Keyboard: "/" or Ctrl/Cmd+K focuses the active search box, Esc closes the diagram
    document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') closeDiagramModal();
        const typing = ['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement.tagName);
        const wantsFocus = (e.key === '/' && !typing) || (e.key.toLowerCase() === 'k' && (e.metaKey || e.ctrlKey));
        if (wantsFocus) {
            e.preventDefault();
            const active = document.querySelector('.tab-content.active');
            (active && active.id === 'codesearch' ? $('codeSearchInput') : $('searchInput')).focus();
        }
    });
});
