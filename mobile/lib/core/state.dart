// App state: settings saved on the phone, what the server offers (/api/stats,
// /api/repos), the picked code base and model, navigation, the chat and the
// saved question history.
import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'api.dart';
import 'static_content.dart';
import 'util.dart';

const defaultServerUrl = 'https://13-210-119-136.sslip.io';

/// Where the access code lives: the Keychain / Android Keystore (flutter_secure_storage); a map in tests.
abstract class SecretStore {
  Future<String?> read();
  Future<void> write(String? value);
}

class SecureSecretStore implements SecretStore {
  static const _key = 'hub_access_code';
  final _storage = const FlutterSecureStorage();
  @override
  Future<String?> read() => _storage.read(key: _key);
  @override
  Future<void> write(String? value) =>
      value == null || value.isEmpty ? _storage.delete(key: _key) : _storage.write(key: _key, value: value);
}

class MemorySecretStore implements SecretStore {
  MemorySecretStore([this.value]);
  String? value;
  @override
  Future<String?> read() async => value;
  @override
  Future<void> write(String? v) async => value = v;
}

class Settings extends ChangeNotifier {
  Settings(this._prefs, this._secrets);

  final SharedPreferences _prefs;
  final SecretStore _secrets;
  String _token = '';

  static Future<Settings> load(SecretStore secrets) async {
    final s = Settings(await SharedPreferences.getInstance(), secrets);
    s._token = (await secrets.read()) ?? '';
    return s;
  }

  String get serverUrl => _prefs.getString('server_url') ?? defaultServerUrl;
  String get wakeUrl => _prefs.getString('wake_url') ?? '';
  String get accessCode => _token;
  bool get hasAccessCode => _token.isNotEmpty;
  String get repo => _prefs.getString('repo') ?? '';
  String get model => _prefs.getString('model') ?? '';
  bool get sourcegraphOn => _prefs.getBool('sourcegraph') ?? true;
  String get theme => _prefs.getString('theme') ?? 'dark';

  ThemeMode get themeMode => switch (theme) { 'light' => ThemeMode.light, 'system' => ThemeMode.system, _ => ThemeMode.dark };

  Future<void> setServerUrl(String v) async {
    await _prefs.setString('server_url', v.trim().replaceAll(RegExp(r'/+$'), ''));
    notifyListeners();
  }

  Future<void> setWakeUrl(String v) async {
    await _prefs.setString('wake_url', v.trim());
    notifyListeners();
  }

  Future<void> setAccessCode(String v) async {
    _token = v.trim();
    await _secrets.write(_token);
    notifyListeners();
  }

  Future<void> setRepo(String v) async {
    await _prefs.setString('repo', v);
    notifyListeners();
  }

  Future<void> setModel(String v) async {
    await _prefs.setString('model', v);
    notifyListeners();
  }

  Future<void> setSourcegraphOn(bool v) async {
    await _prefs.setBool('sourcegraph', v);
    notifyListeners();
  }

  Future<void> setTheme(String v) async {
    await _prefs.setString('theme', v);
    notifyListeners();
  }
}

enum HubTab {
  ask('Ask', 'chat-circle-dots'),
  investigate('Investigate', 'detective'),
  scenarios('Scenarios', 'path'),
  codeSearch('Code Search', 'magnifying-glass'),
  catalog('API Catalog', 'plugs-connected'),
  concepts('Concept Map', 'compass'),
  dataset('Test Dataset', 'list-checks'),
  history('History', 'clock-counter-clockwise'),
  repository('Repository', 'github-logo'),
  assistants('AI Assistants', 'plugs'),
  about('About', 'info'),
  settings('Settings', 'gear-six');

  const HubTab(this.label, this.icon);
  final String label;
  final String icon;
}

/// One saved question (the web's "drih-chat-history-v1" list in localStorage).
class HistoryEntry {
  HistoryEntry(this.question, this.answer, this.time);
  final String question;
  final String answer;
  final String time;
  Map<String, dynamic> toJson() => {'question': question, 'answer': answer, 'time': time};
}

class HistoryStore extends ChangeNotifier {
  HistoryStore(this._prefs) {
    try {
      final saved = jsonDecode(_prefs.getString(_key) ?? '[]');
      _items = maps(saved).map((m) => HistoryEntry(str(m['question']), str(m['answer']), str(m['time']))).toList();
    } catch (_) {
      _items = [];
    }
  }

  static const _key = 'drih-chat-history-v1';
  static const limit = 100;
  final SharedPreferences _prefs;
  List<HistoryEntry> _items = [];

  /// Newest first.
  List<HistoryEntry> get items => _items.reversed.toList();
  int get count => _items.length;

  Future<void> add(String question, String answer) async {
    _items.add(HistoryEntry(question, answer, DateTime.now().toIso8601String()));
    if (_items.length > limit) _items = _items.sublist(_items.length - limit);
    await _prefs.setString(_key, jsonEncode(_items.map((e) => e.toJson()).toList()));
    notifyListeners();
  }

  Future<void> clear() async {
    _items = [];
    await _prefs.remove(_key);
    notifyListeners();
  }
}

class AppState extends ChangeNotifier {
  AppState(this.settings, this.api, this.history);

  final Settings settings;
  final HubApi api;
  final HistoryStore history;

  Map<String, dynamic>? stats;
  String? statsError;
  bool loadingStats = false;

  /// GET /api/repos: null = not asked yet, [] with [reposMissing] = the server is older and has no such endpoint.
  List<Map<String, dynamic>>? repos;
  bool reposMissing = false;

  HubTab tab = HubTab.ask;
  final Set<HubTab> visited = {HubTab.ask};

  /// Badge of the API Catalog tab ("–" until the catalog is loaded).
  int? catalogCount;

  /// Bumped when the code base changes, so every screen rebuilds with fresh data.
  int repoGeneration = 0;

  /// Clears the explain / impact caches of the previous code base (set by the widgets layer).
  VoidCallback? toolCacheClear;

  /// A file the Concept Map's Connections view should open (Scenarios "Connections" button).
  String? pendingMapFile;

  String get defaultRepo => str(stats?['default_repo'], 'ushahidi');
  Map<String, dynamic> get statsRepos => mp(stats?['repos']);
  List<String> get models => strs(stats?['models']);
  String get defaultModel => str(stats?['default_model'], str(stats?['llm_model']));
  int get rerankTopK => positiveInt(stats?['rerank_top_k']) ?? 25;

  /// Visible indexed repositories: not hidden and with chunks (as the web's visibleRepos).
  List<Map<String, dynamic>> get pickerRepos =>
      (repos ?? const []).where((r) => !boolOf(r['hidden']) && intOr(r['chunks']) > 0).toList();

  /// The server switched the code-base picker off (GET /api/stats repo_picker false): the default code base only.
  /// An older server without the key keeps the picker whenever /api/repos exists.
  bool get pickerOff => stats?['repo_picker'] == false;

  /// Features the server hides on the page (GET /api/stats hidden_features, config.UI_HIDDEN_FEATURES).
  Set<String> get hiddenFeatures => strs(stats?['hidden_features']).toSet();

  /// A tab the server hides (Investigate, Scenarios), left out of the menu as on the web page.
  bool isHidden(HubTab t) => switch (t) {
        HubTab.investigate => hiddenFeatures.contains('investigate'),
        HubTab.scenarios => hiddenFeatures.contains('scenarios'),
        _ => false,
      };

  String get selectedRepo {
    if (pickerOff) return defaultRepo;
    final names = pickerRepos.map((r) => str(r['name'])).toList();
    return names.contains(settings.repo) ? settings.repo : defaultRepo;
  }

  Map<String, dynamic>? get currentRepoInfo {
    for (final r in repos ?? const <Map<String, dynamic>>[]) {
      if (str(r['name']) == selectedRepo) return r;
    }
    return null;
  }

  Map<String, dynamic> get about => mp(currentRepoInfo?['about']);

  /// The picked repository's "about" data, or index.html's Ushahidi texts when the server has none.
  Map<String, dynamic> get aboutOrFallback => about.isNotEmpty ? about : (selectedRepo == 'ushahidi' ? fallbackAbout : const {});

  /// ?repo= for every repository-bound call; nothing when the server has no repository list (older API).
  Map<String, String> get repoQuery => repos != null && !reposMissing ? {'repo': selectedRepo} : {};

  String get currentModel => models.contains(settings.model) ? settings.model : '';

  String githubLink(String file, Object? start, Object? end, [String? repo]) => githubUrl(
      file, start, end, (repo == null || repo.isEmpty) ? selectedRepo : repo, statsRepos,
      ushahidiCommit: str(stats?['ushahidi_commit']));

  Future<void> refresh() async {
    loadingStats = true;
    statsError = null;
    notifyListeners();
    try {
      stats = await api.get('/api/stats');
      if (isHidden(tab)) tab = HubTab.ask;
    } on ApiException catch (e) {
      statsError = e.message;
    } finally {
      loadingStats = false;
      notifyListeners();
    }
    await loadRepos();
  }

  Future<void> loadRepos() async {
    try {
      final data = await api.get('/api/repos', askToken: false);
      repos = maps(data['repos']);
      reposMissing = false;
    } on ApiException catch (e) {
      repos = [];
      reposMissing = e.notFound;
    }
    notifyListeners();
  }

  void go(HubTab t) {
    if (isHidden(t)) t = HubTab.ask;
    tab = t;
    visited.add(t);
    notifyListeners();
  }

  Future<void> pickRepo(String name) async {
    await settings.setRepo(name);
    toolCacheClear?.call();
    catalogCount = null;
    repoGeneration++;
    visited
      ..clear()
      ..add(tab);
    notifyListeners();
  }

  void setCatalogCount(int n) {
    if (catalogCount == n) return;
    catalogCount = n;
    notifyListeners();
  }

  void openMapFile(String file) {
    pendingMapFile = file;
    go(HubTab.concepts);
  }
}

/// One question and its answer in the Ask chat.
class ChatEntry {
  ChatEntry(this.question);
  final String question;
  Map<String, dynamic>? data;
  String? error;
  int? errorStatus;
  bool loading = true;
  int clientMs = 0;
  CancelToken cancel = CancelToken();
  String? feedback; // "up" / "down" once recorded
  bool feedbackBusy = false;
}

class ChatController extends ChangeNotifier {
  ChatController(this.app);

  final AppState app;
  final input = TextEditingController();
  final List<ChatEntry> entries = [];

  /// The conversation sent with a follow-up: [{role, content}], newest last.
  final List<Map<String, String>> turns = [];
  static const historyTurns = 6;
  static const turnChars = 2000;

  bool get busy => entries.any((e) => e.loading);

  void newChat() {
    for (final e in entries) {
      e.cancel.cancel();
    }
    entries.clear();
    turns.clear();
    notifyListeners();
  }

  /// "Ask about it" from another tab: fills the composer and switches to Ask.
  void fill(String text, {bool send = false}) {
    input.text = text;
    app.go(HubTab.ask);
    if (send) ask();
    notifyListeners();
  }

  Future<void> ask() async {
    final question = input.text.trim();
    if (question.isEmpty || busy) return;
    input.clear();
    final entry = ChatEntry(question);
    entries.add(entry);
    notifyListeners();
    final body = <String, dynamic>{'question': question};
    final history = turns.length > historyTurns ? turns.sublist(turns.length - historyTurns) : turns;
    if (history.isNotEmpty) {
      body['history'] = history
          .map((t) => {'role': t['role'], 'content': t['content']!.length > turnChars ? t['content']!.substring(0, turnChars) : t['content']})
          .toList();
    }
    body.addAll(app.repoQuery);
    if (app.currentModel.isNotEmpty) body['model'] = app.currentModel;
    final watch = Stopwatch()..start();
    try {
      final data = await app.api.post('/api/ask', body, cancel: entry.cancel);
      entry.data = data;
      entry.clientMs = watch.elapsedMilliseconds;
      final answer = mp(data['answer']);
      final summary = str(answer['simple']).isNotEmpty
          ? str(answer['simple'])
          : (str(data['warning']).isNotEmpty ? str(data['warning']) : 'Search results returned.');
      turns.add({'role': 'user', 'content': question});
      turns.add({'role': 'assistant', 'content': summary});
      await app.history.add(question, summary);
    } on ApiException catch (e) {
      entry.error = e.cancelled ? 'Cancelled: no answer was requested further.' : e.message;
      entry.errorStatus = e.status;
      if (!e.cancelled) await app.history.add(question, 'Error: ${e.message}');
    } finally {
      entry.loading = false;
      notifyListeners();
    }
  }

  Future<void> sendFeedback(ChatEntry entry, String rating) async {
    final d = entry.data;
    if (d == null) return;
    entry.feedbackBusy = true;
    notifyListeners();
    try {
      await app.api.post('/api/feedback', {
        'question': str(d['retrieval_query'], entry.question),
        'rating': rating,
        'intent': mp(d['intent'])['intent'],
        'evidence': mp(d['evidence'])['level'],
        'model': d['llm_model'],
        'prompt_version': d['prompt_version'],
        'cached': boolOf(d['cached']),
      }, timeout: Timeouts.data);
      entry.feedback = rating;
    } finally {
      entry.feedbackBusy = false;
      notifyListeners();
    }
  }

  @override
  void dispose() {
    input.dispose();
    super.dispose();
  }
}
