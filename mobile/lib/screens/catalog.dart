// API Catalog (GET /api/catalog): endpoint -> controller -> method, read from the
// route files; "Example request" (GET /api/catalog/example) with body, cURL, rules
// and the status codes the tests expect. No LLM except the Explain button.
import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../core/api.dart';
import '../core/state.dart';
import '../core/util.dart';
import '../theme/icons.dart';
import '../theme/tokens.dart';
import '../widgets/common.dart';
import '../widgets/evidence.dart';
import '../widgets/rich.dart';

class CatalogScreen extends StatefulWidget {
  const CatalogScreen({super.key});
  @override
  State<CatalogScreen> createState() => _CatalogScreenState();
}

class _CatalogScreenState extends State<CatalogScreen> {
  final _filter = TextEditingController();
  String _version = '';
  String _method = '';
  Map<String, dynamic>? _data;
  String? _error;
  int _shown = 40;

  @override
  void initState() {
    super.initState();
    _load();
  }

  @override
  void dispose() {
    _filter.dispose();
    super.dispose();
  }

  Future<void> _load() async {
    final app = context.read<AppState>();
    try {
      final data = await app.api.get('/api/catalog', query: app.repoQuery);
      if (!mounted) return;
      setState(() => _data = data);
      app.setCatalogCount(intOr(data['count']));
    } on ApiException catch (e) {
      if (mounted) setState(() => _error = e.message);
    }
  }

  @override
  Widget build(BuildContext context) {
    final app = context.watch<AppState>();
    final label = str(app.currentRepoInfo?['label'], 'the Ushahidi platform');
    final d = _data;
    List<Map<String, dynamic>> shown = [];
    final children = <Widget>[];
    if (d != null) {
      final words = _filter.text.toLowerCase().split(RegExp(r'\s+')).where((w) => w.isNotEmpty).toList();
      shown = maps(d['endpoints']).where((e) {
        if (_version.isNotEmpty && str(e['version']) != _version) return false;
        if (_method.isNotEmpty && str(e['method']) != _method) return false;
        final h = mp(e['handler']);
        final text = '${e['method']} ${e['path']} ${e['controller']} ${e['action']} ${strs(e['middleware']).join(' ')} ${str(h['file'])}'.toLowerCase();
        return words.every(text.contains);
      }).toList();
      final auth = shown.where((e) => strs(e['middleware']).any((m) => m.startsWith('auth'))).length;
      children.addAll([
        Wrap(spacing: 6, runSpacing: 6, children: [
          MetaChip(icon: 'plugs-connected', label: '${shown.length} of ${intOr(d['count'])} endpoints', tone: ChipTone.strong),
          MetaChip(icon: 'lock-simple', label: '$auth need a login', tooltip: 'Endpoints whose route group requires a logged-in user'),
          MetaChip(icon: 'files', label: '${lst(d['route_files']).length} route files', tooltip: 'Route files read: ${strs(d['route_files']).join(', ')}'),
          MetaChip(icon: 'link', label: '${intOr(d['resolved'])} linked to code', tooltip: 'Endpoints whose handler method was found in the index'),
        ]),
        const SizedBox(height: 12),
        if (shown.isEmpty) const EmptyState(icon: 'funnel-x', text: 'No endpoint matches this filter.'),
        for (final e in shown.take(_shown)) Padding(padding: const EdgeInsets.only(bottom: 8), child: CatalogRow(endpoint: e, key: ValueKey('${e['method']} ${e['path']} ${e['controller']}@${e['action']}'))),
        if (shown.length > _shown)
          Center(child: OutlineBtn(icon: 'caret-down', label: 'Show more (${shown.length - _shown} left)', onTap: () => setState(() => _shown += 60))),
      ]);
    } else if (_error != null) {
      children.add(ErrorCard(message: _error!, title: 'API catalog unavailable'));
    } else {
      children.add(const BusyLine('Loading the endpoints…'));
    }
    final versions = d == null ? <String>[] : (maps(d['endpoints']).map((e) => str(e['version'])).where((v) => v.isNotEmpty).toSet().toList()..sort((a, b) => b.compareTo(a)));
    return PagePanel(
      title: 'API Catalog',
      pill: const Tag('from the route files · no LLM', tone: TagTone.teal, icon: 'plugs-connected', big: true),
      subtitle:
          'Every HTTP endpoint $label declares, read straight from its route files: method, path and middleware, then the controller method that handles it, linked to the exact lines. Use it to see what a client can call, which endpoints need a login, and where to start reading.',
      children: [
        HubSearchBox(
          controller: _filter,
          compact: true,
          icon: 'funnel',
          maxLength: 200,
          hint: 'Filter: posts, surveys, auth:api, PostController, {id}…',
          onChanged: (_) => setState(() => _shown = 40),
        ),
        const SizedBox(height: 8),
        Row(children: [
          Expanded(
            child: HubSelect<String>(
              expand: true,
              value: _version,
              tooltip: 'API version',
              items: [('', 'All versions'), for (final v in versions) (v, v)],
              onChanged: (v) => setState(() => _version = v),
            ),
          ),
          const SizedBox(width: 8),
          Expanded(
            child: HubSelect<String>(
              expand: true,
              value: _method,
              tooltip: 'HTTP method',
              items: const [('', 'All methods'), ('GET', 'GET'), ('POST', 'POST'), ('PUT', 'PUT'), ('PATCH', 'PATCH'), ('DELETE', 'DELETE'), ('OPTIONS', 'OPTIONS')],
              onChanged: (v) => setState(() => _method = v),
            ),
          ),
        ]),
        const SizedBox(height: 12),
        ...children,
      ],
    );
  }
}

/// One endpoint with Explain, Example request and Ask about it.
class CatalogRow extends StatefulWidget {
  const CatalogRow({super.key, required this.endpoint});
  final Map<String, dynamic> endpoint;
  @override
  State<CatalogRow> createState() => _CatalogRowState();
}

class _CatalogRowState extends State<CatalogRow> {
  final _slot = ToolSlot();
  Map<String, dynamic>? _example;
  String? _exampleError;
  bool _exampleLoading = false;

  @override
  void dispose() {
    _slot.cancel?.cancel();
    super.dispose();
  }

  Future<void> _runExample() async {
    if (_example != null || _exampleError != null) {
      setState(() {
        _example = null;
        _exampleError = null;
      });
      return;
    }
    final app = context.read<AppState>();
    final e = widget.endpoint;
    final key = 'example|${e['method']} ${e['path']}|${app.selectedRepo}';
    final hit = toolResultCache[key];
    if (hit != null) {
      setState(() => _example = hit);
      return;
    }
    setState(() => _exampleLoading = true);
    try {
      final data = await app.api.get('/api/catalog/example', query: {'method': str(e['method']), 'path': str(e['path']), ...app.repoQuery});
      toolResultCache[key] = data;
      if (mounted) setState(() => _example = data);
    } on ApiException catch (err) {
      if (mounted) setState(() => _exampleError = err.message);
    } finally {
      if (mounted) setState(() => _exampleLoading = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    final app = context.read<AppState>();
    final e = widget.endpoint;
    final h = e['handler'] == null ? null : mp(e['handler']);
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      EndpointLine(endpoint: e, trailing: [
        if (h != null && !boolOf(h['class_only']))
          ActionBtn(
            icon: 'sparkle',
            label: 'Explain',
            busy: _slot.loading,
            tooltip: 'Ask the LLM what this handler does',
            onTap: () => runChunkTool(context, _slot, 'explain', {
              'file': h['file'], 'start_line': h['start_line'], 'end_line': h['end_line'], 'repo': app.selectedRepo, 'class': e['controller'], 'method': e['action'], 'type': 'method',
            }, () => setState(() {})),
          ),
        ActionBtn(
          icon: 'paper-plane-tilt',
          label: 'Example request',
          busy: _exampleLoading,
          tooltip: 'What to send and what comes back, from the validation rules and the project\'s own tests (no AI)',
          onTap: _runExample,
        ),
        ActionBtn(
          icon: 'chat-circle-dots',
          label: 'Ask about it',
          tooltip: 'Put a question about this endpoint into Ask',
          onTap: () => context.read<ChatController>().fill('What does ${e['method']} ${e['path']} do, and who is allowed to call it?'),
        ),
      ]),
      if (_slot.kind != null) Padding(padding: const EdgeInsets.only(top: 8), child: ToolResultView(slot: _slot, onClose: () => setState(_slot.close))),
      if (_exampleLoading) const Padding(padding: EdgeInsets.only(top: 8), child: BusyLine('Reading the validation rules and the project\'s own tests…')),
      if (_exampleError != null) Padding(padding: const EdgeInsets.only(top: 8), child: ErrorCard(message: _exampleError!, title: 'Example unavailable')),
      if (_example != null)
        Padding(
          padding: const EdgeInsets.only(top: 8),
          child: Container(
            padding: const EdgeInsets.all(12),
            decoration: BoxDecoration(color: c.surf, borderRadius: BorderRadius.circular(12), border: Border.all(color: c.line2)),
            child: ExampleView(data: _example!, onClose: () => setState(() => _example = null)),
          ),
        ),
    ]);
  }
}

/// exampleHtml: Request / cURL / Rules / What comes back.
class ExampleView extends StatefulWidget {
  const ExampleView({super.key, required this.data, required this.onClose});
  final Map<String, dynamic> data;
  final VoidCallback onClose;
  @override
  State<ExampleView> createState() => _ExampleViewState();
}

class _ExampleViewState extends State<ExampleView> {
  String _pane = 'request';

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    final app = context.read<AppState>();
    final d = widget.data;
    final repo = str(d['repo'], app.selectedRepo);
    final e = mp(d['endpoint']);
    final t = d['test_example'] == null ? null : mp(d['test_example']);
    final rules = maps(d['rules']);
    Widget source(String icon, List<InlineSpan> spans) => Padding(
          padding: const EdgeInsets.only(bottom: 8),
          child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Padding(padding: const EdgeInsets.only(top: 2), child: Icon(ph(icon), size: 14, color: c.teal)),
            const SizedBox(width: 7),
            Expanded(child: Text.rich(TextSpan(style: HubFonts.sans(size: 13.5, color: c.text2, height: 1.5), children: spans))),
          ]),
        );
    InlineSpan link(String text, String file, Object? line) => WidgetSpan(
          alignment: PlaceholderAlignment.baseline,
          baseline: TextBaseline.alphabetic,
          child: InkWell(
            onTap: () => openUrl(context, app.githubLink(file, line, line, repo)),
            child: Text(text, style: HubFonts.sans(size: 13.5, color: c.blue).copyWith(decoration: TextDecoration.underline, decorationColor: c.blue)),
          ),
        );
    InlineSpan code(String text) => WidgetSpan(alignment: PlaceholderAlignment.middle, child: InlineCode(text));

    final request = <Widget>[];
    final source0 = str(d['body_source']);
    if (source0 == 'test' && t != null) {
      request.add(source('seal-check', [
        const TextSpan(text: 'A real request from the project\'s own tests: '),
        link('“${str(t['scenario'])}”', str(t['file']), t['line']),
        TextSpan(text: ', sent as ${str(t['as'])}, expected ${str(t['status'])}.'),
      ]));
    } else if (source0 == 'rules') {
      request.add(source('magic-wand', [const TextSpan(text: 'No test sends a body here, so this one is made from the validation rules: required fields only, with example values.')]));
    } else if (source0 == 'docs') {
      request.add(source('book-open', [const TextSpan(text: 'Made from the handler\'s API documentation (its Swagger block): the documented fields with their example values.')]));
    } else if (source0 == 'model') {
      final model = d['request_class'] == null ? '' : str(mp(d['request_class'])['name']);
      request.add(source('brackets-curly', [
        const TextSpan(text: 'Made from the request model the handler takes'),
        if (model.isNotEmpty) ...[const TextSpan(text: ' ('), code(model), const TextSpan(text: ')')],
        const TextSpan(text: ': its fields, with example values for their types.'),
      ]));
    } else if (['POST', 'PUT', 'PATCH'].contains(str(e['method']))) {
      request.add(source('info', [const TextSpan(text: 'No test sends a body to this endpoint and no validation class was found, so there is no example body.')]));
    } else {
      request.add(source('info', [
        TextSpan(text: 'A ${str(e['method'])} request has no body'),
        if (t != null) ...[const TextSpan(text: '; the project\'s test '), link('“${str(t['scenario'])}”', str(t['file']), t['line']), TextSpan(text: ' calls it as ${str(t['as'])}')],
        const TextSpan(text: '.'),
      ]));
    }
    if (d['body'] != null) request.add(CodeBlock(jsonPretty(d['body']), language: 'json', maxHeight: 340));

    final rc = d['request_class'] == null ? null : mp(d['request_class']);
    final rulesPane = <Widget>[];
    if (rc != null) {
      rulesPane.add(source('shield-check', [
        const TextSpan(text: 'Checked by '),
        link(str(rc['name']), str(rc['file']), rc['line']),
        if (str(rc['rules_method']).isNotEmpty) TextSpan(text: ' (${str(rc['rules_method'])}())'),
        const TextSpan(text: ' before the controller runs; a failing rule returns 422 with the field errors.'),
      ]));
      if (rules.isEmpty) rulesPane.add(const Muted('No rules for this HTTP verb.'));
      for (final f in rules) {
        final words = strs(f['rules']).map(ruleWords).whereType<String>().where((w) => w != 'required').toList();
        final allowed = lst(f['allowed']).map(str).toList();
        final custom = strs(f['custom']);
        rulesPane.add(Container(
          padding: const EdgeInsets.symmetric(vertical: 8),
          decoration: BoxDecoration(border: Border(bottom: BorderSide(color: c.line))),
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Wrap(spacing: 8, crossAxisAlignment: WrapCrossAlignment.center, children: [
              InlineCode(str(f['field'])),
              boolOf(f['required']) ? const Tag('required', tone: TagTone.amber) : const Muted('optional', size: 12),
            ]),
            const SizedBox(height: 4),
            Text.rich(TextSpan(style: HubFonts.sans(size: 13, color: c.text, height: 1.5), children: [
              TextSpan(text: words.join(', ')),
              if (allowed.isNotEmpty) ...[TextSpan(text: '${words.isNotEmpty ? '; ' : ''}one of: '), for (final a in allowed) ...[code(a), const TextSpan(text: ' ')]],
              if (custom.isNotEmpty) TextSpan(text: '${words.isNotEmpty || allowed.isNotEmpty ? '; ' : ''}custom check: ${custom.join(', ')}', style: HubFonts.sans(size: 13, color: c.text3)),
            ])),
          ]),
        ));
      }
    } else {
      rulesPane.add(const Muted('This handler takes no form request (some endpoints validate inside their use case), so there are no rules to list.'));
    }

    final res = d['resource'] == null ? null : mp(d['resource']);
    final outcomes = maps(d['outcomes']);
    final counts = mp(d['status_counts']).entries.map((x) => '${x.key} × ${x.value}').join(', ');
    final responsePane = <Widget>[
      if (res != null) source('brackets-curly', [const TextSpan(text: 'The JSON is built at run time by '), link(str(res['name']), str(res['file']), 1), const TextSpan(text: ' from the saved record.')]),
      if (t != null && strs(t['checks']).isNotEmpty)
        source('check-square', [const TextSpan(text: 'The test checks these properties: '), for (final x in strs(t['checks'])) ...[code(x), const TextSpan(text: ' ')]]),
      if (outcomes.isEmpty)
        const Muted('No test of the project calls this endpoint.')
      else ...[
        MiniHeading('Status codes the project\'s tests expect${counts.isNotEmpty ? ' ($counts)' : ''}'),
        for (final o in outcomes)
          Padding(
            padding: const EdgeInsets.only(bottom: 6),
            child: Wrap(spacing: 6, crossAxisAlignment: WrapCrossAlignment.center, children: [
              MetaChip(label: str(o['status']), tone: intOr(o['status']) < 300 ? ChipTone.ok : (intOr(o['status']) < 500 ? ChipTone.warn : ChipTone.bad), mono: false),
              Text.rich(link(str(o['scenario']), str(o['file']), o['line'])),
              Muted('as ${str(o['as'])}', size: 12.5),
            ]),
          ),
      ],
    ];

    final panes = {
      'request': request,
      'curl': [CodeBlock(str(d['curl']), language: 'bash', maxHeight: 340)],
      'rules': rulesPane,
      'response': responsePane,
    };
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      Wrap(spacing: 6, runSpacing: 6, crossAxisAlignment: WrapCrossAlignment.center, children: [
        Row(mainAxisSize: MainAxisSize.min, children: [
          Icon(ph('paper-plane-tilt'), size: 15, color: c.text),
          const SizedBox(width: 5),
          Text('Example request', style: HubFonts.sans(size: 13.5, weight: FontWeight.w600, color: c.text)),
        ]),
        MetaChip(icon: boolOf(d['needs_login']) ? 'lock-simple' : 'lock-simple-open', label: boolOf(d['needs_login']) ? 'needs a login token' : 'no login needed', mono: false),
        OutlineBtn(icon: 'copy', label: 'Copy cURL', onTap: () => copyText(context, str(d['curl']))),
        OutlineBtn(icon: 'x', label: '', tooltip: 'Close', onTap: widget.onClose),
      ]),
      const SizedBox(height: 10),
      Segmented(
        options: [('request', 'Request', null), ('curl', 'cURL', null), ('rules', 'Rules${rules.isNotEmpty ? ' (${rules.length})' : ''}', null), ('response', 'What comes back', null)],
        selected: _pane,
        onChanged: (v) => setState(() => _pane = v),
      ),
      const SizedBox(height: 10),
      ...panes[_pane]!,
    ]);
  }
}
