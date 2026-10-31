// Widget tests, stage 2: API Catalog + Example request, Concept Map (Explanations and Connections), Repository, About.
import 'package:drih_hub/widgets/evidence.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'helpers.dart';

void main() {
  setUp(toolResultCache.clear);

  testWidgets('API Catalog: count badge, filters, Example request tabs, Ask about it', (tester) async {
    final app = await pumpHub(tester, FakeServer());
    await openTab(tester, 'API Catalog');
    expect(find.text('215 of 215 endpoints'), findsOneWidget);
    await tester.tap(find.byTooltip('Open navigation menu'));
    await settle(tester);
    expect(find.descendant(of: find.byType(Drawer), matching: find.text('215')), findsOneWidget);
    await tester.tap(find.descendant(of: find.byType(Drawer), matching: find.text('API Catalog')));
    await settle(tester);

    await tester.enterText(find.byType(TextField).first, 'categories');
    await settle(tester);
    final filtered = find.textContaining(' of 215 endpoints');
    expect(filtered, findsOneWidget);
    expect((tester.widget<Text>(filtered)).data, isNot('215 of 215 endpoints'));

    await tapVisible(tester, find.text('Example request'));
    expect(app.server.calls('GET', '/api/catalog/example'), hasLength(1));
    expect(find.text('needs a login token'), findsOneWidget);
    await tapVisible(tester, find.text('Rules (10)'));
    expect(find.textContaining('CategoryRequest'), findsWidgets);
    await tapVisible(tester, find.text('cURL'));
    expect(find.text('Copy cURL'), findsOneWidget);
    await tapVisible(tester, find.text('What comes back'));
    expect(find.textContaining('CategoryResource'), findsWidgets);

    await tapVisible(tester, find.text('Ask about it'));
    expect(find.text('Understand '), findsNothing); // switched to Ask; the composer holds the question
    expect(find.textContaining('who is allowed to call it?'), findsOneWidget);
    expectNoAiCalls(app.server);
  });

  testWidgets('Concept Map: briefing, Learn next and Ask chips; Connections drill-down and blast radius', (tester) async {
    final app = await pumpHub(tester, FakeServer());
    await openTab(tester, 'Concept Map');
    expect(find.textContaining('10 concepts'), findsOneWidget);
    await tapVisible(tester, find.text('Reports (posts)'));
    expect(find.text('WHAT IT IS'), findsOneWidget);
    expect(find.text('START READING HERE'), findsOneWidget);
    expect(find.text('PostRepository::findById'), findsWidgets);
    expect(app.server.calls('POST', '/api/explain'), isEmpty);

    await tapVisible(tester, find.text('Connections'), scrollable: find.byType(Scrollable).first);
    await settle(tester);
    expect(find.text('How the parts connect'), findsOneWidget);
    expect(find.text('STRONGEST LINKS'), findsOneWidget);

    final search = find.widgetWithText(TextField, 'Find a class or file: PostRepository, TwilioController…');
    await tester.ensureVisible(search);
    await tester.enterText(search, 'PostRepository');
    await tester.pump(const Duration(milliseconds: 300));
    await settle(tester);
    expect(app.server.calls('GET', '/api/codemap/search'), hasLength(1));
    await tapVisible(tester, find.descendant(of: find.byType(InkWell), matching: find.text('PostRepository')));
    expect(app.server.calls('GET', '/api/codemap/file'), hasLength(1));
    expect(find.text('If you change this file'), findsOneWidget);
    expect(find.text('high risk'), findsOneWidget);
    expectNoAiCalls(app.server);
  });

  testWidgets('Repository and About pages render the server data and the web texts', (tester) async {
    await pumpHub(tester, FakeServer());
    await openTab(tester, 'Repository');
    expect(find.text('Ushahidi Platform'), findsOneWidget);
    expect(find.text('What does this repository contain?'), findsOneWidget);
    expect(find.textContaining('5,697 indexed chunks'), findsOneWidget);
    await openTab(tester, 'About');
    expect(find.text('Disaster Response Intelligence Repo Hub'), findsOneWidget);
    expect(find.text('STEP 7'), findsOneWidget);
  });
}
