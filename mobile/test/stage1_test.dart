// Widget tests, stage 1: shell + code-base picker, Ask, evidence tools, Code Search, Settings.
import 'package:drih_hub/core/state.dart';
import 'package:drih_hub/widgets/evidence.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'helpers.dart';

void main() {
  setUp(toolResultCache.clear);

  testWidgets('drawer: web tab order, tags and the code-base picker (hidden repos skipped)', (tester) async {
    final app = await pumpHub(tester, FakeServer());
    expectNoAiCalls(app.server);
    await tester.tap(find.byTooltip('Open navigation menu'));
    await settle(tester);
    final drawer = find.byType(Drawer);
    final labels = ['Ask', 'Investigate', 'Scenarios', 'Code Search', 'API Catalog', 'Concept Map', 'Test Dataset', 'History', 'Repository', 'About'];
    double last = -1;
    for (final l in labels) {
      final f = find.descendant(of: drawer, matching: find.text(l));
      expect(f, findsOneWidget, reason: l);
      final y = tester.getTopLeft(f).dy;
      expect(y, greaterThan(last), reason: '$l keeps the web order');
      last = y;
    }
    expect(find.descendant(of: drawer, matching: find.text('AGENTS')), findsOneWidget);
    expect(find.descendant(of: drawer, matching: find.text('INSTANT')), findsOneWidget);
    expect(find.descendant(of: drawer, matching: find.text('Disaster Response AI')), findsOneWidget);
    await tester.tap(find.descendant(of: drawer, matching: find.text('Ushahidi Platform')));
    await settle(tester);
    expect(find.text('HOT Tasking Manager'), findsWidgets);
    expect(find.text("This hub's own code"), findsNothing);
  });

  testWidgets('older server without /api/repos: note in the drawer and no repo parameter', (tester) async {
    final server = FakeServer()..routes.remove('GET /api/repos');
    final app = await pumpHub(tester, server);
    await tester.tap(find.byTooltip('Open navigation menu'));
    await settle(tester);
    expect(find.textContaining('does not list code bases'), findsOneWidget);
    await tester.tap(find.descendant(of: find.byType(Drawer), matching: find.text('Ask')));
    await settle(tester);
    await tester.enterText(find.byType(TextField).first, 'Where is SMS parsed?');
    await tester.tap(find.byTooltip('Ask'));
    await settle(tester);
    expect(app.server.lastBody('/api/ask').containsKey('repo'), isFalse);
  });

  testWidgets('Ask renders the answer, evidence and follow-up history; no call before the tap', (tester) async {
    final app = await pumpHub(tester, FakeServer());
    // the sample questions are folded under the search bar until the toggle is tapped
    expect(find.text('Where is an incoming SMS report parsed?'), findsNothing);
    await tapVisible(tester, find.textContaining('Try a sample question'));
    expect(find.text('Where is an incoming SMS report parsed?'), findsOneWidget); // sample card from /api/repos
    expectNoAiCalls(app.server);
    await tester.enterText(find.byType(TextField).first, 'Where is an incoming SMS report parsed?');
    await tester.tap(find.byTooltip('Ask'));
    await settle(tester);
    final body = app.server.lastBody('/api/ask');
    expect(body['question'], 'Where is an incoming SMS report parsed?');
    expect(body['repo'], 'ushahidi');
    expect(body.containsKey('history'), isFalse);
    expect(find.text('AI Summary'), findsOneWidget);
    expect(find.text('Technical Details'), findsOneWidget);
    expect(find.text('Weak evidence'), findsOneWidget);
    expect(find.textContaining('grounded'), findsOneWidget);
    expect(find.textContaining('diagram: flowchart TD'), findsOneWidget);
    expect(find.text('Repository Evidence'), findsOneWidget);
    expect(find.text('alert(1)'), findsNothing);
    expect(app.history.count, 1);

    await tester.enterText(find.byType(TextField).last, 'where is it validated?');
    await tester.tap(find.byTooltip('Ask'));
    await settle(tester);
    final follow = app.server.lastBody('/api/ask');
    expect((follow['history'] as List).length, 2);
    expect((follow['history'] as List).first['role'], 'user');
  });

  testWidgets('evidence card: Why this result, Impact and Explain (only on tap)', (tester) async {
    final app = await pumpHub(tester, FakeServer());
    await tester.enterText(find.byType(TextField).first, 'sms');
    await tester.tap(find.byTooltip('Ask'));
    await settle(tester);
    await tapVisible(tester, find.text('Repository Evidence'));
    await tapVisible(tester, find.text('FrontlineSMS::getServices'));
    expect(app.server.calls('POST', '/api/explain'), isEmpty);
    await tapVisible(tester, find.text('Why this result'));
    expect(find.text('Semantic similarity'), findsOneWidget);
    await tapVisible(tester, find.text('Impact'));
    expect(app.server.calls('GET', '/api/impact').single.url.queryParameters['file'], contains('FrontlineSMS.php'));
    expect(find.text('Impact of changing '), findsOneWidget);
    await tapVisible(tester, find.text('Explain'));
    expect(app.server.lastBody('/api/explain')['chunk_id'], '1293');
    expect(find.text('Explanation'), findsOneWidget);
  });

  testWidgets('401 asks for the access code and retries; 429 shows the busy message', (tester) async {
    final server = FakeServer();
    server.queued['POST /api/ask'] = [Reply.fx('error_401', status: 401), Reply.fx('error_429', status: 429, headers: {'retry-after': '9'})];
    final app = await pumpHub(tester, server);
    await tester.enterText(find.byType(TextField).first, 'question one');
    await tester.tap(find.byTooltip('Ask'));
    await settle(tester);
    expect(find.text('Access code'), findsOneWidget);
    await tester.enterText(find.byType(TextField).last, 'secret-code');
    await tester.tap(find.text('Save'));
    await settle(tester);
    expect(app.settings.accessCode, 'secret-code');
    expect(server.calls('POST', '/api/ask').last.headers['X-Hub-Token'], 'secret-code');
    expect(find.text('Busy, try again in 9 s.'), findsOneWidget);
  });

  testWidgets('Code Search: formulated query, results, viewer with File history; 502 shows its error', (tester) async {
    final server = FakeServer();
    server.queued['GET /api/sourcegraph'] = [Reply.fx('error_502_sourcegraph', status: 502)];
    final app = await pumpHub(tester, server);
    await openTab(tester, 'Code Search');
    await tester.enterText(find.byType(TextField).first, 'verifyEntityLoaded');
    await tester.tap(find.byTooltip('Search'));
    await settle(tester);
    expect(find.text('Sourcegraph unavailable'), findsOneWidget);
    expect(find.textContaining('Too Many Requests'), findsOneWidget);
    await tester.tap(find.byTooltip('Search'));
    await settle(tester);
    expect(find.text('FORMULATED QUERY'), findsOneWidget);
    expect(find.textContaining('5 shown'), findsOneWidget);
    await tapVisible(tester, find.text('GetSetEntityTrait::verifyEntityLoaded'));
    expect(find.text('File history'), findsOneWidget);
    await tester.tap(find.text('File history'));
    await settle(tester);
    expect(app.server.calls('GET', '/api/history'), hasLength(1));
    expect(find.textContaining('Changed in 4 commits'), findsOneWidget);
    expectNoAiCalls(app.server);
  });

  testWidgets('Settings: rejects plain http to the internet; Test connection reports features', (tester) async {
    final server = FakeServer()..routes.remove('GET /api/scenarios');
    final app = await pumpHub(tester, server);
    await openTab(tester, 'Settings');
    await tester.enterText(find.byType(TextField).first, 'http://example.com');
    await tester.tap(find.text('Save'));
    await settle(tester);
    expect(find.textContaining('Plain http:// is allowed only'), findsOneWidget);
    await tester.enterText(find.byType(TextField).first, 'https://13-210-119-136.sslip.io');
    await tapVisible(tester, find.text('Test connection').last);
    await settle(tester, 10);
    expect(find.textContaining('database_ready = true'), findsOneWidget);
    expect(find.textContaining('7,569 chunks'), findsOneWidget);
    expect(find.textContaining('Scenarios (/api/scenarios): not on this server'), findsOneWidget);
    expect(find.text('Investigate (/api/investigate): available'), findsOneWidget);
    expect(app.settings.serverUrl, 'https://13-210-119-136.sslip.io');
    expectNoAiCalls(app.server);
  });

  testWidgets('light theme renders too', (tester) async {
    await pumpHub(tester, FakeServer(), dark: false);
    expect(find.textContaining('in seconds, not days.'), findsOneWidget);
    expect(HubTab.values.first, HubTab.ask);
  });
}
