// Widget tests, stage 4: the AI Assistants screen (GET /api/assistants): the hub's MCP tools,
// one pane per assistant with its project config, Copy, and the older-server note.
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:drih_hub/core/state.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:provider/provider.dart';

import 'helpers.dart';

AppState hubState(WidgetTester tester) => Provider.of<AppState>(tester.element(find.byType(Scaffold).first), listen: false);

void main() {
  testWidgets('AI Assistants: tools, one pane per assistant, copy the config, no AI call', (tester) async {
    final copied = <String>[];
    tester.binding.defaultBinaryMessenger.setMockMethodCallHandler(SystemChannels.platform, (call) async {
      if (call.method == 'Clipboard.setData') copied.add(((call.arguments as Map)['text'] ?? '') as String);
      return null;
    });
    addTearDown(() => tester.binding.defaultBinaryMessenger.setMockMethodCallHandler(SystemChannels.platform, null));

    final app = await pumpHub(tester, FakeServer());
    await openTab(tester, 'AI Assistants');

    expect(app.server.calls('GET', '/api/assistants'), hasLength(1));
    expect(find.text('Tools your assistant gets (7)'), findsOneWidget);
    for (final tool in ['hub_search', 'hub_ask', 'hub_endpoints', 'hub_impact', 'hub_concept', 'hub_sourcegraph', 'hub_repos']) {
      expect(find.text(tool), findsOneWidget, reason: tool);
    }
    expect(find.text('USES AI KEYS'), findsOneWidget);
    // 6 tool cards + the tag of the tool picked in Try it live (hub_search)
    expect(find.text('NO AI KEYS'), findsNWidgets(7));
    expect(find.text('drih-hub MCP server'), findsOneWidget);

    // Claude Code is the first pane: its project file, steps and config
    expect(find.text('.mcp.json'), findsOneWidget);
    await tapVisible(tester, find.text('Copy config'));
    expect(copied.single, allOf(contains('"drih-hub"'), contains('rag/hub_mcp.py'), contains(r'${HUB_TOKEN:-}')));

    // Gemini CLI: its settings file and the two project commands
    await tapVisible(tester, find.text('Gemini CLI'));
    expect(find.text('.gemini/settings.json'), findsOneWidget);
    expect(find.text('/hub:search'), findsOneWidget);
    expect(find.text('/hub:ask'), findsOneWidget);
    expect(find.text('.mcp.json'), findsNothing);

    // Cursor
    await tapVisible(tester, find.text('Cursor'));
    expect(find.text('.cursor/mcp.json'), findsOneWidget);

    // Settings: the environment variables and the check command
    expect(find.text('HUB_URL'), findsOneWidget);
    expect(find.text('HUB_TOKEN'), findsOneWidget);
    await tapVisible(tester, find.text('Copy command'));
    expect(copied.last, 'python3 rag/hub_mcp.py --check');
    expectNoAiCalls(app.server);
  });

  testWidgets('AI Assistants on an older server without /api/assistants shows a note', (tester) async {
    await pumpHub(tester, FakeServer()..routes.remove('GET /api/assistants'));
    await openTab(tester, 'AI Assistants');
    expect(find.textContaining('without the AI Assistants endpoint'), findsOneWidget);
  });

  testWidgets('AI Assistants shows the server\'s message when the request fails', (tester) async {
    await pumpHub(tester, FakeServer({'GET /api/assistants': Reply(503, '{"error":"The hub is restarting"}')}));
    await openTab(tester, 'AI Assistants');
    expect(find.text('AI Assistants unavailable'), findsOneWidget);
    expect(find.text('The hub is restarting'), findsOneWidget);
  });

  testWidgets('AI Assistants in the light theme', (tester) async {
    await pumpHub(tester, FakeServer(), dark: false);
    await openTab(tester, 'AI Assistants');
    expect(find.text('Tools your assistant gets (7)'), findsOneWidget);
  });

  testWidgets('Try it live: runs one MCP tool through POST /api/assistants/try and shows the messages', (tester) async {
    final app = await pumpHub(tester, FakeServer());
    await openTab(tester, 'AI Assistants');
    expect(find.text('Try it live'), findsOneWidget);
    // hub_search is first, with the Ushahidi example question already filled in
    expect(find.widgetWithText(TextField, 'where is an incoming SMS report parsed'), findsOneWidget);
    await tapVisible(tester, find.text('Run the tool'));
    await settle(tester);
    final body = app.server.lastBody('/api/assistants/try');
    expect(body['tool'], 'hub_search');
    expect(body['arguments'], containsPair('query', 'where is an incoming SMS report parsed'));
    expect(find.textContaining('1. Handshake'), findsOneWidget);
    expect(find.textContaining('2. Discover tools'), findsOneWidget);
    expect(find.textContaining('3. Call the tool'), findsOneWidget);
    expect(find.textContaining('WHAT THE ASSISTANT READS'), findsOneWidget);
    expect(find.textContaining('SMSSyncController::incoming', findRichText: true), findsWidgets);
    expectNoAiCalls(app.server);
  });

  testWidgets('Try it live is left out on a server whose tools have no input_schema (no /try endpoint)', (tester) async {
    final old = fixtureJson('assistants');
    for (final t in (old['tools'] as List)) {
      (t as Map).remove('input_schema');
    }
    await pumpHub(tester, FakeServer({'GET /api/assistants': Reply(200, jsonEncode(old))}));
    await openTab(tester, 'AI Assistants');
    expect(find.text('Try it live'), findsNothing);
    expect(find.text('Connect your assistant'), findsOneWidget);
  });

  testWidgets('Tabs the server hides (hidden_features) are left out of the menu', (tester) async {
    final stats = fixtureJson('stats')..['hidden_features'] = ['scenarios'];
    await pumpHub(tester, FakeServer({'GET /api/stats': Reply(200, jsonEncode(stats))}));
    final state = hubState(tester);
    expect(state.isHidden(HubTab.scenarios), isTrue);
    expect(state.isHidden(HubTab.investigate), isFalse);
    state.go(HubTab.scenarios);
    expect(state.tab, HubTab.ask);
  });

  testWidgets('A server with the picker off keeps the app on its default code base', (tester) async {
    final stats = fixtureJson('stats')..['repo_picker'] = false;
    await pumpHub(tester, FakeServer({'GET /api/stats': Reply(200, jsonEncode(stats))}), prefs: {'repo': 'tasking_manager'});
    final state = hubState(tester);
    expect(state.pickerOff, isTrue);
    expect(state.selectedRepo, state.defaultRepo);
  });
}
