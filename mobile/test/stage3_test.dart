// Widget tests, stage 3: Scenarios, Investigate, Test Dataset, History; older-server fallbacks;
// and a sweep over every screen proving that no AI endpoint is called without a tap.
import 'package:drih_hub/widgets/evidence.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'helpers.dart';

void main() {
  setUp(toolResultCache.clear);

  testWidgets('opening every screen calls no AI endpoint', (tester) async {
    final app = await pumpHub(tester, FakeServer());
    for (final tab in ['Investigate', 'Scenarios', 'Code Search', 'API Catalog', 'Concept Map', 'Test Dataset', 'History', 'Repository', 'AI Assistants', 'About', 'Settings', 'Ask']) {
      await openTab(tester, tab);
    }
    expectNoAiCalls(app.server);
    expect(app.server.calls('GET', '/api/investigate'), hasLength(1)); // the 405 probe, nothing runs
  });

  testWidgets('Scenarios: story, steps, compare, Impact and Connections', (tester) async {
    final app = await pumpHub(tester, FakeServer());
    await openTab(tester, 'Scenarios');
    expect(find.text('A citizen texts about a flash flood'), findsWidgets);
    expect(find.text('STEP 1 OF 9'), findsOneWidget);
    await tapVisible(tester, find.text('Next'));
    expect(find.text('STEP 2 OF 9'), findsOneWidget);
    await tapVisible(tester, find.text('Back'));
    expect(find.text('STEP 1 OF 9'), findsOneWidget);

    await tapVisible(tester, find.text('A volunteer submits a report from the app'), scrollable: find.byType(Scrollable).first);
    expect(find.text('Compare'), findsOneWidget);
    await tapVisible(tester, find.text('Compare'));
    expect(find.text('Same job, two generations of the code'), findsOneWidget);
    expect(find.text('V3 API (OLDER)'), findsWidgets);
    await tapVisible(tester, find.text('V5 API (current)'));
    expect(find.textContaining('POST /api/v5/posts'), findsWidgets);
    await tapVisible(tester, find.text('Impact'));
    expect(app.server.calls('GET', '/api/impact'), hasLength(1));
    await tapVisible(tester, find.text('Connections'));
    expect(app.server.calls('GET', '/api/codemap/file').single.url.queryParameters['path'], contains('PostController.php'));
    expectNoAiCalls(app.server);
  });

  testWidgets('older server: Scenarios and Investigate missing (404) show a note; Test Dataset falls back', (tester) async {
    final server = FakeServer()
      ..routes.remove('GET /api/scenarios')
      ..routes.remove('GET /api/investigate')
      ..routes.remove('GET /api/questions')
      ..routes.remove('GET /api/repos');
    await pumpHub(tester, server);
    await openTab(tester, 'Scenarios');
    expect(find.textContaining('without Scenarios'), findsOneWidget);
    await openTab(tester, 'Investigate');
    expect(find.textContaining('without Investigate'), findsOneWidget);
    await openTab(tester, 'Test Dataset');
    expect(find.text('33 QUESTIONS · GROUND TRUTH'), findsOneWidget);
    expect(find.textContaining('no /api/questions'), findsOneWidget);
  });

  testWidgets('Investigate: rule-based trace without AI, then the AI crew report', (tester) async {
    final server = FakeServer();
    final app = await pumpHub(tester, server);
    await openTab(tester, 'Investigate');
    await tester.tap(find.text('AI AGENTS'));
    await settle(tester);
    await tapVisible(tester, find.text('Empty Twilio SMS reports'));
    final body = server.lastBody('/api/investigate');
    expect(body['use_ai'], isFalse);
    expect(body['repo'], 'ushahidi');
    expect(body['incident'], contains('Twilio'));
    expect(find.text('rule-based trace'), findsOneWidget);
    expect(find.text('Incident report'), findsOneWidget);
    expect(find.text('Evidence the trace found'), findsOneWidget);

    server.routes['POST /api/investigate'] = 'investigate_agents';
    await tester.ensureVisible(find.text('AI AGENTS'));
    await tester.tap(find.text('AI AGENTS'));
    await settle(tester);
    await tapVisible(tester, find.byTooltip('Investigate'), scrollable: find.byType(Scrollable).first);
    expect(server.lastBody('/api/investigate')['use_ai'], isTrue);
    expect(find.text('What each agent found'), findsOneWidget);
    expect(find.text('AI agents'), findsOneWidget);
    expect(app.server.calls('POST', '/api/investigate'), hasLength(2));
  });

  testWidgets('Test Dataset asks a question on tap; History saves it and Clear removes it', (tester) async {
    final app = await pumpHub(tester, FakeServer());
    await openTab(tester, 'Test Dataset');
    expect(find.text('33 QUESTIONS · GROUND TRUTH'), findsOneWidget);
    await tapVisible(tester, find.text('Where is the EntityExists contract defined?'));
    expect(app.server.lastBody('/api/ask')['question'], 'Where is the EntityExists contract defined?');
    expect(find.text('AI Summary'), findsOneWidget);

    await openTab(tester, 'History');
    expect(find.text('1 SAVED'), findsOneWidget);
    await tester.tap(find.text('Where is the EntityExists contract defined?'));
    await settle(tester);
    expect(find.textContaining('Incoming SMS reports arrive'), findsOneWidget);
    await tester.tap(find.text('Clear'));
    await settle(tester);
    await tester.tap(find.widgetWithText(FilledButton, 'Clear'));
    await settle(tester);
    expect(app.history.count, 0);
    expect(find.textContaining('No questions asked yet'), findsOneWidget);
  });
}
