// HTTP client for the hub's FastAPI backend (rag/app.py). Mirrors the web
// page's apiFetch/readJson: the access code goes in the X-Hub-Token header on
// every request; a 401 asks for the code once and retries; errors carry the
// server's {"error"} / pydantic {"detail"} message, the status and Retry-After.
import 'dart:async';
import 'dart:convert';

import 'package:http/http.dart' as http;

import 'util.dart';

const tokenHeader = 'X-Hub-Token';

/// How long each kind of call may take before the app gives up.
class Timeouts {
  static const data = Duration(seconds: 30);
  static const sourcegraph = Duration(seconds: 60);
  static const ai = Duration(seconds: 120);
  static const investigateAi = Duration(seconds: 420);
  static const health = Duration(seconds: 8);
}

class ApiException implements Exception {
  ApiException(this.message, {this.status, this.retryAfter, this.cancelled = false, this.serverMessage});

  final String message;
  final int? status;
  final int? retryAfter;
  final bool cancelled;
  final String? serverMessage;

  bool get notFound => status == 404;

  @override
  String toString() => message;
}

/// Cancels one request (the "Cancel" buttons next to AI progress).
class CancelToken {
  final _completer = Completer<void>();
  bool get isCancelled => _completer.isCompleted;
  Future<void> get whenCancelled => _completer.future;
  void cancel() {
    if (!_completer.isCompleted) _completer.complete();
  }
}

typedef TokenPrompt = Future<String?> Function(bool rejected);

class HubApi {
  HubApi({
    required this.baseUrl,
    required this.readToken,
    required this.saveToken,
    http.Client Function()? clientFactory,
  }) : _clientFactory = clientFactory ?? http.Client.new;

  /// Current server URL (Settings), e.g. https://13-210-119-136.sslip.io
  String Function() baseUrl;
  String Function() readToken;
  Future<void> Function(String token) saveToken;
  final http.Client Function() _clientFactory;

  /// Set by the UI: shows the access-code dialog. Requests that get a 401 together share one dialog.
  TokenPrompt? onNeedToken;
  Future<String?>? _prompt;

  Uri uri(String path, [Map<String, String>? query]) {
    final base = baseUrl().trim().replaceAll(RegExp(r'/+$'), '');
    final u = Uri.parse('$base$path');
    final q = {...u.queryParameters, ...?query}..removeWhere((k, v) => v.isEmpty);
    return q.isEmpty ? u : u.replace(queryParameters: q);
  }

  Future<Map<String, dynamic>> get(String path,
          {Map<String, String>? query, Duration timeout = Timeouts.data, CancelToken? cancel, bool askToken = true}) =>
      _json('GET', uri(path, query), null, timeout, cancel, askToken);

  Future<Map<String, dynamic>> post(String path, Map<String, dynamic> body,
          {Duration timeout = Timeouts.ai, CancelToken? cancel, bool askToken = true}) =>
      _json('POST', uri(path), body, timeout, cancel, askToken);

  /// Status code of a GET without reading the body: used to find out whether an older
  /// server has an endpoint at all (404) without ever running it (a POST-only route answers 405).
  Future<int> probe(String path) async {
    final r = await _send('GET', uri(path), null, Timeouts.data, null, readToken());
    return r.statusCode;
  }

  /// GET an arbitrary URL with no token (the wake link of the live server).
  Future<int> getPlain(String url, {Duration timeout = Timeouts.data}) async {
    final client = _clientFactory();
    try {
      final r = await client.get(Uri.parse(url)).timeout(timeout);
      return r.statusCode;
    } finally {
      client.close();
    }
  }

  Future<Map<String, dynamic>> _json(
      String method, Uri url, Map<String, dynamic>? body, Duration timeout, CancelToken? cancel, bool askToken) async {
    var used = readToken();
    var response = await _send(method, url, body, timeout, cancel, used);
    if (response.statusCode == 401 && askToken && onNeedToken != null) {
      // another request may have received the code meanwhile
      if (readToken().isNotEmpty && readToken() != used) {
        used = readToken();
        response = await _send(method, url, body, timeout, cancel, used);
      }
      if (response.statusCode == 401) {
        _prompt ??= onNeedToken!(used.isNotEmpty).whenComplete(() => _prompt = null);
        final token = (await _prompt)?.trim() ?? '';
        if (token.isNotEmpty) {
          await saveToken(token);
          response = await _send(method, url, body, timeout, cancel, token);
          // a code that is still refused is forgotten, so the next request asks again (as on the web)
          if (response.statusCode == 401 && readToken() == token) await saveToken('');
        }
      }
    }
    return _decode(response);
  }

  Future<http.Response> _send(
      String method, Uri url, Map<String, dynamic>? body, Duration timeout, CancelToken? cancel, String token) async {
    if (cancel?.isCancelled ?? false) throw ApiException('Cancelled.', cancelled: true);
    final client = _clientFactory();
    final headers = <String, String>{
      'Accept': 'application/json',
      if (body != null) 'Content-Type': 'application/json',
      if (token.isNotEmpty) tokenHeader: token,
    };
    final request = method == 'POST'
        ? client.post(url, headers: headers, body: jsonEncode(body))
        : client.get(url, headers: headers);
    try {
      final futures = <Future<http.Response?>>[request.then<http.Response?>((r) => r)];
      if (cancel != null) futures.add(cancel.whenCancelled.then((_) => null));
      final r = await Future.any(futures).timeout(timeout);
      if (r == null) throw ApiException('Cancelled.', cancelled: true);
      return r;
    } on TimeoutException {
      throw ApiException('The server did not answer within ${timeout.inSeconds} s.');
    } on ApiException {
      rethrow;
    } on http.ClientException catch (e) {
      throw ApiException('Could not reach the server: ${e.message}');
    } catch (e) {
      throw ApiException('Could not reach the server: $e');
    } finally {
      client.close();
    }
  }

  static Map<String, dynamic> _decode(http.Response r) {
    Object? data;
    try {
      data = jsonDecode(utf8.decode(r.bodyBytes));
    } catch (_) {
      data = null;
    }
    final map = mp(data);
    if (r.statusCode >= 200 && r.statusCode < 300) {
      if (data is! Map) throw ApiException('The server sent an unexpected reply (HTTP ${r.statusCode}).', status: r.statusCode);
      return map;
    }
    final server = errorText(map) ?? 'Server returned HTTP ${r.statusCode}';
    final retry = int.tryParse(r.headers['retry-after'] ?? '');
    switch (r.statusCode) {
      case 401:
        throw ApiException('Access code needed: $server', status: 401, serverMessage: server);
      case 429:
        throw ApiException('Busy, try again in ${retry ?? 5} s.', status: 429, retryAfter: retry ?? 5, serverMessage: server);
      default:
        throw ApiException(server, status: r.statusCode, retryAfter: retry, serverMessage: server);
    }
  }

  /// {error} from the API, {detail} from pydantic (a string or a list of {msg, loc}).
  static String? errorText(Map<String, dynamic> data) {
    if (str(data['error']).isNotEmpty) return str(data['error']);
    final detail = data['detail'];
    if (detail is String && detail.isNotEmpty) return detail;
    if (detail is List && detail.isNotEmpty) {
      return detail.map((d) {
        final m = mp(d);
        final loc = strs(m['loc']).where((x) => x != 'body' && x != 'query').join('.');
        return loc.isEmpty ? str(m['msg']) : '$loc: ${str(m['msg'])}';
      }).join('; ');
    }
    return null;
  }
}
