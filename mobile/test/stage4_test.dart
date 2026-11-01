// Widget tests, stage 4: the AI Assistants screen (GET /api/assistants): the hub's MCP tools,
// one pane per assistant with its project config, Copy, and the older-server note.
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

import 'helpers.dart';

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
    expect(find.text('NO AI KEYS'), findsNWidgets(6));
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
}
