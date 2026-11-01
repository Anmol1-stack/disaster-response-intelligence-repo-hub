// Code Search (GET /api/sourcegraph): exact keyword / symbol / path search on
// Sourcegraph, pinned to the indexed commit. No LLM. A 502 shows the server's
// "error" message (sourcegraph.com throttled or offline).
import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../core/api.dart';
import '../core/state.dart';
import '../core/util.dart';
import '../theme/icons.dart';
import '../theme/tokens.dart';
import '../widgets/common.dart';
import '../widgets/evidence.dart';

class CodeSearchScreen extends StatefulWidget {
  const CodeSearchScreen({super.key});
  @override
  State<CodeSearchScreen> createState() => _CodeSearchScreenState();
}

class _CodeSearchScreenState extends State<CodeSearchScreen> {
  final _query = TextEditingController();
  String _k = '10';
  int _seq = 0;
  bool _loading = false;
  Map<String, dynamic>? _data;
  String? _error;
  int _ms = 0;
  bool _attemptsOpen = false;

  @override
  void dispose() {
    _query.dispose();
    super.dispose();
  }

  Future<void> _search() async {
    final q = _query.text.trim();
    final app = context.read<AppState>();
    if (q.isEmpty || !app.settings.sourcegraphOn) return;
    FocusScope.of(context).unfocus();
    final seq = ++_seq;
    setState(() {
      _loading = true;
      _error = null;
    });
    final watch = Stopwatch()..start();
    try {
      final data = await app.api.get('/api/sourcegraph', query: {'q': q, 'k': _k, ...app.repoQuery}, timeout: Timeouts.sourcegraph);
      if (seq != _seq || !mounted) return;
      setState(() {
        _data = data;
        _ms = watch.elapsedMilliseconds;
      });
    } on ApiException catch (e) {
      if (seq != _seq || !mounted) return;
      setState(() {
        _data = null;
        _error = e.message;
      });
    } finally {
      if (seq == _seq && mounted) setState(() => _loading = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    final app = context.watch<AppState>();
    final settings = context.watch<Settings>();
    final on = settings.sourcegraphOn;
    final sg = mp(app.stats?['sourcegraph']);
    final host = str(sg['url']).replaceFirst(RegExp(r'^https?://'), '');
    final label = str(app.currentRepoInfo?['label'], 'Ushahidi');
    return PagePanel(
      title: 'Code Search',
      pill: const Tag('instant · no LLM', tone: TagTone.teal, icon: 'lightning', big: true),
      subtitle:
          'Exact keyword / symbol / path search on Sourcegraph, pinned to the indexed $label commit. Your words are rewritten into Sourcegraph query syntax; if a query finds nothing, simpler fallbacks run until one matches. For plain-English questions use Ask.',
      children: [
        HubSearchBox(
          controller: _query,
          compact: true,
          maxLength: 500,
          hint: 'e.g. PostPolicy, verifyEntityLoaded, routes/api.php, twilio',
          onSubmit: (_) => _search(),
          trailing: [
            HubSelect<String>(value: _k, tooltip: 'Number of results', items: const [('5', '5'), ('10', '10'), ('20', '20')], onChanged: (v) => setState(() => _k = v)),
            SendButton(icon: 'arrow-right', tooltip: 'Search', busy: _loading, onTap: _search),
          ],
        ),
        const SizedBox(height: 16),
        Container(
          padding: const EdgeInsets.fromLTRB(12, 12, 12, 12),
          decoration: BoxDecoration(color: c.surf, borderRadius: BorderRadius.circular(14), border: Border.all(color: tint(c.violet, 26))),
          child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
            Wrap(spacing: 8, runSpacing: 6, crossAxisAlignment: WrapCrossAlignment.center, children: [
              Row(mainAxisSize: MainAxisSize.min, children: [
                Icon(ph('graph'), size: 17, color: c.violet),
                const SizedBox(width: 6),
                Text('Sourcegraph', style: HubFonts.display(size: 16, weight: FontWeight.w700, color: c.text)),
              ]),
              const Tag('exact · keyword / symbol / path', tone: TagTone.violet),
              HubSwitch(
                label: 'live',
                value: on,
                tooltip: 'Turn the Sourcegraph request off when you are offline (remembered on this phone)',
                onChanged: (v) {
                  settings.setSourcegraphOn(v);
                  if (v && _query.text.trim().isNotEmpty) _search();
                },
              ),
            ]),
            const SizedBox(height: 8),
            Tooltip(
              message: '${str(sg['repo'])} @ ${str(sg['rev']).length > 12 ? str(sg['rev']).substring(0, 12) : str(sg['rev'])}',
              child: Muted(
                  'Exact keyword / symbol search on ${host.isEmpty ? 'sourcegraph.com' : host} (pinned to the indexed commit). The question is rewritten into Sourcegraph query syntax; fallbacks run until one query matches.',
                  size: 12.5),
            ),
            const SizedBox(height: 10),
            Opacity(opacity: on ? 1 : 0.6, child: _results(c, on)),
          ]),
        ),
      ],
    );
  }

  Widget _results(HubColors c, bool on) {
    if (!on) {
      return const EmptyState(icon: 'wifi-slash', text: 'Sourcegraph is off. Flip the switch to query sourcegraph.com again, or use Ask for plain-English questions.');
    }
    if (_loading) {
      return const BusyLine('Asking Sourcegraph… (the public instance can take a while when throttled)');
    }
    if (_error != null) {
      return InfoCard(
        accent: c.accent,
        icon: 'wifi-slash',
        title: 'Sourcegraph unavailable',
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          SelectableText(_error!, style: HubFonts.sans(size: 14, color: c.text, height: 1.5)),
          const SizedBox(height: 6),
          const Muted('Flip the switch above to stop asking Sourcegraph; Ask still searches the local index.', size: 12),
        ]),
      );
    }
    final d = _data;
    if (d == null) {
      return const EmptyState(icon: 'graph', text: 'Sourcegraph matches appear here with the formulated query, the intent it detected and deep links to sourcegraph.com.');
    }
    final results = maps(d['results']);
    final f = mp(d['formulation']);
    final attempts = maps(d['attempts']);
    final count = intOr(d['match_count']);
    final terms = [...strs(f['identifiers']).map((t) => (t, true)), ...strs(f['keywords']).map((t) => (t, false))];
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      Container(
        padding: const EdgeInsets.all(11),
        decoration: BoxDecoration(color: c.panel, borderRadius: BorderRadius.circular(10), border: Border.all(color: c.line)),
        child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          Wrap(spacing: 8, crossAxisAlignment: WrapCrossAlignment.center, children: [
            Text('FORMULATED QUERY', style: HubFonts.sans(size: 10.5, weight: FontWeight.w700, color: c.text3).copyWith(letterSpacing: 0.8)),
            if (str(f['intent']).isNotEmpty)
              Tooltip(message: 'Detected intent: definition = type:symbol, usage = content search, path = type:path', child: Tag(str(f['intent']), tone: TagTone.violet)),
          ]),
          const SizedBox(height: 7),
          Container(
            padding: const EdgeInsets.all(9),
            decoration: BoxDecoration(color: c.surf2, borderRadius: BorderRadius.circular(8), border: Border.all(color: c.line)),
            child: SelectableText(str(d['query']), style: HubFonts.mono(size: 12, color: c.text, height: 1.5)),
          ),
          if (attempts.length > 1) ...[
            const SizedBox(height: 8),
            InkWell(
              onTap: () => setState(() => _attemptsOpen = !_attemptsOpen),
              child: Row(children: [
                Icon(ph(_attemptsOpen ? 'caret-down' : 'caret-right'), size: 13, color: c.text3),
                const SizedBox(width: 4),
                Text('${attempts.length} queries tried (fallbacks until one matched)', style: HubFonts.sans(size: 12.5, color: c.text2)),
              ]),
            ),
            if (_attemptsOpen)
              for (var i = 0; i < attempts.length; i++)
                Container(
                  margin: const EdgeInsets.only(top: 5),
                  padding: const EdgeInsets.all(7),
                  decoration: BoxDecoration(
                    color: str(attempts[i]['query']) == str(d['query']) ? tint(c.violet, 8) : c.surf,
                    borderRadius: BorderRadius.circular(8),
                    border: Border.all(color: str(attempts[i]['query']) == str(d['query']) ? tint(c.violet, 45) : c.line),
                  ),
                  child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
                    Text('${i + 1}  ', style: HubFonts.mono(size: 11, color: c.text3)),
                    Expanded(child: Text(str(attempts[i]['query']), style: HubFonts.mono(size: 11, color: c.text))),
                    Text(' ${fmtNum(attempts[i]['match_count'])} match${intOr(attempts[i]['match_count']) == 1 ? '' : 'es'}',
                        style: HubFonts.mono(size: 11, color: str(attempts[i]['query']) == str(d['query']) ? c.violet : c.text3)),
                  ]),
                ),
          ],
          if (terms.isNotEmpty) ...[
            const SizedBox(height: 8),
            Wrap(spacing: 5, runSpacing: 5, children: [
              for (final t in terms)
                Tooltip(
                  message: t.$2 ? 'identifier found in the question' : 'keyword',
                  child: Container(
                    padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
                    decoration: BoxDecoration(
                      color: t.$2 ? tint(c.accent, 10) : c.surf2,
                      borderRadius: BorderRadius.circular(999),
                      border: Border.all(color: t.$2 ? tint(c.accent, 32) : c.line),
                    ),
                    child: Text(t.$1, style: HubFonts.mono(size: 11, color: t.$2 ? c.amberInk : c.text2)),
                  ),
                ),
            ]),
          ],
        ]),
      ),
      const SizedBox(height: 10),
      Wrap(spacing: 6, runSpacing: 6, children: [
        MetaChip(icon: 'graph', label: '${results.length} shown · ${fmtNum(count)} match${count == 1 ? '' : 'es'}', tone: ChipTone.strong),
        MetaChip(icon: 'timer', label: 'server ${fmtMs(d['duration_ms'])}', tooltip: 'time reported by the Sourcegraph server for the winning query'),
        MetaChip(icon: 'globe', label: 'total ${fmtMs(_ms)}', tooltip: 'round trip from this phone'),
        if (boolOf(d['limit_hit'])) const MetaChip(label: 'limit hit', tooltip: 'Sourcegraph stopped early at the requested count'),
        if (safeUrl(d['url']).isNotEmpty)
          MetaChip(icon: 'arrow-square-out', label: 'Open in Sourcegraph', tooltip: 'Run the same query on the Sourcegraph web UI', onTap: () => openUrl(context, str(d['url']))),
      ]),
      const SizedBox(height: 10),
      if (str(d['warning']).isNotEmpty) ...[
        WarningCard(title: 'Sourcegraph note', child: Text(str(d['warning']), style: HubFonts.sans(size: 14, color: c.text))),
        const SizedBox(height: 10),
      ],
      if (results.isEmpty && str(d['warning']).isEmpty) const EmptyState(icon: 'graph', text: 'No Sourcegraph match for these queries.'),
      for (var i = 0; i < results.length; i++)
        Padding(padding: const EdgeInsets.only(bottom: 8), child: SourceItemCard(source: results[i], rank: i + 1, why: false, opensViewer: true)),
    ]);
  }
}
