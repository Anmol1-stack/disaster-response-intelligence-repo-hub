import 'dart:convert';

// Defensive JSON access and the formatting helpers of script.js, ported 1:1
// where the page and the app must agree (line labels, GitHub links, timings).

/// Never trust a response structurally: every accessor falls back to a safe value.
String str(Object? v, [String fallback = '']) => v == null ? fallback : (v is String ? v : v.toString());
int? intOrNull(Object? v) => v is int ? v : (v is num ? v.round() : int.tryParse(str(v)));
int intOr(Object? v, [int fallback = 0]) => intOrNull(v) ?? fallback;
double? dbl(Object? v) => v is num ? v.toDouble() : double.tryParse(str(v));
bool boolOf(Object? v) => v == true;
List<dynamic> lst(Object? v) => v is List ? v : const [];
Map<String, dynamic> mp(Object? v) => v is Map ? v.map((k, val) => MapEntry(k.toString(), val)) : <String, dynamic>{};
List<Map<String, dynamic>> maps(Object? v) => lst(v).whereType<Map>().map(mp).toList();
List<String> strs(Object? v) => lst(v).map((e) => str(e)).toList();

/// "184 ms" / "1.4 s" (fmtMs).
String fmtMs(Object? ms) {
  final n = dbl(ms);
  if (n == null) return '–';
  return n >= 1000 ? '${(n / 1000).toStringAsFixed(1)} s' : '${n.round()} ms';
}

/// 5697 -> "5,697" (toLocaleString in en).
String fmtNum(Object? n) {
  final v = intOr(n);
  final s = v.abs().toString();
  final b = StringBuffer();
  for (var i = 0; i < s.length; i++) {
    if (i > 0 && (s.length - i) % 3 == 0) b.write(',');
    b.write(s[i]);
  }
  return (v < 0 ? '-' : '') + b.toString();
}

/// A positive whole number from server data, or null (positiveInt).
int? positiveInt(Object? v) {
  final n = dbl(v);
  if (n == null || !n.isFinite) return null;
  final r = n.round();
  return r > 0 ? r : null;
}

/// "L12–40" for a chunk's lines ('' when the start is unknown).
String lineLabel(Object? start, Object? end) {
  final first = positiveInt(start);
  final last = positiveInt(end);
  if (first == null) return '';
  return 'L$first${last != null && last > first ? '–$last' : ''}';
}

/// Only http(s) links may be opened.
String safeUrl(Object? url) {
  final text = str(url);
  return RegExp(r'^https?://', caseSensitive: false).hasMatch(text) ? text : '';
}

String shortModel(String id) => id.startsWith('ollama:') ? '${id.substring(7)} (local)' : id.split('/').last;

const ushahidiRepoUrl = 'https://github.com/ushahidi/platform';

/// Link to the exact lines on GitHub at the commit the chunk was indexed from (githubUrl).
/// [repos] is /api/stats "repos" ({name: {url, commit}}).
String githubUrl(String file, Object? start, Object? end, String repo, Map<String, dynamic> repos, {String ushahidiCommit = ''}) {
  final info = mp(repos[repo]);
  final base = str(info['url'], ushahidiRepoUrl).replaceAll(RegExp(r'\.git$'), '').replaceAll(RegExp(r'/+$'), '');
  final commit = str(info['commit']).isNotEmpty ? str(info['commit']) : (base == ushahidiRepoUrl ? ushahidiCommit : '');
  final ref = RegExp(r'^[0-9a-f]{7,40}$', caseSensitive: false).hasMatch(commit) ? commit : (base == ushahidiRepoUrl ? 'develop' : 'main');
  final path = file.split('/').map(Uri.encodeComponent).join('/');
  var url = '$base/blob/$ref/$path';
  if (RegExp(r'\.md$', caseSensitive: false).hasMatch(path)) url += '?plain=1';
  final first = positiveInt(start);
  final last = positiveInt(end);
  if (first != null) url += '#L$first${last != null && last > first ? '-L$last' : ''}';
  return url;
}

const _languages = {'py': 'python', 'md': 'markdown', 'js': 'javascript', 'json': 'json', 'php': 'php', 'yml': 'yaml', 'yaml': 'yaml', 'sh': 'bash'};

/// highlight language from the file extension (doc chunks are Markdown; anything else is PHP).
String languageFor(String file, [String type = '']) {
  if (type.toLowerCase() == 'doc') return 'markdown';
  final ext = file.split('.').last.toLowerCase();
  return _languages[ext] ?? 'php';
}

String fileIconName(String file, [String type = '']) {
  switch (languageFor(file, type)) {
    case 'markdown':
      return 'file-text';
    case 'python':
      return 'file-py';
    case 'javascript':
      return 'file-js';
    default:
      return 'file-code';
  }
}

/// The configured repository behind a Sourcegraph repository name ("github.com/ushahidi/platform" -> "ushahidi").
String repoForRepository(String repository, Map<String, dynamic> repos) {
  final path = repository.replaceFirst(RegExp(r'^github\.com/', caseSensitive: false), '').toLowerCase();
  if (path.isEmpty) return '';
  for (final e in repos.entries) {
    if (str(mp(e.value)['url']).toLowerCase().contains(path)) return e.key;
  }
  return '';
}

/// The index-time summary without the "This method ..." opener (summaryHtml).
String cleanSummary(Object? summary) {
  var text = str(summary).trim();
  if (text.isEmpty) return '';
  text = text.replaceFirst(
      RegExp(
          r'^This (PHP )?(method|function|class|constructor|controller|code|interface|trait|file|section|documentation|test|policy|command|query|usecase|use case)( method)?\s+',
          caseSensitive: false),
      '');
  return text.isEmpty ? '' : text[0].toUpperCase() + text.substring(1);
}

/// "(SOURCE 2)" / "SOURCE 2" in an answer (CITATION_PATTERN).
final citationPattern = RegExp(r'\(?\bSOURCE\s+(\d{1,2})\b\)?');

/// Laravel validation rules in plain words (ruleWords); null = shown elsewhere.
String? ruleWords(String rule) {
  const words = {
    'required': 'required', 'nullable': 'may be empty', 'sometimes': 'checked only when sent', 'filled': 'not empty when sent',
    'present': 'must be sent (may be empty)', 'string': 'text', 'integer': 'whole number', 'numeric': 'number',
    'boolean': 'true or false', 'array': 'a list', 'email': 'an email address', 'date': 'a date', 'url': 'a web address', 'json': 'JSON text',
  };
  final i = rule.indexOf(':');
  final name = i < 0 ? rule : rule.substring(0, i);
  final arg = i < 0 ? '' : rule.substring(i + 1);
  if (words.containsKey(name)) return words[name];
  if (name == 'max') return 'at most $arg';
  if (name == 'min') return 'at least $arg';
  if (name == 'in') return null;
  if (name == 'exists') return 'must exist in ${arg.split(',').first}';
  if (name == 'unique') return 'must be unique in ${arg.split(',').first}';
  if (name == 'same') return 'same as $arg';
  return rule;
}

/// Whether a server URL is allowed: HTTPS anywhere, plain HTTP only for local-network testing.
bool isAllowedServerUrl(String url) {
  final uri = Uri.tryParse(url.trim());
  if (uri == null || uri.host.isEmpty) return false;
  if (uri.scheme == 'https') return true;
  return uri.scheme == 'http' && isLocalHost(uri.host);
}

bool isLocalHost(String host) {
  final h = host.toLowerCase();
  if (h == 'localhost' || h.endsWith('.local') || h == '10.0.2.2') return true;
  final parts = h.split('.').map(int.tryParse).toList();
  if (parts.length != 4 || parts.any((p) => p == null)) return false;
  final a = parts[0]!, b = parts[1]!;
  return a == 127 || a == 10 || (a == 192 && b == 168) || (a == 172 && b >= 16 && b <= 31) || (a == 169 && b == 254);
}

/// JSON.stringify(value, null, 2).
String jsonPretty(Object? value) => const JsonEncoder.withIndent('  ').convert(value);
