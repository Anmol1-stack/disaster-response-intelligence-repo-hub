// Test Dataset (GET /api/questions): the retrieval benchmark of the picked code
// base, grouped by category; a tap asks the question (as on the web). An older
// server without the endpoint shows index.html's 33 Ushahidi questions.
import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../core/api.dart';
import '../core/state.dart';
import '../core/static_content.dart';
import '../core/util.dart';
import '../theme/icons.dart';
import '../theme/tokens.dart';
import '../widgets/common.dart';
import 'repository.dart' show hexColor;

const _icons = ['blueprint', 'plugs-connected', 'shield-check', 'path', 'database', 'gear-six', 'bell', 'flask'];
const _colors = ['#60a5fa', '#a78bfa', '#f472b6', '#4ade80', '#fbbf24', '#2dd4bf', '#fb923c', '#e879f9'];

class DatasetScreen extends StatefulWidget {
  const DatasetScreen({super.key});
  @override
  State<DatasetScreen> createState() => _DatasetScreenState();
}

class _DatasetScreenState extends State<DatasetScreen> {
  Map<String, dynamic>? _data;
  String? _error;
  bool _fallback = false;

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    final app = context.read<AppState>();
    try {
      final d = await app.api.get('/api/questions', query: app.repoQuery);
      if (mounted) setState(() => _data = d);
    } on ApiException catch (e) {
      if (!mounted) return;
      // FastAPI's own 404 ("Not Found") = an older server without the endpoint
      if (e.notFound && e.message == 'Not Found' && app.selectedRepo == 'ushahidi') {
        setState(() {
          _data = fallbackQuestions;
          _fallback = true;
        });
      } else {
        setState(() => _error = e.message);
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    final app = context.watch<AppState>();
    final d = _data;
    final label = str(app.currentRepoInfo?['label'], 'Ushahidi');
    if (d == null) {
      return PagePanel(title: 'Test Dataset', children: [
        _error != null ? ErrorCard(message: _error!, title: 'No benchmark') : const BusyLine('Loading the benchmark…'),
      ]);
    }
    final cats = maps(d['categories']);
    return PagePanel(
      title: 'Test Dataset',
      pill: Tag('${fmtNum(d['count'])} questions · ground truth', tone: TagTone.amber, big: true),
      subtitle: 'The benchmark used by evaluate.py (${str(d['file'])}). Every question has verified answer files in $label; tap one to ask it.',
      children: [
        if (_fallback) ...[
          const Muted('This server is older and has no /api/questions: these are the questions the web page lists.', size: 12.5),
          const SizedBox(height: 12),
        ],
        for (var i = 0; i < cats.length; i++)
          Container(
            margin: const EdgeInsets.only(bottom: 12),
            padding: const EdgeInsets.all(14),
            decoration: BoxDecoration(color: c.surf, borderRadius: BorderRadius.circular(12), border: Border.all(color: c.line)),
            child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
              Row(children: [
                Icon(ph(_icons[i % _icons.length]), size: 18, color: hexColor(_colors[i % _colors.length], c.blue)),
                const SizedBox(width: 8),
                Expanded(child: Text(str(cats[i]['name']), style: HubFonts.display(size: 15, weight: FontWeight.w700, color: c.text))),
              ]),
              const SizedBox(height: 10),
              for (final q in maps(cats[i]['questions']))
                Padding(
                  padding: const EdgeInsets.only(bottom: 6),
                  child: InkWell(
                    borderRadius: BorderRadius.circular(8),
                    onTap: () => context.read<ChatController>().fill(str(q['question']), send: true),
                    child: Container(
                      padding: const EdgeInsets.symmetric(horizontal: 11, vertical: 9),
                      decoration: BoxDecoration(color: c.surf, borderRadius: BorderRadius.circular(8)),
                      child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
                        Text('→ ', style: HubFonts.sans(size: 14, color: c.text3)),
                        Expanded(child: Text(str(q['question']), style: HubFonts.sans(size: 14, color: c.text, height: 1.4))),
                      ]),
                    ),
                  ),
                ),
            ]),
          ),
      ],
    );
  }
}
