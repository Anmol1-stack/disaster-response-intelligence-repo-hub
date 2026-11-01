// Concept Map: "Explanations" (GET /api/concepts, /api/concepts/{id}) and
// "Connections" (GET /api/codemap, /api/codemap/concept/{id}, /api/codemap/file,
// /api/codemap/search). The web draws SVG; here the same three views are painted
// natively, laid out for a phone (top to bottom instead of left to right), with
// pinch-zoom, tap to drill down and long-press to highlight a node's links.
import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../core/api.dart';
import '../core/state.dart';
import '../core/util.dart';
import '../theme/icons.dart';
import '../theme/tokens.dart';
import '../widgets/common.dart';
import '../widgets/evidence.dart';

List<Color> conceptColors(HubColors c) => [c.teal, c.violet, c.blue, c.green, c.orange, c.accent, c.red];
Color groupColor(HubColors c, String group) =>
    switch (group) { 'entry' => c.blue, 'checks' => c.orange, 'logic' => c.violet, 'data' => c.teal, _ => c.text3 };

class ConceptsScreen extends StatefulWidget {
  const ConceptsScreen({super.key});
  @override
  State<ConceptsScreen> createState() => ConceptsScreenState();
}

class ConceptsScreenState extends State<ConceptsScreen> {
  String _view = 'read';
  final _filter = TextEditingController();
  Map<String, dynamic>? _outline;
  String? _outlineError;
  final Map<String, Map<String, dynamic>> _details = {};
  final Map<String, GlobalKey<ConceptCardState>> _cards = {};
  final _connections = GlobalKey<_ConnectionsState>();

  @override
  void initState() {
    super.initState();
    _loadOutline();
  }

  @override
  void dispose() {
    _filter.dispose();
    super.dispose();
  }

  Future<void> _loadOutline() async {
    final app = context.read<AppState>();
    try {
      final data = await app.api.get('/api/concepts', query: app.repoQuery);
      if (mounted) setState(() => _outline = data);
    } on ApiException catch (e) {
      if (mounted) setState(() => _outlineError = e.message);
    }
  }

  Future<Map<String, dynamic>> detail(String id) async {
    final hit = _details[id];
    if (hit != null) return hit;
    final app = context.read<AppState>();
    final data = await app.api.get('/api/concepts/${Uri.encodeComponent(id)}', query: app.repoQuery);
    _details[id] = data;
    return data;
  }

  Map<String, String> get names {
    final out = <String, String>{};
    void walk(List<Map<String, dynamic>> nodes) {
      for (final n in nodes) {
        out[str(n['id'])] = str(n['name']);
        walk(maps(n['children']));
      }
    }

    walk(maps(_outline?['concepts']));
    return out;
  }

  GlobalKey<ConceptCardState> cardKey(String id) => _cards.putIfAbsent(id, () => GlobalKey<ConceptCardState>());

  /// "Learn next" / "Read the explanation": open the concept (its parent first for a sub-concept) and scroll to it.
  Future<void> openConcept(String id) async {
    setState(() => _view = 'read');
    await Future.delayed(const Duration(milliseconds: 50));
    if (_cards[id]?.currentState == null) {
      final parent = maps(_outline?['concepts']).where((n) => maps(n['children']).any((ch) => str(ch['id']) == id)).firstOrNull;
      if (parent != null) await _cards[str(parent['id'])]?.currentState?.toggle(open: true);
      await Future.delayed(const Duration(milliseconds: 50));
    }
    await _cards[id]?.currentState?.toggle(open: true, scroll: true);
  }

  @override
  Widget build(BuildContext context) {
    final app = context.watch<AppState>();
    final pending = app.pendingMapFile;
    if (pending != null) {
      app.pendingMapFile = null;
      _view = 'graph';
      WidgetsBinding.instance.addPostFrameCallback((_) => _connections.currentState?.openFile(pending));
    }
    final label = str(app.aboutOrFallback['short'], str(app.currentRepoInfo?['label'], 'Ushahidi'));
    return PagePanel(
      title: 'Concept Map',
      pill: const Tag('learn the code base · no AI call while you browse', tone: TagTone.teal, icon: 'compass', big: true),
      subtitle:
          'New to $label? Start here, no names needed. Explanations: each concept opens into a plain-English briefing (what it is, how it works, where to start reading, what to learn next). Connections: see how the concepts and their classes depend on each other, and what a change to one file would touch.',
      children: [
        Align(
          alignment: Alignment.centerLeft,
          child: Segmented(
            options: const [('read', 'Explanations', 'book-open'), ('graph', 'Connections', 'graph')],
            selected: _view,
            onChanged: (v) => setState(() => _view = v),
          ),
        ),
        const SizedBox(height: 14),
        Offstage(offstage: _view != 'read', child: _readView(context)),
        Offstage(offstage: _view != 'graph', child: _view == 'graph' || _connections.currentState != null ? Connections(key: _connections, onRead: openConcept) : const SizedBox.shrink()),
      ],
    );
  }

  Widget _readView(BuildContext context) {
    final o = _outline;
    if (o == null) {
      return _outlineError != null ? ErrorCard(message: _outlineError!, title: 'Concept map unavailable') : const BusyLine('Loading the concepts…');
    }
    final top = maps(o['concepts']);
    final colors = conceptColors(context.hub);
    final words = _filter.text.toLowerCase().split(RegExp(r'\s+')).where((w) => w.isNotEmpty).toList();
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      HubSearchBox(
        controller: _filter,
        compact: true,
        icon: 'funnel',
        maxLength: 100,
        hint: 'Filter concepts: sms, permission, export, survey…',
        onChanged: (_) => setState(() {}),
      ),
      const SizedBox(height: 10),
      Wrap(spacing: 6, runSpacing: 6, children: [
        MetaChip(icon: 'compass', label: '${top.length} concepts · ${names.length - top.length} sub-concepts', tone: ChipTone.strong),
        MetaChip(
            icon: 'book-open',
            label: '${intOr(o['briefings'])} briefings',
            tooltip: 'Briefings are written once by an AI from the code\'s summaries and kept on the server, so browsing them costs nothing'),
      ]),
      const SizedBox(height: 12),
      for (var i = 0; i < top.length; i++)
        if (words.isEmpty ||
            words.every((w) =>
                '${top[i]['name']} ${top[i]['tagline']}'.toLowerCase().contains(w) ||
                maps(top[i]['children']).map((ch) => '${ch['name']} ${ch['tagline']}').join(' ').toLowerCase().contains(w)))
          Padding(
            padding: const EdgeInsets.only(bottom: 10),
            child: ConceptCard(key: cardKey(str(top[i]['id'])), node: top[i], color: colors[i % colors.length], depth: 0, screen: this),
          ),
    ]);
  }
}

class ConceptCard extends StatefulWidget {
  const ConceptCard({super.key, required this.node, required this.color, required this.depth, required this.screen});
  final Map<String, dynamic> node;
  final Color color;
  final int depth;
  final ConceptsScreenState screen;
  @override
  State<ConceptCard> createState() => ConceptCardState();
}

class ConceptCardState extends State<ConceptCard> {
  bool _open = false;
  Map<String, dynamic>? _detail;
  String? _error;

  Future<void> toggle({bool? open, bool scroll = false}) async {
    final willOpen = open ?? !_open;
    setState(() => _open = willOpen);
    if (willOpen && _detail == null) {
      try {
        final d = await widget.screen.detail(str(widget.node['id']));
        if (mounted) setState(() => _detail = d);
      } on ApiException catch (e) {
        if (mounted) setState(() => _error = e.message);
      }
    }
    if (scroll && mounted) {
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted) Scrollable.ensureVisible(context, duration: const Duration(milliseconds: 350));
      });
    }
  }

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    final n = widget.node;
    final subs = lst(n['children']).length;
    final col = widget.color;
    return Container(
      clipBehavior: Clip.antiAlias,
      decoration: BoxDecoration(
        color: _open ? Color.alphaBlend(tint(col, 6), c.surf) : c.surf,
        borderRadius: BorderRadius.circular(widget.depth == 0 ? 14 : 12),
        border: Border.all(color: _open ? tint(col, 40) : c.line),
      ),
      foregroundDecoration: BoxDecoration(border: Border(left: BorderSide(color: col, width: 4))),
      child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        InkWell(
          onTap: () => toggle(),
          child: Padding(
            padding: const EdgeInsets.fromLTRB(12, 11, 10, 11),
            child: Row(children: [
              Container(
                width: 11,
                height: 11,
                decoration: BoxDecoration(color: col, shape: BoxShape.circle, boxShadow: [BoxShadow(color: tint(col, 22), spreadRadius: 4)]),
              ),
              const SizedBox(width: 12),
              Expanded(
                child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                  Text(str(n['name']), style: HubFonts.display(size: widget.depth == 0 ? 16 : 14.5, weight: FontWeight.w700, color: c.text)),
                  const SizedBox(height: 2),
                  Text(str(n['tagline']), style: HubFonts.sans(size: 13, color: c.text2, height: 1.45)),
                  const SizedBox(height: 5),
                  Wrap(spacing: 5, children: [
                    _Count('${fmtNum(n['files'])} files', col, 'indexed code files'),
                    if (subs > 0) _Count('$subs sub-concept${subs == 1 ? '' : 's'}', col, 'sub-concepts'),
                  ]),
                ]),
              ),
              AnimatedRotation(turns: _open ? 0.5 : 0, duration: const Duration(milliseconds: 200), child: Icon(ph('caret-down'), size: 16, color: c.text3)),
            ]),
          ),
        ),
        if (_open)
          Padding(
            padding: const EdgeInsets.fromLTRB(14, 2, 12, 14),
            child: _error != null
                ? ErrorCard(message: _error!, title: 'Concept unavailable')
                : (_detail == null ? const BusyLine('Opening the briefing…') : _body(context, _detail!)),
          ),
      ]),
    );
  }

  Widget _section(String title, Widget child) => Padding(
        padding: const EdgeInsets.only(top: 10),
        child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [MiniHeading(title, color: widget.color), child]),
      );

  Widget _body(BuildContext context, Map<String, dynamic> d) {
    final c = context.hub;
    final app = context.read<AppState>();
    final b = d['briefing'] == null ? null : mp(d['briefing']);
    final repo = str(d['repo'], app.selectedRepo);
    final text = HubFonts.sans(size: 14, color: c.text, height: 1.6);
    final out = <Widget>[];
    if (b != null) {
      out.add(_section('What it is', Text(str(b['what']), style: text)));
      if (strs(b['how_it_works']).isNotEmpty) {
        out.add(_section('How it works', Column(crossAxisAlignment: CrossAxisAlignment.start, children: [for (final x in strs(b['how_it_works'])) Padding(padding: const EdgeInsets.only(bottom: 4), child: Text('• $x', style: text))])));
      }
      if (maps(b['start_here']).isNotEmpty) {
        out.add(_section('Start reading here', Column(children: [for (final x in maps(b['start_here'])) _StartRow(item: x, repo: repo)])));
      }
      if (strs(b['connects_to']).isNotEmpty) {
        final names = widget.screen.names;
        out.add(_section(
            'Learn next',
            Wrap(spacing: 6, runSpacing: 6, children: [
              for (final id in strs(b['connects_to'])) ChipBtn(icon: 'arrow-right', label: names[id] ?? id, borderColor: tint(widget.color, 45), onTap: () => widget.screen.openConcept(id)),
            ])));
      }
      if (strs(b['questions']).isNotEmpty) {
        out.add(_section(
            'Ask the hub',
            Wrap(spacing: 6, runSpacing: 6, children: [
              for (final q in strs(b['questions'])) ChipBtn(icon: 'chat-circle-dots', label: q, borderColor: tint(widget.color, 45), onTap: () => context.read<ChatController>().fill(q)),
            ])));
      }
    } else {
      out.add(Padding(
        padding: const EdgeInsets.only(top: 6),
        child: Row(children: [Icon(ph('info'), size: 14, color: c.text3), const SizedBox(width: 6), const Expanded(child: Muted('No written briefing for this concept yet; here is the code it is made of.'))]),
      ));
      final cands = maps(d['candidates']).take(6).toList();
      out.add(_section('Key code', cands.isEmpty ? const Muted('Nothing indexed.') : Column(children: [for (final x in cands) _StartRow(item: x, repo: repo)])));
    }
    if (maps(d['docs']).isNotEmpty) {
      out.add(_section(
          'Documentation',
          Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            for (final x in maps(d['docs']))
              Padding(
                padding: const EdgeInsets.only(bottom: 5),
                child: Wrap(spacing: 6, children: [
                  InkWell(
                    onTap: () => openUrl(context, app.githubLink(str(x['file']), 1, 1, repo)),
                    child: Text(str(x['title']), style: HubFonts.sans(size: 13.5, color: c.blue).copyWith(decoration: TextDecoration.underline, decorationColor: c.blue)),
                  ),
                  if (str(x['summary']).isNotEmpty) Muted(str(x['summary']), size: 12.5),
                ]),
              ),
          ])));
    }
    if (maps(d['children']).isNotEmpty) {
      out.add(_section(
          'Sub-concepts',
          Column(children: [
            for (final ch in maps(d['children']))
              Padding(
                padding: const EdgeInsets.only(bottom: 8),
                child: ConceptCard(key: widget.screen.cardKey(str(ch['id'])), node: ch, color: widget.color, depth: widget.depth + 1, screen: widget.screen),
              ),
          ])));
    }
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: out);
  }
}

class _Count extends StatelessWidget {
  const _Count(this.text, this.color, this.tip);
  final String text;
  final Color color;
  final String tip;
  @override
  Widget build(BuildContext context) => Tooltip(
        message: tip,
        child: Container(
          padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
          decoration: BoxDecoration(borderRadius: BorderRadius.circular(999), border: Border.all(color: tint(color, 45))),
          child: Text(text, style: HubFonts.sans(size: 11.5, color: context.hub.text2)),
        ),
      );
}

/// "Start reading here" row: symbol, file and lines, why, Code link, Explain (AI, on tap).
class _StartRow extends StatefulWidget {
  const _StartRow({required this.item, required this.repo});
  final Map<String, dynamic> item;
  final String repo;
  @override
  State<_StartRow> createState() => _StartRowState();
}

class _StartRowState extends State<_StartRow> {
  final _slot = ToolSlot();

  @override
  void dispose() {
    _slot.cancel?.cancel();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    final app = context.read<AppState>();
    final x = widget.item;
    final start = positiveInt(x['start_line']);
    final why = str(x['why']);
    final summary = str(x['summary']);
    return Container(
      margin: const EdgeInsets.only(bottom: 7),
      padding: const EdgeInsets.all(10),
      decoration: BoxDecoration(color: tint(c.text, 2), borderRadius: BorderRadius.circular(10), border: Border.all(color: c.line)),
      child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        Wrap(spacing: 8, runSpacing: 3, crossAxisAlignment: WrapCrossAlignment.center, children: [
          Text(str(x['symbol']), style: HubFonts.mono(size: 13, color: c.green)),
          Muted('${str(x['file'])}${start != null ? ' · L$start-${str(x['end_line'])}' : ''}', size: 12),
        ]),
        if (why.isNotEmpty || summary.isNotEmpty)
          Padding(padding: const EdgeInsets.only(top: 5), child: Text(why.isNotEmpty ? why : summary, style: HubFonts.sans(size: 13, color: why.isNotEmpty ? c.text : c.text3, height: 1.5))),
        const SizedBox(height: 7),
        Wrap(spacing: 7, runSpacing: 7, children: [
          LinkBtn(icon: 'github-logo', label: 'Code', url: app.githubLink(str(x['file']), x['start_line'], x['end_line'], widget.repo)),
          ActionBtn(
            icon: 'sparkle',
            label: 'Explain',
            busy: _slot.loading,
            tooltip: 'Ask the AI to explain this code (uses tokens)',
            onTap: () => runChunkTool(context, _slot, 'explain', {
              'file': x['file'], 'start_line': x['start_line'] ?? 1, 'end_line': x['end_line'] ?? x['start_line'] ?? 1, 'repo': widget.repo, 'type': 'method',
            }, () => setState(() {})),
          ),
        ]),
        if (_slot.kind != null) Padding(padding: const EdgeInsets.only(top: 8), child: ToolResultView(slot: _slot, onClose: () => setState(_slot.close))),
      ]),
    );
  }
}

// ======================================================================== Connections

class Connections extends StatefulWidget {
  const Connections({super.key, required this.onRead});
  final Future<void> Function(String id) onRead;
  @override
  State<Connections> createState() => _ConnectionsState();
}

class _ConnectionsState extends State<Connections> {
  Map<String, dynamic>? _data;
  String? _error;
  String _view = 'concepts';
  String? _concept;
  String? _file;
  final Map<String, Map<String, dynamic>> _concepts = {};
  final Map<String, Map<String, dynamic>> _files = {};
  String? _panelError;
  bool _busy = false;
  final _search = TextEditingController();
  Timer? _debounce;
  List<Map<String, dynamic>>? _suggest;
  String? _suggestError;
  String? _highlight;

  @override
  void initState() {
    super.initState();
    _load();
  }

  @override
  void dispose() {
    _debounce?.cancel();
    _search.dispose();
    super.dispose();
  }

  AppState get app => context.read<AppState>();

  void _go(String view, String? concept, String? file) {
    _view = view;
    _concept = concept;
    _file = file;
    _highlight = null;
  }

  Future<void> _load() async {
    if (_data != null) return;
    try {
      final d = await app.api.get('/api/codemap', query: app.repoQuery);
      if (mounted) setState(() => _data = d);
    } on ApiException catch (e) {
      if (mounted) setState(() => _error = e.message);
    }
  }

  Future<void> openConcept(String id) async {
    setState(() {
      _busy = true;
      _panelError = null;
      _highlight = null;
    });
    try {
      _concepts[id] ??= await app.api.get('/api/codemap/concept/${Uri.encodeComponent(id)}', query: app.repoQuery);
      if (mounted) setState(() => _go('concept', id, null));
    } on ApiException catch (e) {
      if (mounted) setState(() => _panelError = e.message);
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> openFile(String path) async {
    await _load();
    setState(() {
      _busy = true;
      _panelError = null;
      _suggest = null;
      _highlight = null;
    });
    try {
      _files[path] ??= await app.api.get('/api/codemap/file', query: {'path': path, ...app.repoQuery});
      final d = _files[path]!;
      if (mounted) setState(() => _go('file', str(mp(d['node'])['concept'], _concept ?? ''), path));
    } on ApiException catch (e) {
      if (mounted) setState(() => _panelError = e.message);
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _searchNow(String q, {bool pickFirst = false}) async {
    if (q.trim().length < 2) {
      setState(() => _suggest = null);
      return;
    }
    try {
      final d = await app.api.get('/api/codemap/search', query: {'q': q.trim(), ...app.repoQuery});
      final results = maps(d['results']);
      if (!mounted) return;
      if (pickFirst && results.isNotEmpty) {
        openFile(str(results.first['file']));
        return;
      }
      setState(() {
        _suggest = results;
        _suggestError = null;
      });
    } on ApiException catch (e) {
      if (mounted) setState(() => _suggestError = e.message);
    }
  }

  String conceptLabel(String? id) {
    for (final n in maps(_data?['nodes'])) {
      if (str(n['id']) == id) return str(n['name']);
    }
    return id ?? 'no concept';
  }

  Color conceptColor(HubColors c, String? id) {
    final i = maps(_data?['nodes']).indexWhere((n) => str(n['id']) == id);
    final colors = conceptColors(c);
    return colors[(i < 0 ? 0 : i) % colors.length];
  }

  String roleLabel(String role) => str(mp(_data?['roles'])[role], role);

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    if (_data == null) return _error != null ? ErrorCard(message: _error!, title: 'Code map unavailable') : const BusyLine('Reading which files depend on which…');
    final examples = str(app.aboutOrFallback['code_map_examples'], 'PostRepository, TwilioController');
    final crumbs = <Widget>[
      _Crumb(icon: 'graph', label: 'All concepts', onTap: () => setState(() => _go('concepts', null, null))),
      if (_view != 'concepts' && (_concept ?? '').isNotEmpty) _Crumb(label: conceptLabel(_concept), onTap: () => openConcept(_concept!)),
      if (_view == 'file' && _files[_file] != null) _Crumb(label: str(mp(_files[_file]!['node'])['name']), current: true),
    ];
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      HubSearchBox(
        controller: _search,
        compact: true,
        maxLength: 100,
        hint: 'Find a class or file: $examples…',
        onChanged: (v) {
          _debounce?.cancel();
          _debounce = Timer(const Duration(milliseconds: 220), () => _searchNow(v));
        },
        onSubmit: (v) {
          _debounce?.cancel();
          _searchNow(v, pickFirst: true);
        },
      ),
      if (_suggest != null || _suggestError != null)
        Container(
          margin: const EdgeInsets.only(top: 4),
          padding: const EdgeInsets.all(4),
          constraints: const BoxConstraints(maxHeight: 300),
          decoration: BoxDecoration(color: c.bgElev, borderRadius: BorderRadius.circular(12), border: Border.all(color: c.line2)),
          child: _suggestError != null
              ? Padding(padding: const EdgeInsets.all(8), child: Muted(_suggestError!))
              : (_suggest!.isEmpty
                  ? const Padding(padding: EdgeInsets.all(8), child: Muted('No class or file matches.'))
                  : ListView(shrinkWrap: true, children: [
                      for (final r in _suggest!)
                        InkWell(
                          onTap: () => openFile(str(r['file'])),
                          child: Padding(
                            padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 7),
                            child: Row(children: [
                              Dot(groupColor(c, str(r['group']))),
                              const SizedBox(width: 8),
                              Text(str(r['name']), style: HubFonts.sans(size: 13.5, weight: FontWeight.w600, color: c.text)),
                              if (str(r['area']).isNotEmpty) ...[const SizedBox(width: 6), _AreaPill(str(r['area']))],
                              const SizedBox(width: 8),
                              Expanded(
                                child: Text('${roleLabel(str(r['role']))} · ${str(r['file']).split('/').reversed.skip(1).take(2).toList().reversed.join('/')}',
                                    textAlign: TextAlign.right, overflow: TextOverflow.ellipsis, style: HubFonts.sans(size: 11.5, color: c.text3)),
                              ),
                            ]),
                          ),
                        ),
                    ])),
        ),
      const SizedBox(height: 10),
      Wrap(crossAxisAlignment: WrapCrossAlignment.center, children: [
        for (var i = 0; i < crumbs.length; i++) ...[if (i > 0) Icon(ph('caret-right'), size: 12, color: c.text3), crumbs[i]],
        if (_busy) const Padding(padding: EdgeInsets.only(left: 8), child: TypingDots()),
      ]),
      const SizedBox(height: 8),
      _canvas(context),
      const SizedBox(height: 10),
      if (_panelError != null) ErrorCard(message: _panelError!, title: 'Unavailable') else _panel(context),
      if (_view != 'concepts') ...[
        const SizedBox(height: 10),
        Wrap(alignment: WrapAlignment.center, spacing: 14, runSpacing: 6, children: [
          for (final g in maps(_data!['groups']))
            Tooltip(
              message: strs(g['roles']).map(roleLabel).join(', '),
              child: Row(mainAxisSize: MainAxisSize.min, children: [Dot(groupColor(c, str(g['id']))), const SizedBox(width: 5), Muted(str(g['label']), size: 12)]),
            ),
        ]),
      ],
      const SizedBox(height: 6),
      const Muted('Tap a node to open it, long-press to highlight its links, pinch to zoom.', size: 11.5),
    ]);
  }

  Widget _canvas(BuildContext context) {
    final c = context.hub;
    return LayoutBuilder(builder: (context, box) {
      final w = box.maxWidth;
      final graph = switch (_view) {
        'file' when _files[_file] != null => _fileGraph(c, _files[_file]!, w),
        'concept' when _concepts[_concept] != null => _classGraph(c, _concepts[_concept]!, w),
        _ => _conceptGraph(c, _data!, w),
      };
      return Container(
        decoration: BoxDecoration(
          borderRadius: BorderRadius.circular(14),
          border: Border.all(color: c.line),
          gradient: RadialGradient(colors: [tint(c.violet, 5), Colors.transparent]),
          color: c.surf,
        ),
        clipBehavior: Clip.antiAlias,
        child: InteractiveViewer(
          maxScale: 4,
          child: GestureDetector(
            onTapUp: (t) {
              final hit = graph.hit(t.localPosition);
              if (hit == null) return;
              if (hit.action == 'concept') openConcept(hit.id);
              if (hit.action == 'file') openFile(hit.id);
            },
            onLongPressStart: (t) => setState(() => _highlight = graph.hit(t.localPosition)?.id),
            child: CustomPaint(size: Size(w, graph.height), painter: _GraphPainter(graph, c, _highlight)),
          ),
        ),
      );
    });
  }

  _Graph _conceptGraph(HubColors c, Map<String, dynamic> d, double w) {
    final nodes = maps(d['nodes']);
    final h = w * 1.18;
    final cx = w / 2, cy = h / 2;
    final hub = nodes.where((n) => str(n['id']) == 'architecture').firstOrNull;
    final ring = nodes.where((n) => n != hub).toList();
    final maxFiles = math.max(1, nodes.fold<int>(1, (m, n) => math.max(m, intOr(n['files']))));
    final pos = <String, Offset>{};
    for (var k = 0; k < ring.length; k++) {
      final a = -math.pi / 2 + 2 * math.pi * k / ring.length;
      pos[str(ring[k]['id'])] = Offset(cx + math.cos(a) * w * 0.36, cy + math.sin(a) * h * 0.36);
    }
    if (hub != null) pos[str(hub['id'])] = Offset(cx, cy);
    final pairs = <String, (String, String, int)>{};
    for (final e in maps(d['edges'])) {
      final ab = [str(e['source']), str(e['target'])]..sort();
      final key = ab.join('|');
      final prev = pairs[key];
      pairs[key] = (ab[0], ab[1], (prev?.$3 ?? 0) + intOr(e['weight']));
    }
    final list = pairs.values.where((p) => pos.containsKey(p.$1) && pos.containsKey(p.$2)).toList();
    bool spoke(p) => hub != null && (p.$1 == str(hub['id']) || p.$2 == str(hub['id']));
    final domain = list.where((p) => !spoke(p)).toList();
    final maxDomain = math.max(1, domain.fold<int>(1, (m, p) => math.max(m, p.$3)));
    final maxHub = math.max(1, list.where(spoke).fold<int>(1, (m, p) => math.max(m, p.$3)));
    final g = _Graph(h);
    for (final p in list) {
      final isSpoke = spoke(p);
      if (!isSpoke && p.$3 < math.max(2, maxDomain * 0.08)) continue;
      g.edges.add(_Edge(p.$1, p.$2, pos[p.$1]!, pos[p.$2]!, isSpoke ? 1 + 2.5 * p.$3 / maxHub : 1 + 5 * p.$3 / maxDomain, dashed: isSpoke, curve: !isSpoke, center: Offset(cx, cy)));
    }
    for (final n in nodes) {
      final id = str(n['id']);
      final r = 10 + 15 * math.sqrt(intOr(n['files']) / maxFiles);
      g.nodes.add(_Node.circle(id, 'concept', pos[id]!, r, str(n['name']), '${fmtNum(n['files'])} files', conceptColor(c, id)));
    }
    return g;
  }

  _Graph _classGraph(HubColors c, Map<String, dynamic> d, double w) {
    final groups = maps(_data!['groups']).where((g) => maps(d['nodes']).any((n) => str(n['group']) == str(g['id']))).toList();
    const gap = 8.0, boxH = 30.0, head = 24.0;
    final boxW = (w - gap * 3) / 2;
    final g = _Graph(0);
    var y = 10.0;
    final rects = <String, Rect>{};
    for (final grp in groups) {
      g.labels.add(_Label(str(grp['label']).toUpperCase(), Offset(gap, y + 4), groupColor(c, str(grp['id']))));
      y += head;
      final members = maps(d['nodes']).where((n) => str(n['group']) == str(grp['id'])).toList();
      for (var k = 0; k < members.length; k++) {
        final r = Rect.fromLTWH(gap + (k % 2) * (boxW + gap), y + (k ~/ 2) * (boxH + gap), boxW, boxH);
        final n = members[k];
        rects[str(n['file'])] = r;
        g.nodes.add(_Node.box(str(n['file']), 'file', r, str(n['name']), str(n['area']), groupColor(c, str(n['group'])), '${n['name']} · ${roleLabel(str(n['role']))}\n${n['file']}\nused by ${n['used_by']} · uses ${n['uses']}'));
      }
      y += ((members.length + 1) ~/ 2) * (boxH + gap) + 10;
    }
    for (final e in maps(d['edges'])) {
      final a = rects[str(e['source'])], b = rects[str(e['target'])];
      if (a != null && b != null) g.edges.add(_Edge(str(e['source']), str(e['target']), a.center, b.center, 1.3, curve: true, vertical: true));
    }
    return g..height = y + 4;
  }

  _Graph _fileGraph(HubColors c, Map<String, dynamic> d, double w) {
    const gap = 8.0, boxH = 30.0;
    final boxW = (w - gap * 3) / 2;
    final up = maps(d['upstream']), down = maps(d['downstream']);
    final center = mp(d['node']);
    final g = _Graph(0);
    var y = 10.0;
    final upRects = <Rect>[];
    g.labels.add(_Label('USED BY (${fmtNum(d['upstream_total'])})', Offset(gap, y + 4), c.text3));
    y += 24;
    void grid(List<Map<String, dynamic>> list, int total, List<Rect> out) {
      final items = list.length + (total > list.length ? 1 : 0);
      for (var k = 0; k < items; k++) {
        final r = Rect.fromLTWH(gap + (k % 2) * (boxW + gap), y + (k ~/ 2) * (boxH + gap), boxW, boxH);
        if (k < list.length) {
          final n = list[k];
          out.add(r);
          g.nodes.add(_Node.box(str(n['file']), 'file', r, str(n['name']), str(n['area']), groupColor(c, str(n['group'])), '${n['name']}\n${n['file']}'));
        } else {
          g.nodes.add(_Node.box('', 'more', r, '+ ${total - list.length} more', '', c.text3, ''));
        }
      }
      y += ((items + 1) ~/ 2) * (boxH + gap);
    }

    grid(up, intOr(d['upstream_total']), upRects);
    y += 14;
    final centerRect = Rect.fromLTWH(w * 0.12, y, w * 0.76, 46);
    g.nodes.add(_Node.box(str(center['file']), 'center', centerRect, str(center['name']),
        '${roleLabel(str(center['role']))}${str(center['area']).isNotEmpty ? ' · ${center['area']}' : ''}', groupColor(c, str(center['group'])), str(center['file'])));
    y += 46 + 18;
    g.labels.add(_Label('USES (${fmtNum(d['downstream_total'])})', Offset(gap, y + 4), c.text3));
    y += 24;
    final downRects = <Rect>[];
    grid(down, intOr(d['downstream_total']), downRects);
    for (var k = 0; k < upRects.length; k++) {
      g.edges.add(_Edge(str(up[k]['file']), str(center['file']), upRects[k].bottomCenter, centerRect.topCenter, 1.3, curve: true, vertical: true));
    }
    for (var k = 0; k < downRects.length; k++) {
      g.edges.add(_Edge(str(center['file']), str(down[k]['file']), centerRect.bottomCenter, downRects[k].topCenter, 1.3, curve: true, vertical: true));
    }
    return g..height = y + 8;
  }

  Widget _panel(BuildContext context) {
    final c = context.hub;
    final d = _data!;
    final text = HubFonts.sans(size: 13.5, color: c.text, height: 1.55);
    final box = BoxDecoration(color: c.surf, borderRadius: BorderRadius.circular(14), border: Border.all(color: c.line));
    if (_view == 'file' && _files[_file] != null) return Container(padding: const EdgeInsets.all(12), decoration: box, child: _blast(context, _files[_file]!));
    if (_view == 'concept' && _concepts[_concept] != null) {
      final cd = _concepts[_concept]!;
      return Container(
        padding: const EdgeInsets.all(12),
        decoration: box,
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(children: [Dot(conceptColor(c, _concept)), const SizedBox(width: 7), Expanded(child: Text(conceptLabel(_concept), style: HubFonts.display(size: 16, color: c.text)))]),
          const SizedBox(height: 6),
          Text('The ${lst(cd['nodes']).length} most connected of its ${fmtNum(cd['total'])} files, top to bottom in the order a request meets them: where it enters, what checks it, the logic, and the data. Lines are references between them.', style: text),
          const SizedBox(height: 6),
          const Muted('Tap a class to see everything that uses it and what changing it would touch.', size: 12.5),
          const SizedBox(height: 8),
          ActionBtn(icon: 'book-open', label: 'Read the explanation', onTap: () => widget.onRead(_concept!)),
        ]),
      );
    }
    final pairs = <String, (String, String, int)>{};
    for (final e in maps(d['edges'])) {
      final ab = [str(e['source']), str(e['target'])]..sort();
      final prev = pairs[ab.join('|')];
      pairs[ab.join('|')] = (ab[0], ab[1], (prev?.$3 ?? 0) + intOr(e['weight']));
    }
    final strongest = pairs.values.where((p) => p.$1 != 'architecture' && p.$2 != 'architecture').toList()..sort((a, b) => b.$3.compareTo(a.$3));
    return Container(
      padding: const EdgeInsets.all(12),
      decoration: box,
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text('How the parts connect', style: HubFonts.display(size: 16, color: c.text)),
        const SizedBox(height: 6),
        Text('Each circle is a concept (an area of the code base), sized by its files. A line means code in one concept refers to code in the other; the thicker, the more references. The centre is the shared building blocks everything leans on.', style: text),
        const MiniHeading('Strongest links'),
        for (final p in strongest.take(6))
          Container(
            padding: const EdgeInsets.symmetric(vertical: 5),
            decoration: BoxDecoration(border: Border(bottom: BorderSide(color: c.line))),
            child: Row(children: [
              Expanded(
                child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                  Row(children: [Dot(conceptColor(c, p.$1)), const SizedBox(width: 6), Flexible(child: Text(conceptLabel(p.$1), style: HubFonts.sans(size: 13, color: c.text)))]),
                  Row(children: [
                    Icon(ph('arrows-left-right'), size: 12, color: c.text3),
                    const SizedBox(width: 4),
                    Dot(conceptColor(c, p.$2)),
                    const SizedBox(width: 6),
                    Flexible(child: Text(conceptLabel(p.$2), style: HubFonts.sans(size: 13, color: c.text))),
                  ]),
                ]),
              ),
              Tooltip(message: 'file-level references, both directions', child: Text('${p.$3}', style: HubFonts.sans(size: 13, weight: FontWeight.w700, color: c.text2))),
            ]),
          ),
        const SizedBox(height: 8),
        Muted('Tap a concept to see its main classes, or search a class above to see what a change to it would touch. ${fmtNum(d['files'])} files, ${fmtNum(d['edge_count'])} references; ${fmtNum(d['unassigned'])} files belong to no concept.', size: 12.5),
      ]),
    );
  }

  Widget _blast(BuildContext context, Map<String, dynamic> d) {
    final c = context.hub;
    final n = mp(d['node']);
    final b = mp(d['blast']);
    final risk = str(b['risk']);
    final roles = maps(b['by_role']).take(5).toList();
    final maxRole = math.max(1, roles.fold<int>(1, (m, r) => math.max(m, intOr(r['count']))));
    final endpoints = maps(b['endpoints']).take(4).toList();
    final side = strs(b['side_effects']);
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      Wrap(spacing: 6, crossAxisAlignment: WrapCrossAlignment.center, children: [
        Text(str(n['name']), style: HubFonts.display(size: 16, color: c.text)),
        if (str(n['area']).isNotEmpty) _AreaPill(str(n['area'])),
      ]),
      const SizedBox(height: 6),
      Wrap(spacing: 6, runSpacing: 4, children: [
        _Pill(roleLabel(str(n['role'])), groupColor(c, str(n['group']))),
        if (str(n['concept']).isNotEmpty) _Pill(conceptLabel(str(n['concept'])), conceptColor(c, str(n['concept'])), dot: true),
      ]),
      const SizedBox(height: 4),
      Muted(str(n['file']), size: 12),
      Container(
        margin: const EdgeInsets.symmetric(vertical: 10),
        padding: const EdgeInsets.all(11),
        decoration: BoxDecoration(color: tint(c.bg, 30), borderRadius: BorderRadius.circular(12), border: Border.all(color: Color.alphaBlend(tint(riskColor(c, risk), 40), c.line))),
        child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          Wrap(spacing: 6, crossAxisAlignment: WrapCrossAlignment.center, children: [
            Icon(ph('target'), size: 15, color: c.text),
            Text('If you change this file', style: HubFonts.sans(size: 13.5, weight: FontWeight.w600, color: c.text)),
            MetaChip(label: '$risk risk', tone: riskTone(risk), tooltip: 'A rule of thumb from the counts below, not a guarantee', mono: false),
          ]),
          const SizedBox(height: 6),
          for (final r in strs(b['reasons'])) Text('• $r', style: HubFonts.sans(size: 13, color: c.text2, height: 1.45)),
          const SizedBox(height: 6),
          Text.rich(TextSpan(style: HubFonts.sans(size: 13, color: c.text), children: [
            TextSpan(text: fmtNum(b['direct']), style: const TextStyle(fontWeight: FontWeight.w700)),
            const TextSpan(text: ' files use it directly, '),
            TextSpan(text: fmtNum(b['two_steps']), style: const TextStyle(fontWeight: FontWeight.w700)),
            const TextSpan(text: ' within two steps:'),
          ])),
          const SizedBox(height: 6),
          if (roles.isEmpty) const Muted('Nothing depends on it.', size: 12.5),
          for (final r in roles)
            Padding(
              padding: const EdgeInsets.only(bottom: 4),
              child: Row(children: [
                SizedBox(width: 104, child: Text(str(r['label']), overflow: TextOverflow.ellipsis, style: HubFonts.sans(size: 12, color: c.text))),
                Expanded(
                  child: Container(
                    height: 7,
                    decoration: BoxDecoration(color: c.line, borderRadius: BorderRadius.circular(999)),
                    alignment: Alignment.centerLeft,
                    child: FractionallySizedBox(
                      widthFactor: intOr(r['count']) / maxRole,
                      child: Container(decoration: BoxDecoration(gradient: LinearGradient(colors: [c.violet, c.teal]), borderRadius: BorderRadius.circular(999))),
                    ),
                  ),
                ),
                SizedBox(width: 30, child: Text('${intOr(r['count'])}', textAlign: TextAlign.right, style: HubFonts.sans(size: 12, color: c.text3))),
              ]),
            ),
          if (endpoints.isNotEmpty) ...[
            MiniHeading('API endpoints that lead here (${fmtNum(b['endpoint_total'])})'),
            for (final e in endpoints)
              Padding(
                padding: const EdgeInsets.only(bottom: 4),
                child: Wrap(spacing: 6, crossAxisAlignment: WrapCrossAlignment.center, children: [MethodBadge(str(e['method'])), Text(str(e['path']), style: HubFonts.mono(size: 12, color: c.text))]),
              ),
            if (intOr(b['endpoint_total']) > 4) Muted('and ${intOr(b['endpoint_total']) - 4} more', size: 12),
          ],
          if (side.isNotEmpty) ...[
            const MiniHeading('Background work in reach'),
            Wrap(spacing: 5, runSpacing: 5, children: [for (final s in side.take(5)) InlineCode(s), if (side.length > 5) Muted('+${side.length - 5} more', size: 12)]),
          ],
        ]),
      ),
      Wrap(spacing: 7, runSpacing: 7, children: [
        LinkBtn(icon: 'github-logo', label: 'Open the code', url: app.githubLink(str(n['file']), null, null, str(d['repo'], app.selectedRepo))),
        ActionBtn(icon: 'chat-circle-dots', label: 'Ask about it', onTap: () => context.read<ChatController>().fill('What does ${n['name']} do, and what depends on it?')),
      ]),
      const SizedBox(height: 8),
      const Muted('For one method\'s callers, use the Impact button on a code card.', size: 12),
    ]);
  }
}

class _Crumb extends StatelessWidget {
  const _Crumb({this.icon, required this.label, this.onTap, this.current = false});
  final String? icon;
  final String label;
  final VoidCallback? onTap;
  final bool current;
  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    return InkWell(
      onTap: current ? null : onTap,
      borderRadius: BorderRadius.circular(6),
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 5, vertical: 3),
        child: Row(mainAxisSize: MainAxisSize.min, children: [
          if (icon != null) ...[Icon(ph(icon), size: 13, color: c.text2), const SizedBox(width: 4)],
          Text(label, style: HubFonts.sans(size: 13.5, weight: current ? FontWeight.w600 : FontWeight.w400, color: current ? c.text : c.text2)),
        ]),
      ),
    );
  }
}

class _AreaPill extends StatelessWidget {
  const _AreaPill(this.text);
  final String text;
  @override
  Widget build(BuildContext context) => Container(
        padding: const EdgeInsets.symmetric(horizontal: 5, vertical: 1),
        decoration: BoxDecoration(borderRadius: BorderRadius.circular(6), border: Border.all(color: context.hub.line2)),
        child: Text(text, style: HubFonts.sans(size: 10.5, weight: FontWeight.w600, color: context.hub.text2)),
      );
}

class _Pill extends StatelessWidget {
  const _Pill(this.text, this.color, {this.dot = false});
  final String text;
  final Color color;
  final bool dot;
  @override
  Widget build(BuildContext context) => Container(
        padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
        decoration: BoxDecoration(borderRadius: BorderRadius.circular(999), border: Border.all(color: tint(color, 50))),
        child: Row(mainAxisSize: MainAxisSize.min, children: [
          if (dot) ...[Dot(color, size: 8), const SizedBox(width: 4)],
          Text(text, style: HubFonts.sans(size: 11.5, color: context.hub.text2)),
        ]),
      );
}

// ---------------------------------------------------------------- painting

class _Node {
  _Node.circle(this.id, this.action, this.center, this.radius, this.label, this.sub, this.color)
      : rect = Rect.fromCircle(center: center, radius: radius),
        tip = '';
  _Node.box(this.id, this.action, this.rect, this.label, this.sub, this.color, this.tip)
      : center = rect.center,
        radius = 0;
  final String id, action, label, sub, tip;
  final Offset center;
  final double radius;
  final Rect rect;
  final Color color;
  bool contains(Offset p) => radius > 0 ? (p - center).distance <= radius + 6 : rect.inflate(2).contains(p);
}

class _Edge {
  _Edge(this.a, this.b, this.from, this.to, this.width, {this.dashed = false, this.curve = false, this.vertical = false, this.center});
  final String a, b;
  final Offset from, to;
  final double width;
  final bool dashed, curve, vertical;
  final Offset? center;
}

class _Label {
  _Label(this.text, this.at, this.color);
  final String text;
  final Offset at;
  final Color color;
}

class _Graph {
  _Graph(this.height);
  double height;
  final nodes = <_Node>[];
  final edges = <_Edge>[];
  final labels = <_Label>[];
  _Node? hit(Offset p) {
    for (final n in nodes.reversed) {
      if (n.action != 'more' && n.action != 'center' && n.contains(p)) return n;
    }
    return null;
  }
}

class _GraphPainter extends CustomPainter {
  _GraphPainter(this.g, this.c, this.highlight);
  final _Graph g;
  final HubColors c;
  final String? highlight;

  void _text(Canvas canvas, String text, Offset at, TextStyle style, {double maxWidth = 200, bool center = true, int lines = 1}) {
    final tp = TextPainter(text: TextSpan(text: text, style: style), textDirection: TextDirection.ltr, maxLines: lines, ellipsis: '…', textAlign: center ? TextAlign.center : TextAlign.left)
      ..layout(maxWidth: maxWidth);
    tp.paint(canvas, center ? at - Offset(tp.width / 2, 0) : at);
  }

  @override
  void paint(Canvas canvas, Size size) {
    final hot = <String>{};
    if (highlight != null) {
      hot.add(highlight!);
      for (final e in g.edges) {
        if (e.a == highlight || e.b == highlight) hot..add(e.a)..add(e.b);
      }
    }
    for (final e in g.edges) {
      final isHot = highlight != null && (e.a == highlight || e.b == highlight);
      final paint = Paint()
        ..style = PaintingStyle.stroke
        ..strokeWidth = e.width
        ..color = isHot ? c.accent : c.text.withValues(alpha: highlight == null ? (e.dashed ? 0.14 : 0.2) : 0.05);
      final path = Path()..moveTo(e.from.dx, e.from.dy);
      if (e.vertical) {
        final dy = math.max(20.0, (e.to.dy - e.from.dy).abs() / 2);
        path.cubicTo(e.from.dx, e.from.dy + dy, e.to.dx, e.to.dy - dy, e.to.dx, e.to.dy);
      } else if (e.curve && e.center != null) {
        final mid = (e.from + e.to) / 2;
        final ctrl = e.center! + (mid - e.center!) * 0.25;
        path.quadraticBezierTo(ctrl.dx, ctrl.dy, e.to.dx, e.to.dy);
      } else {
        path.lineTo(e.to.dx, e.to.dy);
      }
      if (e.dashed) {
        for (final m in path.computeMetrics()) {
          for (double d = 0; d < m.length; d += 8) {
            canvas.drawPath(m.extractPath(d, math.min(d + 3, m.length)), paint);
          }
        }
      } else {
        canvas.drawPath(path, paint);
      }
    }
    for (final l in g.labels) {
      _text(canvas, l.text, l.at, HubFonts.sans(size: 10.5, weight: FontWeight.w700, color: l.color).copyWith(letterSpacing: 0.8), center: false, maxWidth: size.width);
    }
    for (final n in g.nodes) {
      final dim = highlight != null && !hot.contains(n.id) && n.action != 'center';
      final o = dim ? 0.45 : 1.0;
      if (n.radius > 0) {
        canvas.drawCircle(n.center, n.radius, Paint()..color = Color.alphaBlend(n.color.withValues(alpha: 0.24), c.bgElev).withValues(alpha: o));
        canvas.drawCircle(n.center, n.radius, Paint()
          ..style = PaintingStyle.stroke
          ..strokeWidth = 2
          ..color = n.color.withValues(alpha: o));
        _text(canvas, n.label, n.center + Offset(0, n.radius + 4), HubFonts.display(size: 10.5, weight: FontWeight.w700, color: c.text), maxWidth: 104, lines: 2);
        _text(canvas, n.sub, n.center + Offset(0, n.radius + 32), HubFonts.sans(size: 9.5, color: c.text3), maxWidth: 104);
      } else if (n.action == 'more') {
        final r = RRect.fromRectAndRadius(n.rect, const Radius.circular(10));
        canvas.drawRRect(r, Paint()
          ..style = PaintingStyle.stroke
          ..color = c.line2);
        _text(canvas, n.label, n.rect.center - const Offset(0, 7), HubFonts.sans(size: 11, color: c.text3), maxWidth: n.rect.width - 8);
      } else {
        final centerNode = n.action == 'center';
        final r = RRect.fromRectAndRadius(n.rect, Radius.circular(centerNode ? 12 : 10));
        canvas.drawRRect(r, Paint()..color = Color.alphaBlend(n.color.withValues(alpha: centerNode ? 0.32 : 0.14), c.bgElev));
        canvas.drawRRect(r, Paint()
          ..style = PaintingStyle.stroke
          ..strokeWidth = centerNode ? 2 : 1.2
          ..color = n.color.withValues(alpha: centerNode ? 1 : 0.6 * o));
        if (centerNode) {
          _text(canvas, n.label, n.rect.center - const Offset(0, 16), HubFonts.display(size: 13.5, weight: FontWeight.w700, color: c.text), maxWidth: n.rect.width - 12);
          _text(canvas, n.sub, n.rect.center + const Offset(0, 3), HubFonts.sans(size: 10.5, color: c.text3), maxWidth: n.rect.width - 12);
        } else {
          canvas.drawCircle(Offset(n.rect.left + 11, n.rect.center.dy), 3.5, Paint()..color = n.color.withValues(alpha: o));
          final label = n.sub.isEmpty ? n.label : '${n.label}  ${n.sub}';
          _text(canvas, label, Offset(n.rect.left + 20, n.rect.center.dy - 8), HubFonts.sans(size: 11.5, color: c.text.withValues(alpha: o)), center: false, maxWidth: n.rect.width - 24);
        }
      }
    }
  }

  @override
  bool shouldRepaint(_GraphPainter old) => old.g != g || old.highlight != highlight || old.c != c;
}
