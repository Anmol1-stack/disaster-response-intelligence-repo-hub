// AI Assistants (GET /api/assistants): the hub's MCP server (rag/hub_mcp.py) that
// Claude Code, Cursor and Gemini CLI start, the tools it gives them and each
// assistant's project config, as the web page shows them. Static data, loaded
// once, no AI call. An older server without the endpoint gets a note instead.
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../core/api.dart';
import '../core/state.dart';
import '../core/util.dart';
import '../theme/icons.dart';
import '../theme/tokens.dart';
import '../widgets/common.dart';
import '../widgets/rich.dart';

const _subtitle = 'Use the hub from inside your AI coding assistant. The project ships an MCP server, the standard way '
    'assistants call outside tools, so Claude Code, Cursor and Gemini CLI can search the code, list API endpoints, '
    'check the impact of a change and ask grounded questions while you code. Every answer comes from the same index '
    'as this app.';

class AssistantsScreen extends StatefulWidget {
  const AssistantsScreen({super.key});
  @override
  State<AssistantsScreen> createState() => _AssistantsScreenState();
}

class _AssistantsScreenState extends State<AssistantsScreen> {
  Map<String, dynamic>? _data;
  String? _error;
  bool _missing = false;
  String _client = '';

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    final app = context.read<AppState>();
    try {
      final d = await app.api.get('/api/assistants');
      if (!mounted) return;
      final clients = maps(d['clients']);
      setState(() {
        _data = d;
        _client = clients.isEmpty ? '' : str(clients.first['id']);
      });
    } on ApiException catch (e) {
      if (!mounted) return;
      // FastAPI's own 404 ("Not Found") = an older server without the endpoint
      setState(() {
        if (e.notFound && e.message == 'Not Found') {
          _missing = true;
        } else {
          _error = e.message;
        }
      });
    }
  }

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    const pill = Tag('MCP · Claude Code · Cursor · Gemini CLI', tone: TagTone.amber, icon: 'plugs', big: true);
    final d = _data;
    if (d == null) {
      return PagePanel(title: 'AI Assistants', pill: pill, subtitle: _subtitle, children: [
        if (_missing)
          const Muted('This server is an older version without the AI Assistants endpoint (/api/assistants). '
              'Update the server to see the assistant setup.', size: 13)
        else if (_error != null)
          ErrorCard(message: _error!, title: 'AI Assistants unavailable')
        else
          const BusyLine('Loading the assistant setup…'),
      ]);
    }
    final server = mp(d['server']);
    final tools = maps(d['tools']);
    final clients = maps(d['clients']);
    final client = clients.firstWhere((x) => str(x['id']) == _client,
        orElse: () => clients.isEmpty ? <String, dynamic>{} : clients.first);
    final commands = maps(d['commands']).where((x) => str(x['client']) == str(client['id'])).toList();
    return PagePanel(title: 'AI Assistants', pill: pill, subtitle: _subtitle, children: [
      _Flow(server: str(server['name'], 'drih-hub')),
      SectionTitle('Tools your assistant gets (${tools.length})', top: 22),
      for (final t in tools) Padding(padding: const EdgeInsets.only(bottom: 10), child: _ToolCard(tool: t)),
      // "Try it live" needs POST /api/assistants/try, which came with the tools' input_schema
      if (tools.any((t) => t['input_schema'] is Map)) ...[
        const SectionTitle('Try it live'),
        _TryLive(tools: tools),
      ],
      const SectionTitle('Connect your assistant'),
      if (clients.isEmpty)
        const EmptyState(icon: 'plugs', text: 'The server lists no assistants.')
      else
        InfoCard(
          accent: c.teal,
          child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
            Segmented(
              options: [for (final x in clients) (str(x['id']), str(x['name']), str(x['icon']))],
              selected: str(client['id']),
              onChanged: (v) => setState(() => _client = v),
            ),
            const SizedBox(height: 12),
            _ClientPane(client: client, commands: commands),
          ]),
        ),
      const SectionTitle('Settings'),
      InfoCard(
        accent: c.teal,
        child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          Text('The server runs on the developer\'s computer with plain python3 (no extra packages) and talks to the hub '
              'over HTTP. Set these in the assistant\'s config when the hub is not on that computer:',
              style: HubFonts.sans(size: 13.5, color: c.text2, height: 1.5)),
          const SizedBox(height: 8),
          for (final e in maps(server['env']))
            Padding(
              padding: const EdgeInsets.only(bottom: 6),
              child: Wrap(spacing: 6, runSpacing: 4, crossAxisAlignment: WrapCrossAlignment.center, children: [
                InlineCode(str(e['name'])),
                Text(str(e['description']), style: HubFonts.sans(size: 13, color: c.text2, height: 1.4)),
              ]),
            ),
          const SizedBox(height: 6),
          Text('Check the setup from a terminal in the project folder:', style: HubFonts.sans(size: 13.5, color: c.text2)),
          const SizedBox(height: 8),
          _CopyBlock(text: str(server['check'], 'python3 rag/hub_mcp.py --check'), label: 'Copy command', language: 'bash'),
        ]),
      ),
    ]);
  }
}

/// You -> MCP server -> this hub's API -> the same index (the web page's `.assist-flow`, stacked for a phone).
class _Flow extends StatelessWidget {
  const _Flow({required this.server});
  final String server;

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    final steps = [('user', 'You ask your assistant'), ('plugs', '$server MCP server'), ('cloud-arrow-down', 'this hub\'s API'), ('database', 'the same code index')];
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      for (var i = 0; i < steps.length; i++) ...[
        Container(
          padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 9),
          decoration: BoxDecoration(color: c.surf, borderRadius: BorderRadius.circular(10), border: Border.all(color: c.line)),
          child: Row(children: [
            Icon(ph(steps[i].$1), size: 17, color: c.accent),
            const SizedBox(width: 8),
            Expanded(child: Text(steps[i].$2, style: HubFonts.sans(size: 13.5, color: c.text2))),
          ]),
        ),
        if (i < steps.length - 1) Padding(padding: const EdgeInsets.symmetric(vertical: 3), child: Icon(ph('arrow-down'), size: 15, color: c.text3)),
      ],
    ]);
  }
}

/// One MCP tool: name, AI-keys tag, title, description and its parameters.
class _ToolCard extends StatelessWidget {
  const _ToolCard({required this.tool});
  final Map<String, dynamic> tool;

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    final usesAi = boolOf(tool['uses_ai']);
    final params = strs(tool['parameters']);
    return InfoCard(
      accent: c.accent,
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Row(children: [
          Expanded(child: Align(alignment: Alignment.centerLeft, child: InlineCode(str(tool['name'])))),
          const SizedBox(width: 8),
          Tag(usesAi ? 'uses AI keys' : 'no AI keys', tone: usesAi ? TagTone.amber : TagTone.teal),
        ]),
        const SizedBox(height: 8),
        Text(str(tool['title']), style: HubFonts.sans(size: 15, weight: FontWeight.w600, color: c.text)),
        const SizedBox(height: 4),
        Text(str(tool['description']), style: HubFonts.sans(size: 13.5, color: c.text2, height: 1.45)),
        if (params.isNotEmpty) ...[
          const SizedBox(height: 8),
          Wrap(spacing: 5, runSpacing: 5, children: [for (final p in params) InlineCode(p)]),
        ],
      ]),
    );
  }
}

/// The picked assistant: its project file, the steps, the config to copy and its commands.
class _ClientPane extends StatelessWidget {
  const _ClientPane({required this.client, required this.commands});
  final Map<String, dynamic> client;
  final List<Map<String, dynamic>> commands;

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    final steps = strs(client['steps']);
    final config = const JsonEncoder.withIndent('  ').convert(client['config'] ?? const {});
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      Wrap(spacing: 6, runSpacing: 4, crossAxisAlignment: WrapCrossAlignment.center, children: [
        Icon(ph('file-code'), size: 15, color: c.text2),
        Text('Already in the project:', style: HubFonts.sans(size: 13, color: c.text2)),
        InlineCode(str(client['file'])),
      ]),
      const SizedBox(height: 10),
      for (var i = 0; i < steps.length; i++)
        Padding(
          padding: const EdgeInsets.only(bottom: 6),
          child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
            SizedBox(width: 22, child: Text('${i + 1}.', style: HubFonts.sans(size: 13.5, weight: FontWeight.w600, color: c.text2))),
            Expanded(child: Text(steps[i], style: HubFonts.sans(size: 13.5, color: c.text, height: 1.45))),
          ]),
        ),
      const SizedBox(height: 6),
      _CopyBlock(text: config, label: 'Copy config', language: 'json'),
      if (commands.isNotEmpty) ...[
        const MiniHeading('Project commands'),
        for (final cmd in commands)
          Padding(
            padding: const EdgeInsets.only(bottom: 6),
            child: Wrap(spacing: 6, runSpacing: 4, crossAxisAlignment: WrapCrossAlignment.center, children: [
              InlineCode(str(cmd['name'])),
              Text(str(cmd['description']), style: HubFonts.sans(size: 13, color: c.text2, height: 1.4)),
            ]),
          ),
      ],
      if (str(client['manual']).isNotEmpty) ...[
        const SizedBox(height: 8),
        Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Padding(padding: const EdgeInsets.only(top: 2), child: Icon(ph('info'), size: 14, color: c.text3)),
          const SizedBox(width: 6),
          Expanded(child: Muted(str(client['manual']), size: 12.5)),
        ]),
      ],
    ]);
  }
}

/// A code block with a Copy button above it (the web page's `.copy-block`).
class _CopyBlock extends StatelessWidget {
  const _CopyBlock({required this.text, required this.label, this.language});
  final String text;
  final String label;
  final String? language;

  @override
  Widget build(BuildContext context) => Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        Align(alignment: Alignment.centerRight, child: OutlineBtn(icon: 'copy', label: label, onTap: () => copyText(context, text))),
        const SizedBox(height: 6),
        CodeBlock(text, language: language, maxHeight: 320),
      ]);
}

/// Example arguments per tool, the same as the web page's ASSIST_EXAMPLES.
const _examples = {
  'ushahidi': {
    'hub_search': {'query': 'where is an incoming SMS report parsed'},
    'hub_ask': {'question': 'How does an incoming SMS become a post?'},
    'hub_endpoints': {'filter': 'posts'},
    'hub_impact': {'file': 'src/Ushahidi/DataSource/Twilio/TwilioController.php', 'start_line': 27},
    'hub_sourcegraph': {'query': 'TwilioController'},
  },
  'any': {
    'hub_search': {'query': 'where are tasks validated'},
    'hub_ask': {'question': 'How is a project created?'},
    'hub_endpoints': {'filter': 'project'},
    'hub_sourcegraph': {'query': 'project'},
  },
};

/// "Try it live" (POST /api/assistants/try): the app plays the assistant. The server runs the MCP
/// server's own code for the handshake, tools/list and one tools/call, and the app shows each message
/// and the text the assistant reads, as the web page does.
class _TryLive extends StatefulWidget {
  const _TryLive({required this.tools});
  final List<Map<String, dynamic>> tools;
  @override
  State<_TryLive> createState() => _TryLiveState();
}

class _TryLiveState extends State<_TryLive> {
  late String _tool = str(widget.tools.first['name']);
  final Map<String, TextEditingController> _fields = {};
  String _fieldsFor = '';
  Map<String, dynamic>? _result;
  String? _error;
  bool _busy = false;

  @override
  void dispose() {
    for (final f in _fields.values) {
      f.dispose();
    }
    super.dispose();
  }

  Map<String, dynamic> get _spec => widget.tools.firstWhere((t) => str(t['name']) == _tool, orElse: () => widget.tools.first);
  Map<String, dynamic> get _props => mp(mp(_spec['input_schema'])['properties'])..remove('repo');

  /// One text field per argument, filled with the example for the current code base (or the default).
  void _fill(String repo) {
    final key = '$_tool|$repo';
    if (_fieldsFor == key) return;
    _fieldsFor = key;
    for (final f in _fields.values) {
      f.dispose();
    }
    _fields.clear();
    final example = _examples[repo == 'ushahidi' ? 'ushahidi' : 'any']![_tool] ?? const {};
    _props.forEach((name, spec) {
      final value = example[name] ?? mp(spec)['default'] ?? '';
      _fields[name] = TextEditingController(text: '$value');
    });
  }

  Future<void> _run() async {
    final app = context.read<AppState>();
    final args = <String, dynamic>{};
    _fields.forEach((name, f) {
      final raw = f.text.trim();
      if (raw.isEmpty) return;
      args[name] = str(mp(_props[name])['type']) == 'integer' ? (int.tryParse(raw) ?? raw) : raw;
    });
    if (app.repoQuery.isNotEmpty) args['repo'] = app.selectedRepo;
    setState(() {
      _busy = true;
      _error = null;
      _result = null;
    });
    try {
      final d = await app.api.post('/api/assistants/try', {'tool': _tool, 'arguments': args});
      if (mounted) setState(() => _result = d);
    } on ApiException catch (e) {
      if (mounted) setState(() => _error = e.message);
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    final app = context.watch<AppState>();
    _fill(app.selectedRepo);
    final required = strs(mp(_spec['input_schema'])['required']);
    final usesAi = boolOf(_spec['uses_ai']);
    // a plain card: InfoCard's IntrinsicHeight mis-measures text fields with labels
    return Container(
      padding: const EdgeInsets.fromLTRB(14, 12, 14, 14),
      decoration: BoxDecoration(
        color: c.surf,
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: tint(c.violet, 45)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Text(
            'Pick a tool and run it. The app acts as the assistant: it sends the same MCP messages Claude Code, '
            'Cursor or Gemini CLI send, the hub\'s MCP server code answers them, and you see each message and the '
            'text the assistant reads.',
            style: HubFonts.sans(size: 13.5, color: c.text2, height: 1.5),
          ),
          const SizedBox(height: 12),
          HubSelect<String>(
            expand: true,
            value: _tool,
            tooltip: 'MCP tool',
            items: [for (final t in widget.tools) (str(t['name']), '${str(t['name'])} · ${str(t['title'])}')],
            onChanged: (v) => setState(() {
              _tool = v;
              _result = null;
              _error = null;
            }),
          ),
          const SizedBox(height: 6),
          Muted('Code base: ${str(app.currentRepoInfo?['label'], app.selectedRepo)} (change it in the menu)', size: 12.5),
          const SizedBox(height: 10),
          Wrap(
            spacing: 6,
            runSpacing: 4,
            crossAxisAlignment: WrapCrossAlignment.center,
            children: [
              Tag(usesAi ? 'uses AI keys' : 'no AI keys', tone: usesAi ? TagTone.amber : TagTone.teal),
              Text(str(_spec['description']), style: HubFonts.sans(size: 13, color: c.text2, height: 1.4)),
            ],
          ),
          const SizedBox(height: 10),
          if (_fields.isEmpty) const Muted('This tool takes no arguments.', size: 13),
          for (final e in _fields.entries)
            Padding(
              padding: const EdgeInsets.only(bottom: 8),
              child: TextField(
                controller: e.value,
                keyboardType: str(mp(_props[e.key])['type']) == 'integer' ? TextInputType.number : TextInputType.text,
                style: HubFonts.mono(size: 13.5, color: c.text),
                decoration: InputDecoration(
                  labelText: required.contains(e.key) ? '${e.key} (required)' : e.key,
                  hintText: str(mp(_props[e.key])['description']),
                  isDense: true,
                  border: const OutlineInputBorder(),
                ),
              ),
            ),
          Align(
            alignment: Alignment.centerLeft,
            child: SendButton(icon: 'play', label: 'Run the tool', busy: _busy, onTap: _busy ? null : _run),
          ),
          if (_busy) ...[const SizedBox(height: 10), BusyLine('The assistant is calling $_tool…')],
          if (_error != null) ...[const SizedBox(height: 10), ErrorCard(message: _error!, title: 'Tool call failed')],
          if (_result != null) _TryResult(data: _result!),
        ],
      ),
    );
  }
}

/// The three JSON-RPC exchanges (handshake, discover tools, call the tool) and the text the assistant reads.
class _TryResult extends StatelessWidget {
  const _TryResult({required this.data});
  final Map<String, dynamic> data;

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    const enc = JsonEncoder.withIndent('  ');
    final labels = [
      ('plugs', 'Handshake', 'initialize: assistant and server agree on the protocol version'),
      ('list-checks', 'Discover tools', 'tools/list: the assistant learns which tools the hub offers'),
      ('lightning', 'Call the tool', 'tools/call ${str(data['tool'])}: the server asks the hub\'s API and returns text'),
    ];
    final exchanges = maps(data['exchanges']);
    final isError = boolOf(data['is_error']);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        const SizedBox(height: 12),
        for (var i = 0; i < exchanges.length; i++)
          Theme(
            data: Theme.of(context).copyWith(dividerColor: Colors.transparent),
            // its own Material: the ListTile inside paints its ink there, not under the card's colour
            child: Material(
              type: MaterialType.transparency,
              child: ExpansionTile(
                initiallyExpanded: i == 2,
                tilePadding: EdgeInsets.zero,
                leading: Icon(ph(i < labels.length ? labels[i].$1 : 'dot'), size: 18, color: c.accent),
                title: Text(
                  '${i + 1}. ${i < labels.length ? labels[i].$2 : 'Message'}  ·  ${exchanges[i]['ms']} ms',
                  style: HubFonts.sans(size: 14, weight: FontWeight.w600, color: c.text),
                ),
                subtitle: Text(i < labels.length ? labels[i].$3 : '', style: HubFonts.sans(size: 12, color: c.text3)),
                children: [
                  const MiniHeading('Assistant sends'),
                  CodeBlock(enc.convert(exchanges[i]['request']), language: 'json', maxHeight: 220),
                  const MiniHeading('MCP server answers'),
                  CodeBlock(enc.convert(exchanges[i]['response']), language: 'json', maxHeight: 260),
                  const SizedBox(height: 8),
                ],
              ),
            ),
          ),
        MiniHeading('What the assistant reads (${data['ms']} ms)'),
        CodeBlock(str(data['text'], '(empty)'), language: null, maxHeight: 420),
        const SizedBox(height: 8),
        Muted(
          isError ? 'The tool reported an error: the assistant would see this text.' : 'The assistant quotes these files and lines in its reply to you. Everything above came from the hub\'s index, not from the AI model.',
          size: 12.5,
        ),
      ],
    );
  }
}
