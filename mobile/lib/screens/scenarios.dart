// Scenarios (GET /api/scenarios, /api/scenarios/{id}): real disaster-response
// stories followed step by step through the code, with the V3 vs V5 comparison
// where a story has both. No AI call. An older server without the endpoint (404)
// gets a short note instead.
import 'dart:async';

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

Color layerColor(HubColors c, String layer) => switch (layer) {
      'entry' => c.blue,
      'check' => c.orange,
      'logic' => c.violet,
      'store' => c.teal,
      'after' => c.pink,
      'reply' => c.green,
      _ => c.accent,
    };

class ScenariosScreen extends StatefulWidget {
  const ScenariosScreen({super.key});
  @override
  State<ScenariosScreen> createState() => _ScenariosScreenState();
}

class _ScenariosScreenState extends State<ScenariosScreen> {
  static const playMs = 6000;
  Map<String, dynamic>? _list;
  String? _error;
  bool _missing = false;
  final Map<String, Map<String, dynamic>> _cache = {};
  String? _id;
  String? _detailError;
  int _version = 0;
  int _step = 0;
  bool _compare = false;
  Timer? _timer;
  final _slot = ToolSlot();

  @override
  void initState() {
    super.initState();
    _load();
  }

  @override
  void dispose() {
    _timer?.cancel();
    _slot.cancel?.cancel();
    super.dispose();
  }

  AppState get app => context.read<AppState>();

  Future<void> _load() async {
    try {
      final d = await app.api.get('/api/scenarios', query: app.repoQuery);
      if (!mounted) return;
      setState(() => _list = d);
      final first = maps(d['scenarios']).firstOrNull;
      if (first != null) _open(str(first['id']));
    } on ApiException catch (e) {
      if (mounted) setState(() => (e.notFound && !e.message.contains('scenario')) ? _missing = true : _error = e.message);
    }
  }

  Future<void> _open(String id) async {
    _stop();
    setState(() {
      _id = id;
      _version = 0;
      _step = 0;
      _compare = false;
      _detailError = null;
      _slot.close();
    });
    if (_cache.containsKey(id)) return;
    try {
      final d = await app.api.get('/api/scenarios/${Uri.encodeComponent(id)}', query: app.repoQuery);
      _cache[id] = d;
      if (mounted) setState(() {});
    } on ApiException catch (e) {
      if (mounted) setState(() => _detailError = e.message);
    }
  }

  List<Map<String, dynamic>> get _steps {
    final d = _cache[_id];
    final versions = maps(d?['versions']);
    return versions.isEmpty ? [] : maps(versions[_version.clamp(0, versions.length - 1)]['steps']);
  }

  void _stop() {
    _timer?.cancel();
    _timer = null;
  }

  void _move(int delta) {
    _stop();
    setState(() {
      _step = (_step + delta).clamp(0, _steps.isEmpty ? 0 : _steps.length - 1);
      _slot.close();
    });
  }

  void _togglePlay() {
    if (_timer != null) {
      setState(_stop);
      return;
    }
    if (_step >= _steps.length - 1) _step = 0;
    _timer = Timer.periodic(const Duration(milliseconds: playMs), (_) {
      if (!mounted) return;
      setState(() {
        if (_step >= _steps.length - 1) {
          _stop();
        } else {
          _step++;
          _slot.close();
        }
      });
    });
    setState(() {});
  }

  @override
  Widget build(BuildContext context) {
    // pause when another tab is shown (TickerMode is off for hidden tabs)
    if (_timer != null && !TickerMode.valuesOf(context).enabled) _stop();
    final c = context.hub;
    final children = <Widget>[];
    if (_missing) {
      children.add(const EmptyState(icon: 'path', text: 'This server runs an older version of the hub API without Scenarios (/api/scenarios answered 404). Update the server to see the stories.'));
    } else if (_error != null) {
      children.add(ErrorCard(message: _error!, title: 'Scenarios unavailable'));
    } else if (_list == null) {
      children.add(const BusyLine('Loading the stories…'));
    } else {
      for (final s in maps(_list!['scenarios'])) {
        children.add(Padding(padding: const EdgeInsets.only(bottom: 8), child: _card(c, s)));
      }
      children.add(const SizedBox(height: 10));
      if (_detailError != null) {
        children.add(ErrorCard(message: _detailError!, title: 'Scenario unavailable'));
      } else if (_id != null && _cache[_id] == null) {
        children.add(const BusyLine('Opening the story…'));
      } else if (_id != null) {
        children.add(_player(context, _cache[_id]!));
      }
    }
    return PagePanel(
      title: 'Scenarios',
      pill: const Tag('real stories through the code · no AI call', tone: TagTone.teal, icon: 'path', big: true),
      subtitle:
          'Pick a story and follow it step by step, from the moment a report is sent to the moment partners hear about it. Each step says in plain words what happens, opens the exact code, and shows what the data looks like. Where a story exists in two API versions you can compare them.',
      children: children,
    );
  }

  Widget _card(HubColors c, Map<String, dynamic> s) {
    final versions = maps(s['versions']);
    final meta = versions.length > 1
        ? versions.map((v) => '${str(v['label']).split(' (').first}: ${str(v['steps'])} steps').join(' · ')
        : '${versions.isEmpty ? 0 : intOr(versions.first['steps'])} steps';
    final active = str(s['id']) == _id;
    return InkWell(
      borderRadius: BorderRadius.circular(14),
      onTap: () => _open(str(s['id'])),
      child: Container(
        padding: const EdgeInsets.all(12),
        decoration: BoxDecoration(
          color: active ? Color.alphaBlend(tint(c.teal, 7), c.surf) : c.surf,
          borderRadius: BorderRadius.circular(14),
          border: Border.all(color: active ? Color.alphaBlend(tint(c.teal, 55), c.line) : c.line),
        ),
        child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
          _Icon(str(s['icon'], 'path')),
          const SizedBox(width: 11),
          Expanded(
            child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Text(str(s['title']), style: HubFonts.display(size: 14.5, weight: FontWeight.w700, color: c.text, height: 1.3)),
              const SizedBox(height: 2),
              Text(str(s['actor']), style: HubFonts.sans(size: 12.5, color: c.text2)),
              const SizedBox(height: 2),
              Text.rich(TextSpan(style: HubFonts.sans(size: 11.5, color: c.text3), children: [
                TextSpan(text: meta),
                if (boolOf(s['compare'])) ...[
                  const TextSpan(text: ' · '),
                  WidgetSpan(alignment: PlaceholderAlignment.middle, child: Icon(ph('arrows-left-right'), size: 11, color: c.text3)),
                  const TextSpan(text: ' compare'),
                ],
              ])),
            ]),
          ),
        ]),
      ),
    );
  }

  Widget _player(BuildContext context, Map<String, dynamic> d) {
    final c = context.hub;
    final versions = maps(d['versions']);
    final v = versions.isEmpty ? <String, dynamic>{} : versions[_version.clamp(0, versions.length - 1)];
    final hasCompare = d['compare'] != null && mp(d['compare']).isNotEmpty;
    final layers = mp(d['layers']);
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
        _Icon(str(d['icon'], 'path'), big: true),
        const SizedBox(width: 12),
        Expanded(
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text(str(d['title']), style: HubFonts.display(size: 18, weight: FontWeight.w700, color: c.text)),
            const SizedBox(height: 4),
            Text(str(d['story']), style: HubFonts.sans(size: 14, color: c.text2, height: 1.55)),
          ]),
        ),
      ]),
      const SizedBox(height: 12),
      if (versions.length > 1 || hasCompare)
        Segmented(
          options: [
            for (var i = 0; i < versions.length; i++) ('v$i', str(versions[i]['label']), null),
            if (hasCompare) ('compare', 'Compare', 'arrows-left-right'),
          ],
          selected: _compare ? 'compare' : 'v$_version',
          onChanged: (id) {
            _stop();
            setState(() {
              _slot.close();
              if (id == 'compare') {
                _compare = true;
              } else {
                _compare = false;
                _version = int.parse(id.substring(1));
                _step = 0;
              }
            });
          },
        ),
      if (str(v['note']).isNotEmpty && !_compare)
        Padding(
          padding: const EdgeInsets.only(top: 10),
          child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Padding(padding: const EdgeInsets.only(top: 2), child: Icon(ph('info'), size: 14, color: c.text2)),
            const SizedBox(width: 6),
            Expanded(child: Text(str(v['note']), style: HubFonts.sans(size: 13, color: c.text2, height: 1.45))),
          ]),
        ),
      const SizedBox(height: 12),
      if (_compare) _compareView(c, mp(d['compare'])) else ..._stepsView(context, d, layers),
    ]);
  }

  List<Widget> _stepsView(BuildContext context, Map<String, dynamic> d, Map<String, dynamic> layers) {
    final c = context.hub;
    final steps = _steps;
    if (steps.isEmpty) return const [EmptyState(icon: 'path', text: 'No steps.')];
    final i = _step.clamp(0, steps.length - 1);
    final s = steps[i];
    final col = layerColor(c, str(s['layer']));
    final repo = str(d['repo'], app.selectedRepo);
    final r = s['route_info'] == null ? null : mp(s['route_info']);
    final start = positiveInt(s['start_line']);
    final end = positiveInt(s['end_line']);
    return [
      Wrap(spacing: 4, runSpacing: 6, crossAxisAlignment: WrapCrossAlignment.center, children: [
        for (var k = 0; k < steps.length; k++) ...[
          if (k > 0) Container(width: 10, height: 2, color: c.line2),
          Tooltip(
            message: '${k + 1}. ${str(steps[k]['title'])}',
            child: InkWell(
              customBorder: const CircleBorder(),
              onTap: () {
                _stop();
                setState(() {
                  _step = k;
                  _slot.close();
                });
              },
              child: Container(
                width: 30,
                height: 30,
                alignment: Alignment.center,
                decoration: BoxDecoration(
                  shape: BoxShape.circle,
                  color: k == i ? layerColor(c, str(steps[k]['layer'])) : (k < i ? Color.alphaBlend(tint(layerColor(c, str(steps[k]['layer'])), 22), c.bgElev) : c.bgElev),
                  border: Border.all(color: k == i ? layerColor(c, str(steps[k]['layer'])) : tint(layerColor(c, str(steps[k]['layer'])), 55), width: 2),
                ),
                child: Text('${k + 1}', style: HubFonts.sans(size: 12, weight: FontWeight.w600, color: k == i ? c.bg : (k < i ? c.text : c.text2))),
              ),
            ),
          ),
        ],
      ]),
      const SizedBox(height: 12),
      GestureDetector(
        // swipe left / right = Next / Back (the web page uses the arrow keys)
        onHorizontalDragEnd: (e) {
          final v = e.primaryVelocity ?? 0;
          if (v < -200) _move(1);
          if (v > 200) _move(-1);
        },
        child: Container(
          clipBehavior: Clip.antiAlias,
          decoration: BoxDecoration(
            color: Color.alphaBlend(tint(col, 5), c.surf),
            borderRadius: BorderRadius.circular(14),
            border: Border.all(color: Color.alphaBlend(tint(col, 35), c.line)),
          ),
          foregroundDecoration: BoxDecoration(border: Border(left: BorderSide(color: col, width: 4))),
          child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
            if (_timer != null) _PlayBar(key: ValueKey('play-$i'), color: col, ms: playMs),
            Padding(
              padding: const EdgeInsets.fromLTRB(16, 14, 14, 14),
              child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
                Wrap(spacing: 8, crossAxisAlignment: WrapCrossAlignment.center, children: [
                  Text('STEP ${i + 1} OF ${steps.length}', style: HubFonts.sans(size: 11.5, color: c.text3).copyWith(letterSpacing: 1)),
                  Container(
                    padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
                    decoration: BoxDecoration(borderRadius: BorderRadius.circular(999), border: Border.all(color: tint(col, 45))),
                    child: Text(str(layers[str(s['layer'])], str(s['layer'])), style: HubFonts.sans(size: 11.5, color: col)),
                  ),
                ]),
                const SizedBox(height: 6),
                Text(str(s['title']), style: HubFonts.display(size: 17, weight: FontWeight.w700, color: c.text)),
                const SizedBox(height: 6),
                Text(str(s['what']), style: HubFonts.sans(size: 14.5, color: c.text, height: 1.6)),
                if (r != null) ...[
                  const SizedBox(height: 10),
                  Wrap(spacing: 6, runSpacing: 6, crossAxisAlignment: WrapCrossAlignment.center, children: [
                    MethodBadge(str(r['method'])),
                    Text('/api${str(r['path'])}', style: HubFonts.mono(size: 12.5, color: c.text)),
                    for (final m in strs(r['middleware'])) MiddlewareChip(m),
                    LinkBtn(icon: 'signpost', label: 'Route', url: app.githubLink(str(r['file']), r['line'], r['line'], repo), tooltip: 'Where the route is declared: ${str(r['file'])}:${str(r['line'])}'),
                  ]),
                ],
                const SizedBox(height: 10),
                Wrap(spacing: 8, runSpacing: 3, crossAxisAlignment: WrapCrossAlignment.center, children: [
                  Text(str(s['symbol']), style: HubFonts.mono(size: 13, color: c.green)),
                  Muted('${str(s['file'])}${start != null ? ' · L$start${end != null && end > start ? '-$end' : ''}' : ''}', size: 12),
                ]),
                if (s['data'] != null) _DataBox(data: s['data']),
                if (str(s['watch']).isNotEmpty)
                  Container(
                    margin: const EdgeInsets.only(top: 10),
                    padding: const EdgeInsets.all(10),
                    decoration: BoxDecoration(color: tint(c.accent, 9), borderRadius: BorderRadius.circular(10), border: Border.all(color: tint(c.accent, 30))),
                    child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
                      Padding(padding: const EdgeInsets.only(top: 2), child: Icon(ph('warning'), size: 15, color: c.accent)),
                      const SizedBox(width: 8),
                      Expanded(
                        child: Text.rich(TextSpan(style: HubFonts.sans(size: 13.5, color: c.text2, height: 1.5), children: [
                          TextSpan(text: 'Worth knowing: ', style: TextStyle(fontWeight: FontWeight.w700, color: c.text)),
                          TextSpan(text: str(s['watch'])),
                        ])),
                      ),
                    ]),
                  ),
                const SizedBox(height: 12),
                Wrap(spacing: 7, runSpacing: 7, children: [
                  LinkBtn(icon: 'github-logo', label: 'Open the code', url: app.githubLink(str(s['file']), s['start_line'], s['end_line'], repo)),
                  if (str(s['found']) == 'index')
                    ActionBtn(
                      icon: 'tree-structure',
                      label: 'Impact',
                      busy: _slot.loading,
                      tooltip: 'What could break if this method changes: callers, endpoints, tests, history (no AI)',
                      onTap: () {
                        _stop();
                        runChunkTool(context, _slot, 'impact', {'file': s['file'], 'start_line': s['start_line'] ?? 1, 'repo': repo}, () => setState(() {}));
                      },
                    ),
                  ActionBtn(
                    icon: 'graph',
                    label: 'Connections',
                    tooltip: 'Who uses this file and what it uses, in the Concept Map (no AI)',
                    onTap: () {
                      _stop();
                      app.openMapFile(str(s['file']));
                    },
                  ),
                  ActionBtn(
                    icon: 'chat-circle-dots',
                    label: 'Ask about it',
                    tooltip: 'Put a question about this step into Ask',
                    onTap: () {
                      _stop();
                      context.read<ChatController>().fill('What does ${s['symbol']} do in this flow, and what does it hand over to the next step?');
                    },
                  ),
                ]),
                if (_slot.kind != null) Padding(padding: const EdgeInsets.only(top: 10), child: ToolResultView(slot: _slot, onClose: () => setState(_slot.close))),
              ]),
            ),
          ]),
        ),
      ),
      const SizedBox(height: 12),
      Wrap(alignment: WrapAlignment.center, spacing: 8, runSpacing: 8, children: [
        ChipBtn(icon: 'arrow-left', label: 'Back', onTap: i == 0 ? null : () => _move(-1)),
        ChipBtn(icon: _timer != null ? 'pause' : 'play', label: _timer != null ? 'Pause' : 'Play the story', onTap: _togglePlay),
        ChipBtn(label: 'Next', trailingIcon: 'arrow-right', strong: true, borderColor: Color.alphaBlend(tint(c.teal, 50), c.line), onTap: i == steps.length - 1 ? null : () => _move(1)),
      ]),
      const SizedBox(height: 12),
      Wrap(alignment: WrapAlignment.center, spacing: 14, runSpacing: 6, children: [
        for (final e in layers.entries)
          Row(mainAxisSize: MainAxisSize.min, children: [Dot(layerColor(c, e.key)), const SizedBox(width: 5), Muted(str(e.value), size: 12)]),
      ]),
    ];
  }

  Widget _compareView(HubColors c, Map<String, dynamic> cmp) {
    final activity = maps(cmp['activity']);
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      Text(str(cmp['title'], 'Compare'), style: HubFonts.display(size: 16, weight: FontWeight.w700, color: c.text)),
      const SizedBox(height: 4),
      Text(str(cmp['intro']), style: HubFonts.sans(size: 14, color: c.text2, height: 1.55)),
      const SizedBox(height: 10),
      for (final row in maps(cmp['rows']))
        Container(
          margin: const EdgeInsets.only(bottom: 8),
          clipBehavior: Clip.antiAlias,
          decoration: BoxDecoration(color: c.surf, borderRadius: BorderRadius.circular(12), border: Border.all(color: c.line)),
          foregroundDecoration: BoxDecoration(border: Border(left: BorderSide(color: layerColor(c, str(row['layer'])), width: 3))),
          padding: const EdgeInsets.fromLTRB(14, 10, 12, 10),
          child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
            Text(str(row['aspect']), style: HubFonts.sans(size: 14, weight: FontWeight.w600, color: c.text)),
            const SizedBox(height: 6),
            Text('V3 API (OLDER)', style: HubFonts.sans(size: 10.5, color: c.text3).copyWith(letterSpacing: 0.8)),
            Text(str(row['v3']), style: HubFonts.sans(size: 13.5, color: c.text2, height: 1.5)),
            const SizedBox(height: 6),
            Text('V5 API (CURRENT)', style: HubFonts.sans(size: 10.5, color: c.text3).copyWith(letterSpacing: 0.8)),
            Text(str(row['v5']), style: HubFonts.sans(size: 13.5, color: c.text, height: 1.5)),
          ]),
        ),
      if (activity.isNotEmpty) ...[
        const MiniHeading('Where the work happens now'),
        for (final a in activity)
          Container(
            margin: const EdgeInsets.only(bottom: 8),
            padding: const EdgeInsets.all(12),
            decoration: BoxDecoration(color: c.surf, borderRadius: BorderRadius.circular(12), border: Border.all(color: c.line)),
            child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Text(str(a['label']), style: HubFonts.sans(size: 13, color: c.text2)),
              Text(a['commits'] == null ? '–' : fmtNum(a['commits']), style: HubFonts.display(size: 22, weight: FontWeight.w700, color: c.text)),
              Muted('commit${intOr(a['commits']) == 1 ? '' : 's'}${str(a['first']).isNotEmpty ? ' since ${a['first']}' : ''}${str(a['last']).isNotEmpty ? ', last ${a['last']}' : ''}', size: 12.5),
            ]),
          ),
        const Muted('From the git history, counted at today\'s file paths: changes made before a file moved there are not included.', size: 12),
      ],
    ]);
  }
}

class _Icon extends StatelessWidget {
  const _Icon(this.name, {this.big = false});
  final String name;
  final bool big;
  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    return Container(
      width: big ? 46 : 36,
      height: big ? 46 : 36,
      decoration: BoxDecoration(color: tint(c.teal, 13), borderRadius: BorderRadius.circular(big ? 14 : 11)),
      child: Icon(ph(name), size: big ? 24 : 19, color: c.teal),
    );
  }
}

class _DataBox extends StatefulWidget {
  const _DataBox({required this.data});
  final Object? data;
  @override
  State<_DataBox> createState() => _DataBoxState();
}

class _DataBoxState extends State<_DataBox> {
  bool _open = true;
  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    return Container(
      margin: const EdgeInsets.only(top: 10),
      padding: const EdgeInsets.all(9),
      decoration: BoxDecoration(color: tint(c.bg, 35), borderRadius: BorderRadius.circular(10), border: Border.all(color: c.line)),
      child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        InkWell(
          onTap: () => setState(() => _open = !_open),
          child: Row(children: [
            Icon(ph('brackets-curly'), size: 14, color: c.text2),
            const SizedBox(width: 6),
            Text('The data at this step', style: HubFonts.sans(size: 13, color: c.text2)),
            const SizedBox(width: 6),
            const Muted('example values', size: 11.5),
            const Spacer(),
            Icon(ph(_open ? 'caret-down' : 'caret-right'), size: 13, color: c.text3),
          ]),
        ),
        if (_open) ...[const SizedBox(height: 8), CodeBlock(jsonPretty(widget.data), language: 'json', maxHeight: 260)],
      ]),
    );
  }
}

/// The 6-second progress line of a playing step.
class _PlayBar extends StatelessWidget {
  const _PlayBar({super.key, required this.color, required this.ms});
  final Color color;
  final int ms;
  @override
  Widget build(BuildContext context) => TweenAnimationBuilder<double>(
        tween: Tween(begin: 0, end: 1),
        duration: Duration(milliseconds: ms),
        builder: (_, v, _) => Align(alignment: Alignment.centerLeft, child: FractionallySizedBox(widthFactor: v, child: Container(height: 3, color: color))),
      );
}
