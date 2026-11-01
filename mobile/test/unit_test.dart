// Unit tests: the helpers ported from script.js and the API client (mocked HTTP).
import 'dart:convert';

import 'package:drih_hub/core/api.dart';
import 'package:drih_hub/core/util.dart';
import 'package:drih_hub/widgets/evidence.dart';
import 'package:drih_hub/widgets/rich.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

import 'helpers.dart';

void main() {
  group('format helpers (script.js)', () {
    test('fmtMs / fmtNum / lineLabel', () {
      expect(fmtMs(184), '184 ms');
      expect(fmtMs(1450), '1.4 s');
      expect(fmtMs(null), '–');
      expect(fmtNum(5697), '5,697');
      expect(fmtNum(1234567), '1,234,567');
      expect(lineLabel(12, 40), 'L12–40');
      expect(lineLabel(5, 5), 'L5');
      expect(lineLabel(null, 4), '');
    });

    test('githubUrl pins the indexed commit and uses ?plain=1 for Markdown', () {
      final repos = fixtureJson('stats')['repos'] as Map<String, dynamic>;
      expect(githubUrl('src/A B.php', 3, 9, 'ushahidi', repos),
          'https://github.com/ushahidi/platform/blob/78f81b4be6c9aa7cc0a49d6b9d53cf744f45d382/src/A%20B.php#L3-L9');
      expect(githubUrl('docs/x.md', 1, 1, 'tasking_manager', repos),
          'https://github.com/hotosm/tasking-manager/blob/96c0c17f488c80e19196dbf6625130d793db411c/docs/x.md?plain=1#L1');
      expect(githubUrl('a.php', null, null, 'unknown', {}), 'https://github.com/ushahidi/platform/blob/develop/a.php');
    });

    test('languages, repositories, summaries, rules', () {
      expect(languageFor('a/b.py'), 'python');
      expect(languageFor('README.md', 'doc'), 'markdown');
      expect(languageFor('x.unknown'), 'php');
      final repos = fixtureJson('stats')['repos'] as Map<String, dynamic>;
      expect(repoForRepository('github.com/hotosm/tasking-manager', repos), 'tasking_manager');
      expect(cleanSummary('This method retrieves a post'), 'Retrieves a post');
      expect(ruleWords('max:255'), 'at most 255');
      expect(ruleWords('exists:tags,id'), 'must exist in tags');
      expect(ruleWords('in:a,b'), isNull);
    });

    test('server URLs: https anywhere, http only on the local network', () {
      expect(isAllowedServerUrl('https://13-210-119-136.sslip.io'), isTrue);
      expect(isAllowedServerUrl('http://192.168.1.20:8080'), isTrue);
      expect(isAllowedServerUrl('http://localhost:8000'), isTrue);
      expect(isAllowedServerUrl('http://10.0.2.2:8000'), isTrue);
      expect(isAllowedServerUrl('http://example.com'), isFalse);
      expect(isAllowedServerUrl('ftp://x'), isFalse);
      expect(safeUrl('javascript:alert(1)'), '');
    });

    test('markdown preparation strips raw HTML and links citations outside code', () {
      final out = prepareMarkdown('See (SOURCE 2) <script>alert(1)</script><b>x</b> `SOURCE 3 <b>`', citations: true);
      expect(out, contains('[(SOURCE 2)](cite:2)'));
      expect(out, isNot(contains('<script')));
      expect(out, isNot(contains('<b>x')));
      expect(out, contains('`SOURCE 3 <b>`'));
    });

    test('the Mermaid page gets the diagram as an escaped JSON string, never as markup', () {
      final page = mermaidPage(['graph TD\nA["</script><img src=x>"] --> B'], dark: true);
      expect(page, isNot(contains('</script><img')));
      expect(page, contains(r'\' 'u003c/script' r'\' 'u003e'));
      expect(page, contains('integrity="$mermaidIntegrity"'));
      expect(page, contains('mermaid@11.17.2'));
      expect(page, contains("securityLevel: 'strict'"));
    });

    test('chunk request bodies (chunkRequestBody)', () {
      final repos = fixtureJson('stats')['repos'] as Map<String, dynamic>;
      expect(chunkRequestBody({'id': '12', 'file': 'a.php'}, '', repos), {'chunk_id': '12'});
      final sg = (fixtureJson('sourcegraph')['results'] as List).first as Map<String, dynamic>;
      final body = chunkRequestBody(sg, 'openai/gpt-oss-20b', repos);
      expect(body['file'], sg['file']);
      expect(body['repo'], 'ushahidi');
      expect(body['model'], 'openai/gpt-oss-20b');
    });
  });

  group('HubApi', () {
    late List<http.Request> seen;
    late String token;

    HubApi api(Future<http.Response> Function(http.Request) handler) => HubApi(
          baseUrl: () => 'https://hub.example/',
          readToken: () => token,
          saveToken: (t) async => token = t,
          clientFactory: () => MockClient((r) async {
            seen.add(r);
            return handler(r);
          }),
        );

    setUp(() {
      seen = [];
      token = '';
    });

    http.Response json(Object body, int status, [Map<String, String> headers = const {}]) =>
        http.Response(jsonEncode(body), status, headers: {'content-type': 'application/json', ...headers});

    test('sends the access code as X-Hub-Token and builds the URL', () async {
      token = 'abc';
      final client = api((r) async => json({'ok': true}, 200));
      await client.get('/api/catalog', query: {'repo': 'tasking_manager', 'empty': ''});
      expect(seen.single.headers[tokenHeader], 'abc');
      expect(seen.single.url.toString(), 'https://hub.example/api/catalog?repo=tasking_manager');
    });

    test('a 401 asks for the code once, saves it and retries', () async {
      final client = api((r) async => r.headers[tokenHeader] == 'good' ? json({'ok': 1}, 200) : json(fixtureJson('error_401'), 401));
      var asked = 0;
      client.onNeedToken = (rejected) async {
        asked++;
        return 'good';
      };
      final data = await client.post('/api/ask', {'question': 'x'});
      expect(data['ok'], 1);
      expect(asked, 1);
      expect(token, 'good');
      expect(seen.length, 2);
    });

    test('a refused code is forgotten; cancelling the prompt shows the 401 message', () async {
      token = 'old';
      final client = api((r) async => json(fixtureJson('error_401'), 401));
      client.onNeedToken = (rejected) async {
        expect(rejected, isTrue);
        return null;
      };
      await expectLater(client.post('/api/ask', {'question': 'x'}),
          throwsA(isA<ApiException>().having((e) => e.status, 'status', 401).having((e) => e.message, 'message', contains('X-Hub-Token'))));
    });

    test('429 says "busy, try again in N s" from Retry-After', () async {
      final client = api((r) async => json(fixtureJson('error_429'), 429, {'retry-after': '7'}));
      await expectLater(client.post('/api/explain', {'chunk_id': '1'}),
          throwsA(isA<ApiException>().having((e) => e.message, 'message', 'Busy, try again in 7 s.').having((e) => e.retryAfter, 'retryAfter', 7)));
    });

    test('502 from Sourcegraph carries its error; pydantic 422 details are readable; 404 is notFound', () async {
      var reply = json(fixtureJson('error_502_sourcegraph'), 502);
      final client = api((r) async => reply);
      await expectLater(client.get('/api/sourcegraph'), throwsA(isA<ApiException>().having((e) => e.message, 'm', contains('Too Many Requests'))));
      reply = json(fixtureJson('error_422_ask'), 422);
      await expectLater(client.post('/api/ask', {'question': ''}), throwsA(isA<ApiException>().having((e) => e.message, 'm', contains('question'))));
      reply = json({'detail': 'Not Found'}, 404);
      await expectLater(client.get('/api/repos'), throwsA(isA<ApiException>().having((e) => e.notFound, 'notFound', isTrue)));
    });

    test('cancel stops waiting for a slow AI call', () async {
      final client = api((r) => Future.delayed(const Duration(seconds: 5), () => json({}, 200)));
      final cancel = CancelToken();
      final call = client.post('/api/ask', {'question': 'x'}, cancel: cancel);
      cancel.cancel();
      await expectLater(call, throwsA(isA<ApiException>().having((e) => e.cancelled, 'cancelled', isTrue)));
    });
  });
}
