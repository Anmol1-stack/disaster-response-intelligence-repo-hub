// Disaster Response Intelligence Repo Hub — frontend
// Talks to:  POST /api/ask   GET /api/search   GET /api/sourcegraph
//            POST /api/explain   POST /api/refactor   GET /api/stats

const USHAHIDI_REPO = 'https://github.com/ushahidi/platform';
const THEME_KEY = 'drih-theme';
const SOURCEGRAPH_KEY = 'drih-sourcegraph';      // 'off' = do not call sourcegraph.com
const ACCESS_TOKEN_KEY = 'drih-access-token';    // the server's HUB_ACCESS_TOKEN, once the user gave it
const REPO_KEY = 'drih-repo';                    // the code base picked in the sidebar (only with the picker switched on)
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
let repoList = null;        // GET /api/repos, loaded only when the picker is on
let placeholders = null;    // the picked repository's rotating search examples (null = the built-in list)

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
// Features the server hides on the page (<body data-hidden="...">, config.UI_HIDDEN_FEATURES):
// the CSS hides their tabs; the scripts avoid opening them
function hiddenFeatures() {
    return new Set(String(document.body.dataset.hidden || '').split(/\s+/).filter(Boolean));
}

function switchTab(tabId) {
    document.querySelectorAll('.tab-content').forEach(tab => tab.classList.toggle('active', tab.id === tabId));
    document.querySelectorAll('.tab-btn').forEach(btn => btn.classList.toggle('active', btn.dataset.tab === tabId));
    if (tabId === 'catalog') loadCatalog();
    if (tabId === 'concepts') {
        // with the explanation pages hidden the tab is the Connections view only
        if (hiddenFeatures().has('concept-explanations')) setConceptView('graph');
        else loadConcepts();
    }
    if (tabId === 'scenarios') loadScenarios();
    else pauseScenarioInPlace();
    if (tabId === 'assistants') loadAssistants();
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

        // the page works on one repository at a time: the default one (Ushahidi), or the picked one when the picker is on
        const shownChunks = (repos[selectedRepo()] || {}).chunks ?? appStats.chunks;
        setText('statChunks', fmtNum(shownChunks) + ' chunks');
        setText('statModel', (appStats.default_model || appStats.llm_model || '').split('/').pop() || '–');
        setText('statStore', appStats.vector_store || 'chroma');
        setText('statCommit', ((repos[selectedRepo()] || {}).commit || appStats.ushahidi_commit || '').slice(0, 8));

        const sgHost = $('sourcegraphHost');
        if (sgHost && appStats.sourcegraph) {
            sgHost.textContent = String(appStats.sourcegraph.url || '').replace(/^https?:\/\//, '') || 'sourcegraph.com';
            sgHost.title = `${appStats.sourcegraph.repo || ''} @ ${String(appStats.sourcegraph.rev || '').slice(0, 12)}`;
        }

        fillModelSelect(appStats.models || [], appStats.default_model);
        if (appStats.repo_picker) loadRepos();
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

// ------------------------------------------------------------
// Repository picker (off unless the server says repo_picker: true)
// ------------------------------------------------------------
// Without the picker the page works on the default repository (Ushahidi)
// exactly as before; the API and CLI take ?repo= either way. With it, the
// sidebar offers every visible indexed repository, the choice is kept in
// this browser, every request carries it, and the Ask cards, incident
// examples, Repository tab and Test Dataset tab follow the choice.
function pickerOn() {
    return Boolean(appStats && appStats.repo_picker);
}

function visibleRepos() {
    return Object.entries(indexedRepos()).filter(([, info]) => !info.hidden && (info.chunks || 0) > 0).map(([name]) => name);
}

function selectedRepo() {
    if (!pickerOn()) return defaultRepo();
    let picked = '';
    try { picked = localStorage.getItem(REPO_KEY) || ''; } catch (e) { picked = ''; }
    return visibleRepos().includes(picked) ? picked : defaultRepo();
}

// `url` with the picked repository added, when the picker is on
function withRepo(url) {
    if (!pickerOn()) return url;
    return url + (url.includes('?') ? '&' : '?') + 'repo=' + encodeURIComponent(selectedRepo());
}

function currentRepoInfo() {
    return ((repoList && repoList.repos) || []).find(r => r.name === selectedRepo()) || null;
}

async function loadRepos() {
    try {
        repoList = await readJson(await apiFetch('/api/repos'));
    } catch (error) {
        return;   // the picker is an extra: the page keeps working on the default repository
    }
    const select = $('repoSelect');
    const names = visibleRepos();
    const shown = (repoList.repos || []).filter(r => names.includes(r.name));
    if (!select || shown.length < 2) return;
    select.innerHTML = shown.map(r => `<option value="${escapeHtml(r.name)}" title="${escapeHtml(r.url || '')}">${escapeHtml(r.label || r.name)}</option>`).join('');
    select.value = selectedRepo();
    select.onchange = () => onRepoChange(select.value);
    $('repoPicker').classList.remove('hidden');
    document.querySelector('.brand-text strong').textContent = 'Disaster Response AI';
    applyRepo();
}

function onRepoChange(name) {
    try { localStorage.setItem(REPO_KEY, name); } catch (e) { /* storage unavailable */ }
    resetRepoCaches();
    newChat();
    applyRepo();
    const active = document.querySelector('.tab-content.active');
    if (active) switchTab(active.id);
    if (!$('codeMapView').classList.contains('hidden')) loadCodeMap();
}

// everything loaded for the previous repository is stale
function resetRepoCaches() {
    conceptOutline = null; conceptDetails.clear();
    $('conceptMap').innerHTML = ''; $('conceptMeta').innerHTML = '';
    scenarioList = null; scenarioCache.clear(); stopScenarioPlay();
    Object.assign(scn, { id: null, version: 0, step: 0, compare: false });
    $('scenarioPicker').innerHTML = ''; $('scenarioPlayer').innerHTML = '';
    catalogData = null; catalogChunks.clear(); exampleCache.clear();
    $('catalogList').innerHTML = ''; $('navCatalogCount').textContent = '–';
    Object.assign(codeMap, { data: null, view: 'concepts', concept: null, file: null });
    codeMap.concepts.clear(); codeMap.files.clear();
    $('codeMapCanvas').innerHTML = ''; $('codeMapPanel').innerHTML = ''; $('codeMapCrumbs').innerHTML = '';
    impactCache.clear(); toolCache.clear();
}

// the parts of the page written for one repository, redrawn from its "about" data
function applyRepo() {
    const info = currentRepoInfo();
    if (!info) return;
    const about = info.about || {};
    const grad = document.querySelector('#chatHeader h1 .grad');
    if (grad) grad.textContent = about.short || info.label;
    const link = $('sidebarRepoLink');
    if (link && safeUrl(info.url)) {
        link.href = safeUrl(info.url); link.title = `${info.label} on GitHub`;
        link.querySelector('span').textContent = about.short || info.label;
    }
    placeholders = (about.search_examples && about.search_examples.length) ? ['Ask anything about the indexed code…', ...about.search_examples] : null;
    const input = $('searchInput');
    if (document.activeElement !== input && !input.value && !chatTurns.length) input.placeholder = currentPlaceholders()[0];
    if (about.sample_questions && about.sample_questions.length) renderQcards(about.sample_questions);
    if (about.incidents && about.incidents.length) renderIncidents(about.incidents);
    if (about.code_map_examples) $('codeMapSearch').placeholder = `Find a class or file: ${about.code_map_examples}…`;
    // Code Search speaks about the selected code base: its name and names that exist in it
    setText('codeSearchRepoName', about.short || info.label);
    $('codeSearchInput').placeholder = `e.g. ${about.code_search_examples || about.code_map_examples || 'a class, function or file name'}`;
    renderRepoTab(info);
    renderDatasetTab(info.name);
    setText('statChunks', fmtNum(info.chunks || 0) + ' chunks');
    setText('statCommit', (info.commit || '').slice(0, 8));
}

function currentPlaceholders() {
    return placeholders || PLACEHOLDERS;
}

function renderQcards(items) {
    $('questionGrid').innerHTML = items.map(q => `
        <button class="qcard" data-question="${escapeHtml(q.question)}">
            <span class="qcard-icon ${escapeHtml(q.color || 'amber')}"><i class="ph ${escapeHtml(q.icon || 'ph-chat-circle-dots')}"></i></span>
            <span class="qcard-cat">${escapeHtml(q.category || '')}</span>
            <span class="qcard-q">${escapeHtml(q.short || q.question)}</span>
            <i class="ph ph-arrow-up-right qcard-arrow"></i>
        </button>`).join('');
}

function renderIncidents(items) {
    $('incidentChips').innerHTML = items.map(i => `<button type="button" class="chip-btn" data-incident="${escapeHtml(i.text)}">${escapeHtml(i.label)}</button>`).join('');
    $('incidentInput').placeholder = `e.g. ${items[0].text}`;
}

function renderRepoTab(info) {
    const about = info.about || {};
    const href = safeUrl(info.url);
    const card = (h) => `<div class="info-card repo-grid-card"><i class="ph ${escapeHtml(h.icon || 'ph-folder')}" style="color: ${escapeHtml(h.color || '#60a5fa')};"></i><h4>${escapeHtml(h.title)}</h4><p>${escapeHtml(h.text)}</p></div>`;
    const flow = (about.flow || []).map(f => `<div class="info-card repo-flow-card" style="border-color: ${escapeHtml(f.color || '#60a5fa')}80;"><i class="ph ${escapeHtml(f.icon || 'ph-arrow-right')}" style="color: ${escapeHtml(f.color || '#60a5fa')};"></i><div><h4>${escapeHtml(f.title)}</h4><p>${escapeHtml(f.text)}</p></div></div>`)
        .join('<i class="ph ph-arrow-down repo-flow-arrow"></i>');
    $('repoTab').innerHTML = `
        <div class="repo-about-header" style="text-align: center; margin-bottom: 3rem; border-bottom: 1px solid var(--border); padding-bottom: 2rem;">
            <i class="ph ph-globe" style="color: #fbbf24; font-size: 2.5rem; margin-bottom: 0.5rem;"></i>
            <h2 style="font-size: 1.8rem; margin-bottom: 0.3rem;">${escapeHtml(info.label)}</h2>
            <p style="color: var(--text-muted); font-size: 0.95rem; margin-bottom: 1rem;">${escapeHtml(about.tagline || '')}</p>
            <p style="font-weight: 500; font-size: 1.05rem;">${escapeHtml(about.summary || '')}</p>
            <p class="muted small" style="margin-top: 0.8rem;">${escapeHtml((info.languages || []).join(', '))} · ${fmtNum(info.chunks || 0)} indexed chunks · commit ${escapeHtml((info.commit || '').slice(0, 10))}</p>
        </div>
        ${(about.highlights || []).length ? `<h3 style="margin-bottom: 1.2rem; font-size: 1.2rem;">What does this repository contain?</h3><div class="repo-grid">${about.highlights.map(card).join('')}</div>` : ''}
        ${flow ? `<h3 style="margin: 3rem 0 1.2rem 0; font-size: 1.2rem;">How does ${escapeHtml(about.short || info.label)} work?</h3><div class="repo-flow">${flow}</div>` : ''}
        ${href ? `<div style="margin-top: 3rem; text-align: center;"><a href="${href}" target="_blank" rel="noopener" class="repo-link" style="padding: 0.7rem 1.3rem; background: var(--surface); border-radius: 10px; border: 1px solid var(--border); color: var(--text);"><i class="ph ph-github-logo" style="font-size: 1.2rem;"></i> View Source on GitHub</a></div>` : ''}`;
}

const DATASET_ICONS = ['ph-blueprint', 'ph-plugs-connected', 'ph-shield-check', 'ph-path', 'ph-database', 'ph-gear-six', 'ph-bell', 'ph-flask'];
const DATASET_COLORS = ['#60a5fa', '#a78bfa', '#f472b6', '#4ade80', '#fbbf24', '#2dd4bf', '#fb923c', '#e879f9'];

async function renderDatasetTab(repo) {
    const box = $('datasetTab');
    let data;
    try {
        data = await readJson(await apiFetch(`/api/questions?${new URLSearchParams({ repo })}`));
    } catch (error) {
        box.innerHTML = `<div class="page-head"><h2>Test Dataset</h2></div>${renderErrorCard(error.message || 'No benchmark for this repository yet.', 'No benchmark')}`;
        return;
    }
    if (repo !== selectedRepo()) return;   // the user switched again meanwhile
    box.innerHTML = `
        <div class="page-head"><h2>Test Dataset</h2><span class="pill pill-amber">${fmtNum(data.count)} questions · ground truth</span></div>
        <p class="subtitle">The benchmark used by <code>evaluate.py</code> (<code>${escapeHtml(data.file)}</code>). Every question has verified answer files in ${escapeHtml(currentRepoInfo() ? currentRepoInfo().label : repo)}; click one to ask it.</p>
        <div class="dataset-grid">${(data.categories || []).map((c, i) => `
            <div class="question-category">
                <h3><i class="ph ${DATASET_ICONS[i % DATASET_ICONS.length]}" style="color: ${DATASET_COLORS[i % DATASET_COLORS.length]};"></i> ${escapeHtml(c.name)}</h3>
                <ul class="dataset-list">${c.questions.map(q => `<li>${escapeHtml(q.question)}</li>`).join('')}</ul>
            </div>`).join('')}
        </div>`;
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
            body: JSON.stringify({ incident, use_ai: useAi, model: currentModel() || undefined, repo: pickerOn() ? selectedRepo() : undefined }),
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
        conceptOutline = await readJson(await apiFetch(withRepo('/api/concepts')));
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
            detail = await readJson(await apiFetch(withRepo(`/api/concepts/${encodeURIComponent(id)}`)));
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
// Scenarios (GET /api/scenarios, GET /api/scenarios/{id}): real stories followed step by step through the code, no AI
// ------------------------------------------------------------
const LAYER_COLORS = { entry: 'var(--blue)', check: 'var(--orange)', logic: 'var(--violet)', store: 'var(--teal)', after: 'var(--pink)', reply: 'var(--green)' };
const SCENARIO_PLAY_MS = 6000;
let scenarioList = null;
const scenarioCache = new Map();
const scn = { id: null, version: 0, step: 0, compare: false, timer: null };

async function loadScenarios() {
    if (scenarioList) return;
    try {
        scenarioList = await readJson(await apiFetch(withRepo('/api/scenarios')));
        const first = (scenarioList.scenarios || [])[0];
        renderScenarioPicker();
        if (first) openScenario(first.id);
    } catch (error) {
        $('scenarioPicker').innerHTML = renderErrorCard(error.message || 'Could not load the scenarios.', 'Scenarios unavailable');
    }
}

function renderScenarioPicker() {
    $('scenarioPicker').innerHTML = (scenarioList.scenarios || []).map(s => {
        const versions = s.versions || [];
        const meta = versions.length > 1
            ? `${versions.map(v => `${escapeHtml(v.label.split(' (')[0])}: ${v.steps} steps`).join(' · ')}`
            : `${(versions[0] || {}).steps || 0} steps`;
        return `
            <button type="button" class="scenario-card${s.id === scn.id ? ' active' : ''}" data-action="scenario-open" data-id="${escapeHtml(s.id)}">
                <span class="scenario-icon"><i class="ph ${escapeHtml(s.icon || 'ph-path')}"></i></span>
                <span class="scenario-card-text">
                    <span class="scenario-card-title">${escapeHtml(s.title)}</span>
                    <span class="scenario-card-actor">${escapeHtml(s.actor)}</span>
                    <span class="scenario-card-meta">${meta}${s.compare ? ' · <i class="ph ph-arrows-left-right"></i> compare' : ''}</span>
                </span>
            </button>`;
    }).join('');
}

async function openScenario(id) {
    stopScenarioPlay();
    Object.assign(scn, { id, version: 0, step: 0, compare: false });
    renderScenarioPicker();
    if (!scenarioCache.has(id)) {
        $('scenarioPlayer').innerHTML = `<div class="tool-result busy"><span class="typing-indicator"><span></span><span></span><span></span></span> Opening the story…</div>`;
        try {
            scenarioCache.set(id, await readJson(await apiFetch(withRepo(`/api/scenarios/${encodeURIComponent(id)}`))));
        } catch (error) {
            $('scenarioPlayer').innerHTML = renderErrorCard(error.message || 'Could not open this scenario.', 'Scenario unavailable');
            return;
        }
    }
    renderScenario();
}

function scenarioSteps() {
    const d = scenarioCache.get(scn.id);
    return ((d && d.versions || [])[scn.version] || {}).steps || [];
}

function renderScenario() {
    const d = scenarioCache.get(scn.id);
    if (!d) return;
    const versions = d.versions || [];
    const v = versions[scn.version] || versions[0] || { steps: [] };
    const switcher = versions.length > 1 || d.compare ? `
        <div class="segmented" role="tablist" aria-label="Which version of the code">
            ${versions.map((x, i) => `<button type="button" role="tab" class="seg-btn${!scn.compare && i === scn.version ? ' active' : ''}" data-action="scenario-version" data-index="${i}">${escapeHtml(x.label)}</button>`).join('')}
            ${d.compare ? `<button type="button" role="tab" class="seg-btn${scn.compare ? ' active' : ''}" data-action="scenario-compare"><i class="ph ph-arrows-left-right"></i> Compare</button>` : ''}
        </div>` : '';
    $('scenarioPlayer').innerHTML = `
        <div class="scenario-head">
            <span class="scenario-icon big"><i class="ph ${escapeHtml(d.icon || 'ph-path')}"></i></span>
            <div class="scenario-head-text">
                <h3>${escapeHtml(d.title)}</h3>
                <p class="scenario-story">${escapeHtml(d.story)}</p>
            </div>
        </div>
        ${switcher}
        ${v.note && !scn.compare ? `<p class="scenario-note"><i class="ph ph-info"></i> ${escapeHtml(v.note)}</p>` : ''}
        ${scn.compare ? scenarioCompareHtml(d) : scenarioStepsHtml(d, v)}`;
    highlightCode($('scenarioPlayer'));
}

function scenarioStepsHtml(d, v) {
    const steps = v.steps || [];
    if (!steps.length) return '<div class="empty-state"><i class="ph ph-path"></i>No steps.</div>';
    const i = Math.min(scn.step, steps.length - 1);
    const layers = d.layers || {};
    const rail = steps.map((x, k) => `<button type="button" class="rail-dot${k === i ? ' current' : ''}${k < i ? ' done' : ''}" style="--c: ${LAYER_COLORS[x.layer] || 'var(--accent)'}" data-action="scenario-step" data-index="${k}" title="${escapeHtml(`${k + 1}. ${x.title}`)}" aria-label="${escapeHtml(`Step ${k + 1}: ${x.title}`)}">${k + 1}</button>`).join('<span class="rail-line"></span>');
    return `
        <div class="scenario-rail" role="tablist" aria-label="Steps">${rail}</div>
        ${scenarioStepHtml(steps[i], i, steps.length, layers, d.repo)}
        <div class="scenario-nav">
            <button type="button" class="chip-btn" data-action="scenario-prev" ${i === 0 ? 'disabled' : ''}><i class="ph ph-arrow-left"></i> Back</button>
            <button type="button" class="chip-btn play" data-action="scenario-play" title="Move to the next step every ${SCENARIO_PLAY_MS / 1000} seconds"><i class="ph ${scn.timer ? 'ph-pause' : 'ph-play'}"></i> ${scn.timer ? 'Pause' : 'Play the story'}</button>
            <button type="button" class="chip-btn next" data-action="scenario-next" ${i === steps.length - 1 ? 'disabled' : ''}>Next <i class="ph ph-arrow-right"></i></button>
        </div>
        <div class="scenario-legend">${Object.entries(layers).map(([k, label]) => `<span style="--c: ${LAYER_COLORS[k] || 'var(--accent)'}"><i></i>${escapeHtml(label)}</span>`).join('')}</div>`;
}

function scenarioStepHtml(s, i, total, layers, repo) {
    repo = repo || defaultRepo();
    const href = safeUrl(githubUrl(s.file, s.start_line, s.end_line, repo));
    const r = s.route_info;
    const routeHref = r ? safeUrl(githubUrl(r.file, r.line, r.line, repo)) : '';
    const route = r ? `
        <div class="scenario-route">
            <span class="http-method ${METHOD_CLASS[r.method] || ''}">${escapeHtml(r.method)}</span>
            <code>/api${escapeHtml(r.path)}</code>
            ${middlewareChips(r.middleware)}
            ${routeHref ? `<a class="source-link" href="${routeHref}" target="_blank" rel="noopener" title="Where the route is declared: ${escapeHtml(r.file)}:${r.line}"><i class="ph ph-signpost"></i> Route</a>` : ''}
        </div>` : '';
    const lines = s.start_line ? ` · L${s.start_line}${s.end_line > s.start_line ? `-${s.end_line}` : ''}` : '';
    return `
        <article class="scenario-step${scn.timer ? ' playing' : ''}" style="--c: ${LAYER_COLORS[s.layer] || 'var(--accent)'}; --play: ${SCENARIO_PLAY_MS}ms" data-file="${escapeHtml(s.file)}" data-start="${Number(s.start_line) || 1}" data-repo="${escapeHtml(repo)}" data-symbol="${escapeHtml(s.symbol)}">
            <div class="scenario-step-top">
                <span class="scenario-num">Step ${i + 1} of ${total}</span>
                <span class="scenario-layer">${escapeHtml(layers[s.layer] || s.layer)}</span>
            </div>
            <h4>${escapeHtml(s.title)}</h4>
            <p>${escapeHtml(s.what)}</p>
            ${route}
            <div class="scenario-code"><code class="concept-symbol">${escapeHtml(s.symbol)}</code><span class="muted">${escapeHtml(s.file)}${lines}</span></div>
            ${s.data ? `<details class="scenario-data" open><summary><i class="ph ph-brackets-curly"></i> The data at this step <span class="muted">example values</span></summary><pre class="source-code"><code class="language-json">${escapeHtml(JSON.stringify(s.data, null, 2))}</code></pre></details>` : ''}
            ${s.watch ? `<div class="scenario-watch"><i class="ph ph-warning"></i><div><strong>Worth knowing:</strong> ${escapeHtml(s.watch)}</div></div>` : ''}
            <div class="source-actions">
                ${href ? `<a class="source-link" href="${href}" target="_blank" rel="noopener"><i class="ph ph-github-logo"></i> Open the code</a>` : ''}
                ${s.found === 'index' ? '<button type="button" data-action="scenario-impact" title="What could break if this method changes: callers, endpoints, tests, history (no AI)"><i class="ph ph-tree-structure"></i> Impact</button>' : ''}
                <button type="button" data-action="scenario-map" title="Who uses this file and what it uses, in the Concept Map (no AI)"><i class="ph ph-graph"></i> Connections</button>
                <button type="button" data-action="scenario-ask" title="Put a question about this step into Ask"><i class="ph ph-chat-circle-dots"></i> Ask about it</button>
            </div>
            <div class="tool-slot"></div>
        </article>`;
}

function scenarioCompareHtml(d) {
    const c = d.compare || {};
    const rows = (c.rows || []).map(row => `
        <tr style="--c: ${LAYER_COLORS[row.layer] || 'var(--accent)'}">
            <th scope="row">${escapeHtml(row.aspect)}</th><td>${escapeHtml(row.v3)}</td><td>${escapeHtml(row.v5)}</td>
        </tr>`).join('');
    const activity = (c.activity || []).map(a => `
        <div class="activity-card">
            <span class="activity-label">${escapeHtml(a.label)}</span>
            <strong>${a.commits == null ? '–' : fmtNum(a.commits)}</strong>
            <span class="muted">commit${a.commits === 1 ? '' : 's'}${a.first ? ` since ${escapeHtml(a.first)}` : ''}${a.last ? `, last ${escapeHtml(a.last)}` : ''}</span>
        </div>`).join('');
    return `
        <div class="scenario-compare">
            <h4>${escapeHtml(c.title || 'Compare')}</h4>
            <p class="scenario-story">${escapeHtml(c.intro || '')}</p>
            <div class="table-scroll"><table class="compare-table">
                <thead><tr><th></th><th>V3 API (older)</th><th>V5 API (current)</th></tr></thead>
                <tbody>${rows}</tbody>
            </table></div>
            ${activity ? `<h5>Where the work happens now</h5><div class="activity-row">${activity}</div>
                <p class="muted small">From the git history, counted at today's file paths: changes made before a file moved there are not included.</p>` : ''}
        </div>`;
}

// pause without redrawing the step, so an open Impact panel stays where it is
function pauseScenarioInPlace() {
    if (!scn.timer) return;
    stopScenarioPlay();
    const play = document.querySelector('#scenarioPlayer [data-action="scenario-play"]');
    if (play) play.innerHTML = '<i class="ph ph-play"></i> Play the story';
    document.querySelectorAll('#scenarioPlayer .scenario-step.playing').forEach(el => el.classList.remove('playing'));
}

function stopScenarioPlay() {
    if (scn.timer) clearInterval(scn.timer);
    scn.timer = null;
}

function toggleScenarioPlay() {
    if (scn.timer) {
        stopScenarioPlay();
    } else {
        if (scn.step >= scenarioSteps().length - 1) scn.step = 0;
        scn.timer = setInterval(() => {
            if (scn.step >= scenarioSteps().length - 1) stopScenarioPlay();
            else scn.step += 1;
            renderScenario();
        }, SCENARIO_PLAY_MS);
    }
    renderScenario();
}

function moveScenario(delta) {
    const steps = scenarioSteps();
    scn.step = Math.max(0, Math.min(steps.length - 1, scn.step + delta));
    renderScenario();
}

// ------------------------------------------------------------
// Example requests (GET /api/catalog/example): what to send to an endpoint and what comes back, no AI
// ------------------------------------------------------------
const exampleCache = new Map();
const RULE_WORDS = {
    required: 'required', nullable: 'may be empty', sometimes: 'checked only when sent', filled: 'not empty when sent',
    present: 'must be sent (may be empty)', string: 'text', integer: 'whole number', numeric: 'number', boolean: 'true or false',
    array: 'a list', email: 'an email address', date: 'a date', url: 'a web address', json: 'JSON text',
};

function ruleWords(rule) {
    const [name, arg] = String(rule).split(/:(.*)/s);
    if (RULE_WORDS[name]) return RULE_WORDS[name];
    if (name === 'max') return `at most ${arg}`;
    if (name === 'min') return `at least ${arg}`;
    if (name === 'in') return null;   // shown as the allowed values
    if (name === 'exists') return `must exist in ${String(arg).split(',')[0]}`;
    if (name === 'unique') return `must be unique in ${String(arg).split(',')[0]}`;
    if (name === 'same') return `same as ${arg}`;
    return rule;
}

async function runExample(row, button) {
    const slot = row.querySelector('.tool-slot');
    if (slot.querySelector('.example-result')) { slot.innerHTML = ''; return; }
    const [method, path] = row.dataset.key.split(' ');
    const key = `${method} ${path}`;
    let data = exampleCache.get(key);
    if (!data) {
        setBusy(button, true);
        slot.innerHTML = `<div class="tool-result busy"><span class="typing-indicator"><span></span><span></span><span></span></span> Reading the validation rules and Ushahidi's own tests…</div>`;
        try {
            data = await readJson(await apiFetch(withRepo(`/api/catalog/example?${new URLSearchParams({ method, path })}`)));
            exampleCache.set(key, data);
        } catch (error) {
            slot.innerHTML = `<div class="tool-result error">${renderErrorCard(error.message || 'Could not reach the server.', 'Example unavailable')}</div>`;
            return;
        } finally {
            setBusy(button, false);
        }
    }
    slot.innerHTML = exampleHtml(data);
    highlightCode(slot);
}

function statusClass(status) {
    return status < 300 ? 'ok' : status < 500 ? 'warn' : 'bad';
}

function exampleHtml(d) {
    const repo = d.repo || defaultRepo();
    const e = d.endpoint || {};
    const t = d.test_example;
    const testLink = (file, line, label) => { const href = safeUrl(githubUrl(file, line, line, repo)); return href ? `<a href="${href}" target="_blank" rel="noopener">${label}</a>` : label; };
    let request;
    if (d.body_source === 'test') {
        request = `<p class="example-source"><i class="ph ph-seal-check"></i> A real request from Ushahidi's own tests: ${testLink(t.file, t.line, `“${escapeHtml(t.scenario)}”`)}, sent as ${escapeHtml(t.as)}, expected ${t.status}.</p>`;
    } else if (d.body_source === 'rules') {
        request = `<p class="example-source"><i class="ph ph-magic-wand"></i> No test sends a body here, so this one is made from the validation rules: required fields only, with example values.</p>`;
    } else if (d.body_source === 'docs') {
        request = `<p class="example-source"><i class="ph ph-book-open"></i> Made from the handler's API documentation (its Swagger block): the documented fields with their example values.</p>`;
    } else if (d.body_source === 'model') {
        request = `<p class="example-source"><i class="ph ph-brackets-curly"></i> Made from the request model the handler takes${d.request_class ? ` (<code>${escapeHtml(d.request_class.name)}</code>)` : ''}: its fields, with example values for their types.</p>`;
    } else if (['POST', 'PUT', 'PATCH'].includes(e.method)) {
        request = '<p class="example-source"><i class="ph ph-info"></i> No test sends a body to this endpoint and no validation class was found, so there is no example body.</p>';
    } else {
        request = `<p class="example-source"><i class="ph ph-info"></i> A ${escapeHtml(e.method)} request has no body${t ? `; Ushahidi's test ${testLink(t.file, t.line, `“${escapeHtml(t.scenario)}”`)} calls it as ${escapeHtml(t.as)}` : ''}.</p>`;
    }
    if (d.body != null) request += `<pre class="source-code"><code class="language-json">${escapeHtml(JSON.stringify(d.body, null, 2))}</code></pre>`;
    const rc = d.request_class;
    const rcHref = rc ? safeUrl(githubUrl(rc.file, rc.line, rc.line, repo)) : '';
    const rules = (d.rules || []).map(f => {
        const words = f.rules.map(ruleWords).filter(Boolean).filter(w => w !== 'required');
        const allowed = f.allowed ? `one of: ${f.allowed.map(a => `<code>${escapeHtml(String(a))}</code>`).join(' ')}` : '';
        return `<tr><td><code>${escapeHtml(f.field)}</code></td><td>${f.required ? '<span class="pill pill-amber">required</span>' : '<span class="muted">optional</span>'}</td>
            <td>${escapeHtml(words.join(', '))}${allowed ? (words.length ? '; ' : '') + allowed : ''}${f.custom.length ? `<span class="muted">${words.length || allowed ? '; ' : ''}custom check: ${escapeHtml(f.custom.join(', '))}</span>` : ''}</td></tr>`;
    }).join('');
    const rulesPane = rc ? `
        <p class="example-source"><i class="ph ph-shield-check"></i> Checked by ${rcHref ? `<a href="${rcHref}" target="_blank" rel="noopener"><code>${escapeHtml(rc.name)}</code></a>` : `<code>${escapeHtml(rc.name)}</code>`}${rc.rules_method ? ` (${escapeHtml(rc.rules_method)}())` : ''} before the controller runs; a failing rule returns 422 with the field errors.</p>
        ${rules ? `<div class="table-scroll"><table class="rules-table"><thead><tr><th>Field</th><th></th><th>Rule</th></tr></thead><tbody>${rules}</tbody></table></div>` : '<p class="muted">No rules for this HTTP verb.</p>'}`
        : '<p class="muted">This handler takes no Laravel form request (V3 endpoints validate inside their use case), so there are no rules to list.</p>';
    const outcomes = (d.outcomes || []).map(o => `<li><span class="meta-chip grounding ${statusClass(o.status)}">${o.status}</span> ${testLink(o.file, o.line, escapeHtml(o.scenario))} <span class="muted">as ${escapeHtml(o.as)}</span></li>`).join('');
    const counts = Object.entries(d.status_counts || {}).map(([s, n]) => `${s} × ${n}`).join(', ');
    const res = d.resource;
    const resHref = res ? safeUrl(githubUrl(res.file, 1, 1, repo)) : '';
    const responsePane = `
        ${res ? `<p class="example-source"><i class="ph ph-brackets-curly"></i> The JSON is built at run time by ${resHref ? `<a href="${resHref}" target="_blank" rel="noopener"><code>${escapeHtml(res.name)}</code></a>` : `<code>${escapeHtml(res.name)}</code>`} from the saved record.</p>` : ''}
        ${t && t.checks && t.checks.length ? `<p class="example-source"><i class="ph ph-check-square"></i> The test checks these properties: ${t.checks.map(c => `<code>${escapeHtml(c)}</code>`).join(' ')}</p>` : ''}
        ${outcomes ? `<h5>Status codes Ushahidi's tests expect${counts ? ` <span class="muted">(${counts})</span>` : ''}</h5><ul class="outcome-list">${outcomes}</ul>` : '<p class="muted">No Ushahidi test calls this endpoint.</p>'}`;
    const panes = [['request', 'Request', request], ['curl', 'cURL', `<pre class="source-code"><code class="language-bash">${escapeHtml(d.curl || '')}</code></pre>`],
        ['rules', `Rules${d.rules && d.rules.length ? ` (${d.rules.length})` : ''}`, rulesPane], ['response', 'What comes back', responsePane]];
    return `
        <div class="tool-result example-result">
            <div class="tool-meta">
                <span class="tool-title"><i class="ph ph-paper-plane-tilt"></i> Example request</span>
                <span class="meta-chip">${d.needs_login ? '<i class="ph ph-lock-simple"></i> needs a login token' : '<i class="ph ph-lock-simple-open"></i> no login needed'}</span>
                <span class="spacer"></span>
                <button type="button" class="icon-btn" data-action="copy-curl"><i class="ph ph-copy"></i> Copy cURL</button>
                <button type="button" class="icon-btn" data-action="close-tool" title="Close"><i class="ph ph-x"></i></button>
            </div>
            <div class="example-tabs" role="tablist">${panes.map(([id, label], k) => `<button type="button" role="tab" class="seg-btn${k ? '' : ' active'}" data-action="example-tab" data-pane="${id}">${label}</button>`).join('')}</div>
            ${panes.map(([id, , html], k) => `<div class="example-pane${k ? ' hidden' : ''}" data-pane="${id}">${html}</div>`).join('')}
            <textarea class="hidden example-curl-text">${escapeHtml(d.curl || '')}</textarea>
        </div>`;
}

// ------------------------------------------------------------
// Code map, the Concept Map's "Connections" view (GET /api/codemap[...]): who depends on whom, no AI
// ------------------------------------------------------------
const GROUP_COLORS = { entry: 'var(--blue)', checks: 'var(--orange)', logic: 'var(--violet)', data: 'var(--teal)', other: 'var(--text-3)' };
const codeMap = { data: null, view: 'concepts', concept: null, file: null, concepts: new Map(), files: new Map(), searchTimer: null };

function conceptColor(id) {
    const index = ((codeMap.data && codeMap.data.nodes) || []).findIndex(n => n.id === id);
    return CONCEPT_COLORS[(index < 0 ? 0 : index) % CONCEPT_COLORS.length];
}

function conceptLabel(id) {
    const node = ((codeMap.data && codeMap.data.nodes) || []).find(n => n.id === id);
    return node ? node.name : (id || 'no concept');
}

function setConceptView(view) {
    document.querySelectorAll('#concepts [data-action="map-view"]').forEach(b => b.classList.toggle('active', b.dataset.view === view));
    $('conceptReadView').classList.toggle('hidden', view !== 'read');
    $('codeMapView').classList.toggle('hidden', view !== 'graph');
    if (view === 'graph') loadCodeMap();
}

async function loadCodeMap() {
    if (codeMap.data) return renderCodeMap();
    $('codeMapCanvas').innerHTML = `<div class="tool-result busy"><span class="typing-indicator"><span></span><span></span><span></span></span> Reading which files depend on which…</div>`;
    try {
        codeMap.data = await readJson(await apiFetch(withRepo('/api/codemap')));
        renderCodeMap();
    } catch (error) {
        $('codeMapCanvas').innerHTML = renderErrorCard(error.message || 'Could not load the code map.', 'Code map unavailable');
    }
}

async function openMapConcept(id) {
    if (!codeMap.data) await loadCodeMap();
    try {
        if (!codeMap.concepts.has(id)) codeMap.concepts.set(id, await readJson(await apiFetch(withRepo(`/api/codemap/concept/${encodeURIComponent(id)}`))));
        Object.assign(codeMap, { view: 'concept', concept: id, file: null });
        renderCodeMap();
    } catch (error) {
        $('codeMapPanel').innerHTML = renderErrorCard(error.message || 'Could not open this concept.', 'Concept unavailable');
    }
}

async function openMapFile(path) {
    if (!codeMap.data) await loadCodeMap();
    try {
        if (!codeMap.files.has(path)) codeMap.files.set(path, await readJson(await apiFetch(withRepo(`/api/codemap/file?${new URLSearchParams({ path })}`))));
        const d = codeMap.files.get(path);
        Object.assign(codeMap, { view: 'file', file: path, concept: d.node.concept || codeMap.concept });
        renderCodeMap();
    } catch (error) {
        $('codeMapPanel').innerHTML = renderErrorCard(error.message || 'Could not open this file.', 'File unavailable');
    }
}

function renderCodeMap() {
    if (!codeMap.data) return;
    if (codeMap.view === 'file' && codeMap.files.has(codeMap.file)) renderFileGraph(codeMap.files.get(codeMap.file));
    else if (codeMap.view === 'concept' && codeMap.concepts.has(codeMap.concept)) renderConceptClasses(codeMap.concepts.get(codeMap.concept));
    else renderConceptGraph(codeMap.data);
    const crumbs = [`<button type="button" class="crumb" data-action="map-home"><i class="ph ph-graph"></i> All concepts</button>`];
    if (codeMap.view !== 'concepts' && codeMap.concept) crumbs.push(`<button type="button" class="crumb" data-action="map-concept" data-id="${escapeHtml(codeMap.concept)}">${escapeHtml(conceptLabel(codeMap.concept))}</button>`);
    if (codeMap.view === 'file') crumbs.push(`<span class="crumb current">${escapeHtml(codeMap.files.get(codeMap.file).node.name)}</span>`);
    $('codeMapCrumbs').innerHTML = crumbs.join('<i class="ph ph-caret-right crumb-sep"></i>');
}

function truncate(text, n) {
    text = String(text || '');
    return text.length > n ? text.slice(0, n - 1) + '…' : text;
}

// two lines for a long name, split at the space nearest the middle
function wrapLabel(text, max) {
    text = String(text || '');
    if (text.length <= max) return [text];
    const spaces = [...text.matchAll(/ /g)].map(m => m.index);
    if (!spaces.length) return [truncate(text, max)];
    const cut = spaces.reduce((best, i) => (Math.abs(i - text.length / 2) < Math.abs(best - text.length / 2) ? i : best), spaces[0]);
    return [text.slice(0, cut), truncate(text.slice(cut + 1), max + 4)];
}

function curvePath(x1, y1, x2, y2) {
    const dx = Math.max(40, Math.abs(x2 - x1) / 2);
    return `M${x1},${y1} C${x1 + dx},${y1} ${x2 - dx},${y2} ${x2},${y2}`;
}

function boxNode(n, x, y, w, color, extra = '') {
    return `
        <g class="cm-node" data-action="map-file" data-path="${escapeHtml(n.file)}" data-node="${escapeHtml(n.file)}" transform="translate(${x},${y})" style="--c: ${color}" tabindex="0" role="button" aria-label="${escapeHtml(`${n.name}, ${(codeMap.data.roles || {})[n.role] || n.role}`)}">
            <title>${escapeHtml(`${n.name} · ${(codeMap.data.roles || {})[n.role] || n.role}\n${n.file}\nused by ${n.used_by} · uses ${n.uses}`)}</title>
            <rect width="${w}" height="34" rx="10"></rect>
            <circle cx="14" cy="17" r="4"></circle>
            <text x="26" y="21">${escapeHtml(truncate(n.name, Math.floor((w - 34) / 7.2) - (n.area ? n.area.length + 1 : 0)))}${n.area ? `<tspan class="cm-area" dx="5">${escapeHtml(n.area)}</tspan>` : ''}</text>
            ${extra}
        </g>`;
}

function renderConceptGraph(d) {
    const W = 900, H = 600, cx = W / 2, cy = H / 2;
    const nodes = d.nodes || [];
    const hub = nodes.find(n => n.id === 'architecture');
    const ring = nodes.filter(n => n !== hub);
    const maxFiles = Math.max(1, ...nodes.map(n => n.files));
    const pos = {};
    ring.forEach((n, k) => {
        const angle = -Math.PI / 2 + (2 * Math.PI * k) / ring.length;
        pos[n.id] = [cx + Math.cos(angle) * 330, cy + Math.sin(angle) * 205];
    });
    if (hub) pos[hub.id] = [cx, cy];
    const pairs = {};
    (d.edges || []).forEach(e => {
        const key = [e.source, e.target].sort().join('|');
        pairs[key] = pairs[key] || { a: [e.source, e.target].sort()[0], b: [e.source, e.target].sort()[1], weight: 0, parts: [] };
        pairs[key].weight += e.weight;
        pairs[key].parts.push(e);
    });
    const list = Object.values(pairs).filter(p => pos[p.a] && pos[p.b]);
    const domain = list.filter(p => !hub || (p.a !== hub.id && p.b !== hub.id));
    const maxDomain = Math.max(1, ...domain.map(p => p.weight));
    const maxHub = Math.max(1, ...list.filter(p => !domain.includes(p)).map(p => p.weight));
    const edgeTitle = (p) => p.parts.map(e => `${conceptLabel(e.source)} → ${conceptLabel(e.target)}: ${e.weight} file link${e.weight === 1 ? '' : 's'}`).join('\n');
    const edges = list.map(p => {
        const [x1, y1] = pos[p.a], [x2, y2] = pos[p.b];
        const spoke = !domain.includes(p);
        if (!spoke && p.weight < Math.max(2, maxDomain * 0.08)) return '';
        const width = spoke ? 1 + 3 * (p.weight / maxHub) : 1.2 + 7 * (p.weight / maxDomain);
        const mx = (x1 + x2) / 2, my = (y1 + y2) / 2;
        const path = spoke ? `M${x1},${y1} L${x2},${y2}` : `M${x1},${y1} Q${cx + (mx - cx) * 0.25},${cy + (my - cy) * 0.25} ${x2},${y2}`;
        return `<path class="cm-edge${spoke ? ' spoke' : ''}" data-a="${escapeHtml(p.a)}" data-b="${escapeHtml(p.b)}" d="${path}" style="stroke-width: ${width.toFixed(1)}px"><title>${escapeHtml(edgeTitle(p))}</title></path>`;
    }).join('');
    const circles = nodes.map(n => {
        const [x, y] = pos[n.id];
        const r = 16 + 24 * Math.sqrt(n.files / maxFiles);
        return `
            <g class="cm-concept" data-action="map-concept" data-id="${escapeHtml(n.id)}" data-node="${escapeHtml(n.id)}" transform="translate(${x.toFixed(1)},${y.toFixed(1)})" style="--c: ${conceptColor(n.id)}" tabindex="0" role="button" aria-label="${escapeHtml(`${n.name}, ${n.files} files`)}">
                <title>${escapeHtml(`${n.name}: ${n.files} files\n${n.tagline}`)}</title>
                <circle r="${r.toFixed(1)}"></circle>
                ${wrapLabel(n.name, 20).map((line, k) => `<text y="${(r + 17 + 14 * k).toFixed(1)}" class="cm-label">${escapeHtml(line)}</text>`).join('')}
                <text y="${(r + 17 + 14 * wrapLabel(n.name, 20).length).toFixed(1)}" class="cm-sub">${fmtNum(n.files)} files</text>
            </g>`;
    }).join('');
    $('codeMapCanvas').innerHTML = `<svg class="cm-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="Concepts and the dependencies between them">${edges}${circles}</svg>`;
    const strongest = domain.slice().sort((x, y) => y.weight - x.weight).slice(0, 6);
    $('codeMapPanel').innerHTML = `
        <h4>How the parts connect</h4>
        <p>Each circle is a concept (an area of the code base), sized by its files. A line means code in one concept refers to code in the other; the thicker, the more references. The centre is the shared building blocks everything leans on.</p>
        <h5>Strongest links</h5>
        <ul class="cm-links">${strongest.map(p => `<li><span class="cm-link-names"><span><span class="dot" style="--c: ${conceptColor(p.a)}"></span> ${escapeHtml(conceptLabel(p.a))}</span><span><i class="ph ph-arrows-left-right"></i> <span class="dot" style="--c: ${conceptColor(p.b)}"></span> ${escapeHtml(conceptLabel(p.b))}</span></span><span class="cm-link-count" title="file-level references, both directions">${p.weight}</span></li>`).join('')}</ul>
        <p class="muted small">Click a concept to see its main classes, or search a class above to see what a change to it would touch. ${fmtNum(d.files)} PHP files, ${fmtNum(d.edge_count)} references; ${fmtNum(d.unassigned)} files belong to no concept.</p>`;
    $('codeMapLegend').innerHTML = '';
}

function columnLayout(nodes, x0, width, top, gap) {
    return nodes.map((n, k) => ({ n, x: x0, y: top + k * gap, w: width }));
}

function renderConceptClasses(d) {
    const groups = codeMap.data.groups || [];
    const used = groups.filter(g => d.nodes.some(n => n.group === g.id));
    const W = 980, colW = 168, gap = 46, top = 44;
    const step = used.length > 1 ? (W - 40 - colW) / (used.length - 1) : 0;
    const placed = {};
    let rows = 0;
    used.forEach((g, k) => {
        const members = d.nodes.filter(n => n.group === g.id);
        rows = Math.max(rows, members.length);
        columnLayout(members, 20 + k * step, colW, top, gap).forEach(p => { placed[p.n.file] = p; });
    });
    const H = top + rows * gap + 10;
    const heads = used.map((g, k) => `<text class="cm-col" x="${20 + k * step + colW / 2}" y="22" style="--c: ${GROUP_COLORS[g.id]}">${escapeHtml(g.label)}</text>`).join('');
    const edges = (d.edges || []).filter(e => placed[e.source] && placed[e.target]).map(e => {
        const a = placed[e.source], b = placed[e.target];
        const forward = b.x > a.x;
        const d1 = forward ? curvePath(a.x + a.w, a.y + 17, b.x, b.y + 17) : `M${a.x},${a.y + 17} C${a.x - 50},${a.y + 17} ${b.x - 50},${b.y + 17} ${b.x},${b.y + 17}`;
        return `<path class="cm-edge" data-a="${escapeHtml(e.source)}" data-b="${escapeHtml(e.target)}" d="${d1}"></path>`;
    }).join('');
    const boxes = Object.values(placed).map(p => boxNode(p.n, p.x, p.y, p.w, GROUP_COLORS[p.n.group] || GROUP_COLORS.other)).join('');
    $('codeMapCanvas').innerHTML = `<svg class="cm-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="Main classes of ${escapeHtml(conceptLabel(d.concept))}">${heads}${edges}${boxes}</svg>`;
    $('codeMapPanel').innerHTML = `
        <h4><span class="dot" style="--c: ${conceptColor(d.concept)}"></span>${escapeHtml(conceptLabel(d.concept))}</h4>
        <p>The ${d.nodes.length} most connected of its ${fmtNum(d.total)} files, left to right in the order a request meets them: where it enters, what checks it, the logic, and the data. Lines are references between them.</p>
        <p class="muted small">Click a class to see everything that uses it and what changing it would touch.</p>
        <div class="source-actions"><button type="button" data-action="map-read" data-id="${escapeHtml(d.concept)}"><i class="ph ph-book-open"></i> Read the explanation</button></div>`;
    $('codeMapLegend').innerHTML = groupLegendHtml();
}

function groupLegendHtml() {
    return (codeMap.data.groups || []).map(g => `<span style="--c: ${GROUP_COLORS[g.id]}" title="${escapeHtml(g.roles.map(r => (codeMap.data.roles || {})[r] || r).join(', '))}"><i></i>${escapeHtml(g.label)}</span>`).join('');
}

function renderFileGraph(d) {
    const up = d.upstream || [], down = d.downstream || [];
    const W = 980, boxW = 210, gap = 42, top = 44;
    const rows = Math.max(up.length + (d.upstream_total > up.length ? 1 : 0), down.length + (d.downstream_total > down.length ? 1 : 0), 1);
    const H = Math.max(220, top + rows * gap + 10);
    const cx = (W - 240) / 2, cy = top + ((rows - 1) * gap) / 2;
    const center = { ...d.node };
    const more = (count, x, y) => count > 0 ? `<g class="cm-more" transform="translate(${x},${y})"><rect width="${boxW}" height="34" rx="10"></rect><text x="${boxW / 2}" y="21">+ ${count} more</text></g>` : '';
    const left = up.map((n, k) => ({ n, x: 20, y: top + k * gap }));
    const right = down.map((n, k) => ({ n, x: W - 20 - boxW, y: top + k * gap }));
    const edges = left.map(p => `<path class="cm-edge" data-a="${escapeHtml(p.n.file)}" data-b="${escapeHtml(center.file)}" d="${curvePath(p.x + boxW, p.y + 17, cx, cy + 22)}"></path>`).join('')
        + right.map(p => `<path class="cm-edge" data-a="${escapeHtml(center.file)}" data-b="${escapeHtml(p.n.file)}" d="${curvePath(cx + 240, cy + 22, p.x, p.y + 17)}"></path>`).join('');
    const boxes = left.concat(right).map(p => boxNode(p.n, p.x, p.y, boxW, GROUP_COLORS[p.n.group] || GROUP_COLORS.other)).join('')
        + more(d.upstream_total - up.length, 20, top + up.length * gap) + more(d.downstream_total - down.length, W - 20 - boxW, top + down.length * gap);
    const centerNode = `
        <g class="cm-node center" transform="translate(${cx},${cy})" style="--c: ${GROUP_COLORS[center.group] || GROUP_COLORS.other}">
            <title>${escapeHtml(center.file)}</title>
            <rect width="240" height="44" rx="12"></rect>
            <text x="120" y="20" class="center-name">${escapeHtml(truncate(center.name, 30))}</text>
            <text x="120" y="35" class="cm-sub">${escapeHtml(((codeMap.data.roles || {})[center.role] || center.role) + (center.area ? ` · ${center.area}` : ''))}</text>
        </g>`;
    const heads = `<text class="cm-col" x="${20 + boxW / 2}" y="22">Used by (${fmtNum(d.upstream_total)})</text><text class="cm-col" x="${W - 20 - boxW / 2}" y="22">Uses (${fmtNum(d.downstream_total)})</text>`;
    $('codeMapCanvas').innerHTML = `<svg class="cm-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="${escapeHtml(`What uses ${center.name} and what it uses`)}">${heads}${edges}${boxes}${centerNode}</svg>`;
    $('codeMapPanel').innerHTML = blastPanelHtml(d);
    $('codeMapLegend').innerHTML = groupLegendHtml();
}

function blastPanelHtml(d) {
    const n = d.node, b = d.blast, repo = d.repo || defaultRepo();
    const href = safeUrl(githubUrl(n.file, null, null, repo));
    const maxRole = Math.max(1, ...(b.by_role || []).map(r => r.count));
    const roles = (b.by_role || []).slice(0, 5).map(r => `
        <div class="cm-bar"><span>${escapeHtml(r.label)}</span><span class="cm-bar-track"><span style="width: ${(100 * r.count / maxRole).toFixed(0)}%"></span></span><span class="muted">${r.count}</span></div>`).join('');
    const endpoints = (b.endpoints || []).slice(0, 4).map(e => `<li><span class="http-method ${METHOD_CLASS[e.method] || ''}">${escapeHtml(e.method)}</span> <code>${escapeHtml(e.path)}</code></li>`).join('');
    return `
        <h4>${escapeHtml(n.name)}${n.area ? ` <span class="cm-area-pill">${escapeHtml(n.area)}</span>` : ''}</h4>
        <p class="cm-file"><span class="pill" style="--c: ${GROUP_COLORS[n.group] || GROUP_COLORS.other}">${escapeHtml((codeMap.data.roles || {})[n.role] || n.role)}</span>${n.concept ? ` <span class="pill"><span class="dot" style="--c: ${conceptColor(n.concept)}"></span>${escapeHtml(conceptLabel(n.concept))}</span>` : ''}<br><span class="muted">${escapeHtml(n.file)}</span></p>
        <div class="blast-box ${RISK_STYLES[b.risk] || ''}">
            <div class="blast-head"><i class="ph ph-target"></i> If you change this file <span class="meta-chip grounding ${RISK_STYLES[b.risk] || ''}" title="A rule of thumb from the counts below, not a guarantee">${escapeHtml(b.risk)} risk</span></div>
            <ul class="impact-reasons">${(b.reasons || []).map(r => `<li>${escapeHtml(r)}</li>`).join('')}</ul>
            <p class="small"><strong>${fmtNum(b.direct)}</strong> files use it directly, <strong>${fmtNum(b.two_steps)}</strong> within two steps:</p>
            ${roles || '<p class="muted small">Nothing depends on it.</p>'}
            ${endpoints ? `<h5>API endpoints that lead here (${fmtNum(b.endpoint_total)})</h5><ul class="cm-endpoints">${endpoints}</ul>${b.endpoint_total > 4 ? `<p class="muted small">and ${b.endpoint_total - 4} more</p>` : ''}` : ''}
            ${b.side_effects && b.side_effects.length ? `<h5>Background work in reach</h5><p class="small cm-chips">${b.side_effects.slice(0, 5).map(s => `<code>${escapeHtml(s)}</code>`).join(' ')}${b.side_effects.length > 5 ? ` <span class="muted">+${b.side_effects.length - 5} more</span>` : ''}</p>` : ''}
        </div>
        <div class="source-actions">
            ${href ? `<a class="source-link" href="${href}" target="_blank" rel="noopener"><i class="ph ph-github-logo"></i> Open the code</a>` : ''}
            <button type="button" data-action="map-ask" data-name="${escapeHtml(n.name)}"><i class="ph ph-chat-circle-dots"></i> Ask about it</button>
        </div>
        <p class="muted small">For one method's callers, use the Impact button on a code card.</p>`;
}

async function searchCodeMap(query, pickFirst = false) {
    const box = $('codeMapSuggest');
    if (query.trim().length < 2) { box.classList.add('hidden'); return; }
    try {
        const data = await readJson(await apiFetch(withRepo(`/api/codemap/search?${new URLSearchParams({ q: query.trim() })}`)));
        const results = data.results || [];
        if (pickFirst && results.length) { box.classList.add('hidden'); openMapFile(results[0].file); return; }
        box.innerHTML = results.length ? results.map(r => `
            <button type="button" class="suggest-item" data-action="map-file" data-path="${escapeHtml(r.file)}">
                <span class="dot" style="--c: ${GROUP_COLORS[r.group] || GROUP_COLORS.other}"></span>
                <span class="suggest-name">${escapeHtml(r.name)}</span>${r.area ? `<span class="cm-area-pill">${escapeHtml(r.area)}</span>` : ''}
                <span class="muted">${escapeHtml((codeMap.data && codeMap.data.roles || {})[r.role] || r.role)} · ${escapeHtml(r.file.split('/').slice(-3, -1).join('/'))}</span>
            </button>`).join('') : '<div class="suggest-empty muted">No class or file matches.</div>';
        box.classList.remove('hidden');
    } catch (error) {
        box.innerHTML = `<div class="suggest-empty muted">${escapeHtml(error.message || 'Search failed.')}</div>`;
        box.classList.remove('hidden');
    }
}

function highlightMapNode(id, on) {
    const svg = document.querySelector('#codeMapCanvas svg');
    if (!svg) return;
    svg.classList.toggle('focus', on);
    svg.querySelectorAll('.cm-edge').forEach(e => e.classList.toggle('hot', on && (e.dataset.a === id || e.dataset.b === id)));
    svg.querySelectorAll('[data-node]').forEach(g => {
        const linked = [...svg.querySelectorAll('.cm-edge.hot')].some(e => e.dataset.a === g.dataset.node || e.dataset.b === g.dataset.node);
        g.classList.toggle('hot', on && (g.dataset.node === id || linked));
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
    if (h) catalogChunks.set(key, { file: h.file, start_line: h.start_line, end_line: h.end_line, repo: selectedRepo(), class: e.controller, method: e.action, type: 'method' });
    const code = h ? safeUrl(githubUrl(h.file, h.start_line, h.end_line, selectedRepo())) : '';
    const route = safeUrl(githubUrl(e.route_file, e.route_line, e.route_line, selectedRepo()));
    const buttons = [
        code ? `<a class="source-link" href="${code}" target="_blank" rel="noopener" title="${escapeHtml(h.file)} lines ${h.start_line}-${h.end_line}"><i class="ph ph-github-logo"></i> Handler code</a>` : '',
        route ? `<a class="source-link" href="${route}" target="_blank" rel="noopener" title="Where the route is declared: ${escapeHtml(e.route_file)}:${e.route_line}"><i class="ph ph-signpost"></i> Route</a>` : '',
        h && !compact && !h.class_only ? `<button type="button" data-action="catalog-explain" title="Ask the LLM what this handler does"><i class="ph ph-sparkle"></i> Explain</button>` : '',
        !compact ? `<button type="button" data-action="catalog-example" title="What to send and what comes back, from the validation rules and Ushahidi's own tests (no AI)"><i class="ph ph-paper-plane-tilt"></i> Example request</button>` : '',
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
        catalogData = await readJson(await apiFetch(withRepo('/api/catalog')));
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

// ------------------------------------------------------------
// AI Assistants: the hub's MCP server (rag/hub_mcp.py), its tools and the
// project config for Claude Code, Cursor and Gemini CLI (GET /api/assistants).
// Static data, so it is loaded once; nothing here calls an LLM.
// ------------------------------------------------------------
let assistantsData = null;

async function loadAssistants() {
    if (assistantsData) { renderAssistantTryFields(); return; }   // the picker may have changed since
    try {
        assistantsData = await readJson(await apiFetch('/api/assistants'));
        renderAssistants();
    } catch (error) {
        $('assistantsBody').innerHTML = renderErrorCard(error.message || 'Could not load the assistant setup.', 'AI Assistants unavailable');
    }
}

function copyBlock(text, label) {
    return `
        <div class="copy-block">
            <button type="button" class="icon-btn copy-block-btn" data-action="copy-block" data-label="${escapeHtml(label)}"><i class="ph ph-copy"></i> ${escapeHtml(label)}</button>
            <pre class="source-code"><code>${escapeHtml(text)}</code></pre>
            <textarea class="hidden copy-block-text">${escapeHtml(text)}</textarea>
        </div>`;
}

// "Try it live": the page plays the assistant. POST /api/assistants/try runs the
// MCP server's own code (hub_mcp.handle) on the server, and the page shows the
// three JSON-RPC exchanges and the text the assistant would read.
const ASSIST_EXAMPLES = {
    ushahidi: {
        hub_search: { query: 'where is an incoming SMS report parsed' },
        hub_ask: { question: 'How does an incoming SMS become a post?' },
        hub_endpoints: { filter: 'posts' },
        hub_impact: { file: 'src/Ushahidi/DataSource/Twilio/TwilioController.php', start_line: 27 },
        hub_sourcegraph: { query: 'TwilioController' },
    },
    any: {
        hub_search: { query: 'where are tasks validated' },
        hub_ask: { question: 'How is a project created?' },
        hub_endpoints: { filter: 'project' },
        hub_sourcegraph: { query: 'project' },
    },
};

function assistExample(tool) {
    const repo = selectedRepo();
    const table = repo === 'ushahidi' ? ASSIST_EXAMPLES.ushahidi : ASSIST_EXAMPLES.any;
    return table[tool] || {};
}

function renderAssistantTry(d) {
    const options = (d.tools || []).map(t => `<option value="${escapeHtml(t.name)}">${escapeHtml(t.name)} - ${escapeHtml(t.title)}</option>`).join('');
    return `
        <div class="info-card assist-try">
            <p class="assist-try-intro">Pick a tool and run it. This page acts as the assistant: it sends the same MCP messages Claude Code, Cursor or Gemini CLI send, the hub's MCP server code answers them, and you see each message and the text the assistant reads.</p>
            <div class="assist-try-row">
                <label>Tool <select id="assistTryTool" aria-label="MCP tool">${options}</select></label>
                <span class="muted assist-try-repo">Code base: <b id="assistTryRepo"></b> (change it with the picker at the top)</span>
            </div>
            <div id="assistTryFields" class="assist-try-fields"></div>
            <button type="button" class="send-btn assist-try-run" data-action="assistant-try"><i class="ph ph-play"></i> Run the tool</button>
            <div id="assistTryResult"></div>
        </div>`;
}

function renderAssistantTryFields() {
    const name = $('assistTryTool') && $('assistTryTool').value;
    const tool = ((assistantsData && assistantsData.tools) || []).find(t => t.name === name);
    if (!tool) return;
    const props = (tool.input_schema && tool.input_schema.properties) || {};
    const required = (tool.input_schema && tool.input_schema.required) || [];
    const example = assistExample(name);
    $('assistTryRepo').textContent = (currentRepoInfo() || {}).label || selectedRepo();
    const fields = Object.entries(props).filter(([key]) => key !== 'repo').map(([key, spec]) => {
        const type = spec.type === 'integer' ? 'number' : 'text';
        const value = example[key] !== undefined ? example[key] : (spec.default !== undefined ? spec.default : '');
        return `<label class="assist-try-field"><span><code>${escapeHtml(key)}</code>${required.includes(key) ? ' <em>required</em>' : ''}</span>
            <input type="${type}" data-arg="${escapeHtml(key)}" data-type="${escapeHtml(spec.type || 'string')}" value="${escapeHtml(String(value))}" placeholder="${escapeHtml(spec.description || '')}" autocomplete="off"></label>`;
    }).join('');
    $('assistTryFields').innerHTML = `
        <p class="assist-try-desc"><span class="tag ${tool.uses_ai ? 'tag-amber' : 'tag-teal'}">${tool.uses_ai ? 'uses AI keys' : 'no AI keys'}</span> ${escapeHtml(tool.description)}</p>
        ${fields || '<p class="muted">This tool takes no arguments.</p>'}`;
    $('assistTryResult').innerHTML = '';
}

async function runAssistantTry(button) {
    const name = $('assistTryTool').value;
    const args = {};
    $('assistTryFields').querySelectorAll('input[data-arg]').forEach(input => {
        const raw = input.value.trim();
        if (!raw) return;
        args[input.dataset.arg] = input.dataset.type === 'integer' ? parseInt(raw, 10) : raw;
    });
    if (pickerOn()) args.repo = selectedRepo();
    const box = $('assistTryResult');
    box.innerHTML = `<div class="empty-state"><i class="ph ph-spinner"></i>The assistant is calling <code>${escapeHtml(name)}</code>…</div>`;
    button.disabled = true;
    try {
        const data = await readJson(await apiFetch('/api/assistants/try', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ tool: name, arguments: args }),
        }));
        box.innerHTML = renderAssistantTryResult(data);
    } catch (error) {
        box.innerHTML = renderErrorCard(error.message || 'The tool call failed.', 'Tool call failed');
    } finally {
        button.disabled = false;
    }
}

function renderAssistantTryResult(data) {
    const labels = [
        ['ph-handshake', 'Handshake', 'initialize: the assistant and the server agree on the protocol version'],
        ['ph-list-bullets', 'Discover tools', 'tools/list: the assistant learns which tools the hub offers'],
        ['ph-lightning', 'Call the tool', `tools/call ${data.tool}: the server asks the hub's API and returns text`],
    ];
    const steps = (data.exchanges || []).map((ex, k) => {
        const [icon, title, note] = labels[k] || ['ph-dot', 'Message', ''];
        return `
        <details class="assist-try-step"${k === 2 ? ' open' : ''}>
            <summary><span class="assist-try-num">${k + 1}</span><i class="ph ${icon}"></i> <b>${escapeHtml(title)}</b> <span class="muted">${escapeHtml(note)}</span> <span class="muted assist-try-ms">${ex.ms} ms</span></summary>
            <div class="assist-try-msgs">
                <div><h5><i class="ph ph-arrow-right"></i> Assistant sends</h5><pre class="source-code"><code>${escapeHtml(JSON.stringify(ex.request, null, 2))}</code></pre></div>
                <div><h5><i class="ph ph-arrow-left"></i> MCP server answers</h5><pre class="source-code"><code>${escapeHtml(JSON.stringify(ex.response, null, 2))}</code></pre></div>
            </div>
        </details>`;
    }).join('');
    return `
        <div class="assist-try-out">
            <div class="assist-try-steps">${steps}</div>
            <h4 class="assist-try-h4"><i class="ph ${data.is_error ? 'ph-warning' : 'ph-robot'}"></i> What the assistant reads <span class="muted">(${data.ms} ms)</span></h4>
            <pre class="source-code assist-try-text${data.is_error ? ' is-error' : ''}"><code>${escapeHtml(data.text || '(empty)')}</code></pre>
            <p class="assist-note"><i class="ph ph-info"></i> The assistant quotes these files and lines in its reply to you. Everything above came from the hub's index, not from the AI model.</p>
        </div>`;
}

function renderAssistants() {
    const d = assistantsData;
    const server = d.server || {};
    const flow = [
        ['ph-user', 'You ask your assistant'],
        ['ph-plugs', `${server.name || 'drih-hub'} MCP server`],
        ['ph-cloud-arrow-down', 'this hub\'s API'],
        ['ph-database', 'the same code index'],
    ].map(([icon, text]) => `<span class="assist-flow-step"><i class="ph ${icon}"></i>${escapeHtml(text)}</span>`).join('<i class="ph ph-arrow-right assist-flow-arrow"></i>');

    const tools = (d.tools || []).map(t => `
        <div class="info-card assist-tool">
            <div class="assist-tool-head">
                <code>${escapeHtml(t.name)}</code>
                <span class="tag ${t.uses_ai ? 'tag-amber' : 'tag-teal'}">${t.uses_ai ? 'uses AI keys' : 'no AI keys'}</span>
            </div>
            <h4>${escapeHtml(t.title)}</h4>
            <p>${escapeHtml(t.description)}</p>
            ${(t.parameters || []).length ? `<p class="assist-params">${t.parameters.map(p => `<code>${escapeHtml(p)}</code>`).join(' ')}</p>` : ''}
        </div>`).join('');

    const clients = d.clients || [];
    const tabs = clients.map((c, k) => `<button type="button" role="tab" class="seg-btn${k ? '' : ' active'}" data-action="assistant-client" data-client="${escapeHtml(c.id)}"><i class="ph ${escapeHtml(c.icon || 'ph-plugs')}"></i> ${escapeHtml(c.name)}</button>`).join('');
    const panes = clients.map((c, k) => {
        const commands = (d.commands || []).filter(cmd => cmd.client === c.id);
        return `
        <div class="assist-pane${k ? ' hidden' : ''}" data-client="${escapeHtml(c.id)}">
            <p class="assist-file"><i class="ph ph-file-code"></i> Already in the project: <code>${escapeHtml(c.file)}</code></p>
            <ol class="assist-steps">${(c.steps || []).map(s => `<li>${escapeHtml(s)}</li>`).join('')}</ol>
            ${copyBlock(JSON.stringify(c.config, null, 2), 'Copy config')}
            ${commands.length ? `<h5>Project commands</h5><ul class="assist-commands">${commands.map(cmd => `<li><code>${escapeHtml(cmd.name)}</code> ${escapeHtml(cmd.description)}</li>`).join('')}</ul>` : ''}
            ${c.manual ? `<p class="assist-note"><i class="ph ph-info"></i> ${escapeHtml(c.manual)}</p>` : ''}
        </div>`;
    }).join('');

    const env = (server.env || []).map(e => `<li><code>${escapeHtml(e.name)}</code> ${escapeHtml(e.description)}</li>`).join('');

    $('assistantsBody').innerHTML = `
        <div class="assist-flow">${flow}</div>
        <h3 class="assist-h3">Tools your assistant gets <span class="muted">(${(d.tools || []).length})</span></h3>
        <div class="assist-tools">${tools}</div>
        <h3 class="assist-h3">Try it live <span class="muted">(what an assistant sends, and what it gets back)</span></h3>
        ${renderAssistantTry(d)}
        <h3 class="assist-h3">Connect your assistant</h3>
        <div class="info-card assist-connect">
            <div class="example-tabs" role="tablist">${tabs}</div>
            ${panes}
        </div>
        <h3 class="assist-h3">Settings</h3>
        <div class="info-card assist-settings">
            <p>The server runs on the developer's machine with plain <code>python3</code> (no extra packages) and talks to the hub over HTTP. Set these in the assistant's config when the hub is not on this machine:</p>
            <ul class="assist-env">${env}</ul>
            <p>Check the setup from a terminal in the project folder:</p>
            ${copyBlock(server.check || 'python3 rag/hub_mcp.py --check', 'Copy command')}
        </div>`;
    renderAssistantTryFields();
    $('assistTryTool').addEventListener('change', renderAssistantTryFields);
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
        case 'scenario-open':
            openScenario(button.dataset.id);
            break;
        case 'scenario-version':
            stopScenarioPlay();
            Object.assign(scn, { version: Number(button.dataset.index) || 0, step: 0, compare: false });
            renderScenario();
            break;
        case 'scenario-compare':
            stopScenarioPlay();
            scn.compare = true;
            renderScenario();
            break;
        case 'scenario-step':
            stopScenarioPlay();
            scn.step = Number(button.dataset.index) || 0;
            renderScenario();
            break;
        case 'scenario-prev':
        case 'scenario-next':
            stopScenarioPlay();
            moveScenario(button.dataset.action === 'scenario-next' ? 1 : -1);
            break;
        case 'scenario-play':
            toggleScenarioPlay();
            break;
        case 'scenario-impact':
        case 'scenario-map':
        case 'scenario-ask': {
            const step = button.closest('.scenario-step');
            pauseScenarioInPlace();
            if (!step) break;
            if (button.dataset.action === 'scenario-impact') {
                runImpact(step, { file: step.dataset.file, start_line: Number(step.dataset.start) || 1, repo: step.dataset.repo }, button);
            } else if (button.dataset.action === 'scenario-map') {
                switchTab('concepts');
                setConceptView('graph');
                openMapFile(step.dataset.file);
            } else {
                switchTab('home');
                fillSearch(`What does ${step.dataset.symbol} do in this flow, and what does it hand over to the next step?`);
            }
            break;
        }
        case 'catalog-example': {
            const row = button.closest('.catalog-row');
            if (row) runExample(row, button);
            break;
        }
        case 'example-tab': {
            const result = button.closest('.example-result');
            result.querySelectorAll('.example-tabs .seg-btn').forEach(b => b.classList.toggle('active', b === button));
            result.querySelectorAll('.example-pane').forEach(pane => pane.classList.toggle('hidden', pane.dataset.pane !== button.dataset.pane));
            break;
        }
        case 'copy-curl':
            copyText(button.closest('.example-result').querySelector('.example-curl-text').value, button, '<i class="ph ph-copy"></i> Copy cURL');
            break;
        case 'copy-block':
            copyText(button.closest('.copy-block').querySelector('.copy-block-text').value, button, `<i class="ph ph-copy"></i> ${escapeHtml(button.dataset.label || 'Copy')}`);
            break;
        case 'assistant-try':
            runAssistantTry(button);
            break;
        case 'assistant-client': {
            const box = button.closest('.assist-connect');
            box.querySelectorAll('.example-tabs .seg-btn').forEach(b => b.classList.toggle('active', b === button));
            box.querySelectorAll('.assist-pane').forEach(pane => pane.classList.toggle('hidden', pane.dataset.client !== button.dataset.client));
            break;
        }
        case 'map-view':
            setConceptView(button.dataset.view);
            break;
        case 'map-home':
            Object.assign(codeMap, { view: 'concepts', concept: null, file: null });
            renderCodeMap();
            break;
        case 'map-concept':
            openMapConcept(button.dataset.id);
            break;
        case 'map-file':
            $('codeMapSuggest').classList.add('hidden');
            openMapFile(button.dataset.path);
            break;
        case 'map-read':
            if (hiddenFeatures().has('concept-explanations')) break;   // no explanation pages to open
            setConceptView('read');
            loadConcepts().then(() => openConcept(button.dataset.id));
            break;
        case 'map-ask':
            switchTab('home');
            fillSearch(`What does ${button.dataset.name} do, and what depends on it?`);
            break;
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
        if (pickerOn()) params.set('repo', selectedRepo());
        const data = await readJson(await apiFetch(`/api/sourcegraph?${params}`));
        // dropped when a newer search started or the switch was turned off meanwhile
        if (seq !== sourcegraphSeq || !sourcegraphEnabled()) return;
        const ms = Math.round(performance.now() - started);
        const results = data.results || [];
        const formulation = data.formulation || {};
        const attempts = data.attempts || [];
        const openUrl = safeUrl(data.url);

        meta.innerHTML = `<span class="meta-chip strong"><i class="ph ph-graph"></i> ${results.length} shown · ${fmtNum(data.match_count)} match${data.match_count === 1 ? '' : 'es'}</span>
                          <span class="meta-chip" title="${data.engine === 'index' ? 'time of the search over the hub\'s own index' : 'time reported by the Sourcegraph server for the winning query'}"><i class="ph ph-timer"></i> ${data.engine === 'index' ? 'index' : 'server'} ${fmtMs(data.duration_ms)}</span>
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
            html += `<div class="info-card warning-card"><div class="card-header warning-header"><i class="ph ph-warning-circle"></i> ${data.engine === 'index' ? 'Searched the hub\'s own index' : 'Sourcegraph note'}</div><div class="card-body">${escapeHtml(data.warning)}</div></div>`;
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
    // delegated: the cards are redrawn when the repository changes
    $('questionGrid').addEventListener('click', (e) => { const card = e.target.closest('.qcard[data-question]'); if (card) askSuggestion(card.dataset.question); });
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
    $('codeMapSearch').addEventListener('input', (e) => {
        clearTimeout(codeMap.searchTimer);
        codeMap.searchTimer = setTimeout(() => searchCodeMap(e.target.value), 220);
    });
    $('codeMapSearch').addEventListener('keydown', (e) => {
        if (e.key === 'Enter') { e.preventDefault(); clearTimeout(codeMap.searchTimer); searchCodeMap(e.target.value, true); }
        if (e.key === 'Escape') $('codeMapSuggest').classList.add('hidden');
    });
    document.addEventListener('click', (e) => { if (!e.target.closest('.codemap-search')) $('codeMapSuggest').classList.add('hidden'); });
    $('codeMapCanvas').addEventListener('mouseover', (e) => { const g = e.target.closest('[data-node]'); if (g) highlightMapNode(g.dataset.node, true); });
    $('codeMapCanvas').addEventListener('mouseout', (e) => { const g = e.target.closest('[data-node]'); if (g && !g.contains(e.relatedTarget)) highlightMapNode(g.dataset.node, false); });
    // Scenarios: the arrow keys move between steps
    document.addEventListener('keydown', (e) => {
        const active = document.querySelector('.tab-content.active');
        if (!active || active.id !== 'scenarios' || ['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement.tagName)) return;
        if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') { pauseScenarioInPlace(); moveScenario(e.key === 'ArrowRight' ? 1 : -1); }
    });
    $('investigateBtn').addEventListener('click', () => runInvestigation());
    $('incidentInput').addEventListener('keydown', (e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) runInvestigation(); });
    // delegated: the chips are redrawn when the repository changes
    $('investigate').addEventListener('click', (e) => { const chip = e.target.closest('[data-incident]'); if (chip) runInvestigation(chip.dataset.incident); });

    // Rotate example questions in the empty, unfocused search box (not
    // once a conversation is running: the placeholder then says "follow-up")
    let placeholderIndex = 0;
    setInterval(() => {
        const input = $('searchInput');
        if (document.activeElement === input || input.value || chatTurns.length) return;
        const list = currentPlaceholders();
        placeholderIndex = (placeholderIndex + 1) % list.length;
        input.placeholder = list[placeholderIndex];
    }, 3500);

    // Test Dataset questions are clickable (delegated: the list is redrawn when the repository changes)
    $('questions').addEventListener('click', (e) => {
        const li = e.target.closest('.dataset-list li');
        if (!li) return;
        switchTab('home');
        fillSearch(li.innerText.trim());
        askQuestion();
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
