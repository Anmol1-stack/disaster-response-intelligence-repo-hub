// Evidence items (sourceItemHtml in script.js), shared by the Ask answer, Code
// Search, Investigate and the code viewer, with their tools: Explain (POST
// /api/explain), Suggest refactor (POST /api/refactor), Impact (GET /api/impact),
// "Why this result" (from the response) and File history (GET /api/history).
// Code shown here always comes from the API response.
import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../core/api.dart';
import '../core/state.dart';
import '../core/util.dart';
import '../theme/icons.dart';
import '../theme/tokens.dart';
import 'common.dart';
import 'rich.dart';

/// Explain / refactor / impact / history results per chunk, so re-opening is free (toolCache / impactCache).
final Map<String, Map<String, dynamic>> toolResultCache = {};

/// The body POST /api/explain and /api/refactor take for a chunk (chunkRequestBody).
Map<String, dynamic> chunkRequestBody(Map<String, dynamic> s, String model, Map<String, dynamic> repos) {
  final body = <String, dynamic>{};
  final external = str(s['url']).isNotEmpty;
  if (s['id'] != null && !external) {
    body['chunk_id'] = str(s['id']);
  } else {
    body['file'] = str(s['file']);
    body['start_line'] = positiveInt(s['start_line']) ?? 1;
    body['end_line'] = positiveInt(s['end_line']) ?? body['start_line'];
    final repo = external ? repoForRepository(str(s['repository']), repos) : str(s['repo']);
    if (repo.isNotEmpty) body['repo'] = repo;
  }
  if (model.isNotEmpty) body['model'] = model;
  return body;
}

String chunkIdentity(Map<String, dynamic> s, Map<String, dynamic> repos) {
  if (s['id'] != null && str(s['url']).isEmpty) return 'id:${s['id']}';
  final repo = str(s['repo']).isNotEmpty ? str(s['repo']) : repoForRepository(str(s['repository']), repos);
  return '$repo:${s['file']}:${s['start_line']}-${s['end_line']}';
}

/// One tool slot under a card ("tool-slot").
class ToolSlot {
  String? kind; // explain / refactor / impact / history
  bool loading = false;
  Map<String, dynamic>? data;
  String? error;
  bool cached = false;
  CancelToken? cancel;

  void close() {
    cancel?.cancel();
    kind = null;
    data = null;
    error = null;
    loading = false;
  }
}

/// Runs one tool for [chunk] into [slot]; [refresh] redraws the owner. AI tools run only from a tap.
Future<void> runChunkTool(BuildContext context, ToolSlot slot, String kind, Map<String, dynamic> chunk, VoidCallback refresh) async {
  final app = context.read<AppState>();
  final repos = app.statsRepos;
  String key;
  Future<Map<String, dynamic>> Function(CancelToken) call;
  if (kind == 'impact') {
    final q = {'file': str(chunk['file']), 'start_line': '${positiveInt(chunk['start_line']) ?? 1}'};
    final repo = str(chunk['repo']);
    if (repo.isNotEmpty && app.repoQuery.isNotEmpty) q['repo'] = repo;
    key = 'impact|${q.toString()}';
    call = (c) => app.api.get('/api/impact', query: q, cancel: c);
  } else if (kind == 'history') {
    final q = {'file': str(chunk['file']), ...app.repoQuery};
    final repo = str(chunk['repo']).isNotEmpty ? str(chunk['repo']) : repoForRepository(str(chunk['repository']), repos);
    if (repo.isNotEmpty && app.repoQuery.isNotEmpty) q['repo'] = repo;
    key = 'history|${q.toString()}';
    call = (c) => app.api.get('/api/history', query: q, cancel: c);
  } else {
    final model = app.currentModel;
    key = '$kind|${chunkIdentity(chunk, repos)}|$model';
    final body = chunkRequestBody(chunk, model, repos);
    call = (c) => app.api.post('/api/$kind', body, cancel: c);
  }
  slot
    ..close()
    ..kind = kind;
  final hit = toolResultCache[key];
  if (hit != null) {
    slot
      ..data = hit
      ..cached = true;
    refresh();
    return;
  }
  slot
    ..loading = true
    ..cancel = CancelToken();
  refresh();
  final token = slot.cancel!;
  try {
    final data = await call(token);
    toolResultCache[key] = data;
    if (token.isCancelled) return;
    slot.data = data;
  } on ApiException catch (e) {
    if (token.isCancelled) return;
    slot.error = e.message;
  } finally {
    if (!token.isCancelled) slot.loading = false;
    refresh();
  }
}

/// The result panel of a [ToolSlot] (renderToolResult / impactHtml).
class ToolResultView extends StatelessWidget {
  const ToolResultView({super.key, required this.slot, required this.onClose});
  final ToolSlot slot;
  final VoidCallback onClose;

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    final kind = slot.kind;
    if (kind == null) return const SizedBox.shrink();
    if (slot.loading) {
      final text = switch (kind) {
        'explain' => 'Asking the LLM to explain this code…',
        'refactor' => 'Asking the LLM for a refactor diff…',
        'history' => 'Reading the file\'s git history…',
        _ => 'Tracing callers, endpoints, tests and history…',
      };
      return BusyLine(text, onCancel: onClose);
    }
    if (slot.error != null) {
      final title = switch (kind) { 'explain' => 'Explain failed', 'refactor' => 'Refactor failed', 'history' => 'File history unavailable', _ => 'Impact analysis failed' };
      return ErrorCard(message: slot.error!, title: title, action: OutlineBtn(icon: 'x', label: 'Close', onTap: onClose));
    }
    final d = slot.data ?? const {};
    if (kind == 'impact') return ImpactView(data: d, onClose: onClose);
    if (kind == 'history') return _HistoryView(data: d, onClose: onClose);
    final explain = kind == 'explain';
    final color = explain ? c.accent : c.violet;
    return Container(
      padding: const EdgeInsets.fromLTRB(12, 10, 12, 12),
      decoration: BoxDecoration(color: c.surf, borderRadius: BorderRadius.circular(12), border: Border.all(color: tint(color, 35))),
      child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        Wrap(spacing: 6, runSpacing: 6, crossAxisAlignment: WrapCrossAlignment.center, children: [
          Row(mainAxisSize: MainAxisSize.min, children: [
            Icon(ph(explain ? 'sparkle' : 'git-diff'), size: 15, color: explain ? c.amberInk : c.violet),
            const SizedBox(width: 5),
            Text(explain ? 'Explanation' : 'Refactor proposal',
                style: HubFonts.sans(size: 13.5, weight: FontWeight.w600, color: explain ? c.amberInk : c.violet)),
          ]),
          if (str(d['llm_model']).isNotEmpty) MetaChip(icon: 'robot', label: str(d['llm_model']).split('/').last, tooltip: str(d['llm_model'])),
          if (str(d['prompt_version']).isNotEmpty) MetaChip(icon: 'scroll', label: str(d['prompt_version']), tooltip: 'Prompt template version'),
          if (mp(d['timings'])['generation_ms'] != null) MetaChip(icon: 'timer', label: fmtMs(mp(d['timings'])['generation_ms'])),
          if (slot.cached) const MetaChip(label: 'cached', tooltip: 'Shown from this app\'s cache, no new LLM call'),
          OutlineBtn(
            icon: 'copy',
            label: explain ? 'Copy' : 'Copy diff',
            onTap: () => copyText(context, explain ? str(d['explanation']) : str(d['diff'])),
          ),
          OutlineBtn(icon: 'x', label: '', tooltip: 'Close', onTap: onClose),
        ]),
        const SizedBox(height: 10),
        if (explain) HubMarkdown(str(d['explanation']), size: 14),
        if (!explain) ...[
          if (str(d['rationale']).isNotEmpty) ...[HubMarkdown(str(d['rationale']), size: 14), const SizedBox(height: 10)],
          CodeBlock(str(d['diff']), language: 'diff', maxHeight: 440),
          const SizedBox(height: 8),
          Row(children: [
            Icon(ph('info'), size: 13, color: c.text3),
            const SizedBox(width: 5),
            const Expanded(child: Muted('A proposal, not an applied change: review it against the file before using it.', size: 12)),
          ]),
        ],
      ]),
    );
  }
}

Color riskColor(HubColors c, String risk) => switch (risk) { 'high' => c.red, 'medium' => c.accent, 'low' => c.green, _ => c.text2 };
ChipTone riskTone(String risk) => switch (risk) { 'high' => ChipTone.bad, 'medium' => ChipTone.warn, 'low' => ChipTone.ok, _ => ChipTone.normal };

class ImpactView extends StatelessWidget {
  const ImpactView({super.key, required this.data, required this.onClose});
  final Map<String, dynamic> data;
  final VoidCallback onClose;

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    final app = context.read<AppState>();
    final d = data;
    final t = mp(d['target']);
    final repo = str(d['repo'], app.selectedRepo);
    final name = str(t['method']).isNotEmpty ? '${str(t['class'])}::${str(t['method'])}' : str(t['class'], str(t['source'], 'this code'));
    final callers = maps(d['callers']);
    final endpoints = maps(d['endpoints']);
    final tests = maps(d['tests']);
    final h = d['history'] == null ? null : mp(d['history']);
    final possible = intOr(d['possible_callers']);
    Widget link(String label, String file, Object? s, Object? e) => InkWell(
          onTap: () => openUrl(context, app.githubLink(file, s, e, repo)),
          child: Text(label, style: HubFonts.mono(size: 12.5, color: c.blue).copyWith(decoration: TextDecoration.underline, decorationColor: c.blue)),
        );
    Widget section(String icon, String title, int count, List<Widget> items, String empty) => Padding(
          padding: const EdgeInsets.only(top: 10),
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Row(children: [
              Icon(ph(icon), size: 15, color: c.text),
              const SizedBox(width: 6),
              Text(title, style: HubFonts.sans(size: 13.5, weight: FontWeight.w600, color: c.text)),
              const SizedBox(width: 6),
              Tag('$count'),
            ]),
            const SizedBox(height: 5),
            if (count == 0) Muted(empty) else ...items.map((w) => Padding(padding: const EdgeInsets.only(left: 6, bottom: 5), child: w)),
          ]),
        );
    final repoUrl = str(mp(app.statsRepos[repo])['url'], ushahidiRepoUrl).replaceAll(RegExp(r'/$'), '');
    return Container(
      padding: const EdgeInsets.fromLTRB(12, 10, 12, 12),
      decoration: BoxDecoration(color: c.surf, borderRadius: BorderRadius.circular(12), border: Border.all(color: c.line2)),
      child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        Wrap(spacing: 6, runSpacing: 6, crossAxisAlignment: WrapCrossAlignment.center, children: [
          Row(mainAxisSize: MainAxisSize.min, children: [
            Icon(ph('tree-structure'), size: 15, color: c.text),
            const SizedBox(width: 5),
            Text('Impact of changing ', style: HubFonts.sans(size: 13.5, weight: FontWeight.w600, color: c.text)),
          ]),
          InlineCode(name),
          MetaChip(icon: 'gauge', label: '${str(d['risk'], '?')} risk', tone: riskTone(str(d['risk'])), tooltip: 'A rule of thumb from the counts below, not a guarantee'),
          OutlineBtn(icon: 'x', label: '', tooltip: 'Close', onTap: onClose),
        ]),
        const SizedBox(height: 6),
        for (final r in strs(d['reasons'])) Text('• $r', style: HubFonts.sans(size: 13, color: c.text2, height: 1.45)),
        section('arrow-bend-up-left', 'Callers', callers.length, [
          for (final x in callers)
            Wrap(spacing: 6, crossAxisAlignment: WrapCrossAlignment.center, children: [
              Tooltip(
                message: str(x['certainty']) == 'certain'
                    ? 'A call on \$this / self / the class itself, in the same class or one that extends or uses it'
                    : 'A call on a parameter declared with this class as its type',
                child: Tag(str(x['certainty']), tone: str(x['certainty']) == 'certain' ? TagTone.teal : TagTone.neutral),
              ),
              link('${str(x['class'])}::${str(x['method'])}', str(x['file']), x['start_line'], x['end_line']),
              Muted('${str(x['file'])}:${str(x['start_line'])}', size: 12),
            ]),
        ], 'No certain or likely caller in the index.'),
        if (possible > 0)
          Padding(
            padding: const EdgeInsets.only(top: 6),
            child: Muted(
                '$possible more place${possible == 1 ? '' : 's'} call a method with the same name on another object${boolOf(d['common_name']) ? ' (a very common method name, so most are unrelated)' : ''}: '
                '${maps(d['possible_sample']).take(4).map((x) => '${str(x['class'])}::${str(x['method'])}').join(', ')}${possible > 4 ? '…' : ''}'),
          ),
        section('plugs-connected', 'API endpoints reaching it', endpoints.length, [
          for (final e in endpoints)
            Wrap(spacing: 6, crossAxisAlignment: WrapCrossAlignment.center, children: [
              MethodBadge(str(e['method'])),
              Text(str(e['path']), style: HubFonts.mono(size: 12.5, color: c.text)),
              if (str(e['via']).isNotEmpty) Muted('via ${str(e['via'])}', size: 12),
            ]),
        ], 'No route leads here directly or through a known caller.'),
        section('test-tube', 'Tests', tests.length, [
          for (final x in tests)
            Wrap(spacing: 6, crossAxisAlignment: WrapCrossAlignment.center, children: [
              link(str(x['file']).split('/').last, str(x['file']), 1, 1),
              Muted(
                  str(x['mentions']) == 'endpoint'
                      ? 'requests ${str(x['endpoint'])}'
                      : (str(x['mentions']) == 'both' ? 'names the class and the method' : 'names the class'),
                  size: 12),
            ]),
        ], 'No test file names the class or requests its endpoints.'),
        Padding(
          padding: const EdgeInsets.only(top: 10),
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Row(children: [
              Icon(ph('git-commit'), size: 15, color: c.text),
              const SizedBox(width: 6),
              Text('File history', style: HubFonts.sans(size: 13.5, weight: FontWeight.w600, color: c.text)),
            ]),
            const SizedBox(height: 5),
            if (h == null) const Muted('No history recorded for this file.') else HistorySummary(history: h, repoUrl: repoUrl),
          ]),
        ),
      ]),
    );
  }
}

/// Commit count, first / last change, top contributors and recent commits (GET /api/history, impact "history").
class HistorySummary extends StatelessWidget {
  const HistorySummary({super.key, required this.history, required this.repoUrl});
  final Map<String, dynamic> history;
  final String repoUrl;

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    final h = history;
    final commits = intOr(h['commits']);
    final authors = lst(h['top_authors']).map((a) => lst(a)).where((a) => a.length >= 2).map((a) => '${str(a[0])} (${str(a[1])})').join(', ');
    return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Text(
          'Changed in $commits commit${commits == 1 ? '' : 's'} from ${str(h['first'])} to ${str(h['last'])}; last by ${str(h['last_author'])}.'
          '${authors.isNotEmpty ? ' Top contributors: $authors.' : ''}',
          style: HubFonts.sans(size: 13, color: c.text, height: 1.45)),
      const SizedBox(height: 4),
      for (final r in maps(h['recent']))
        Padding(
          padding: const EdgeInsets.only(top: 3),
          child: Wrap(spacing: 5, crossAxisAlignment: WrapCrossAlignment.center, children: [
            InkWell(onTap: () => openUrl(context, '$repoUrl/commit/${str(r['sha'])}'), child: InlineCode(str(r['sha']).length > 7 ? str(r['sha']).substring(0, 7) : str(r['sha']), color: c.blue)),
            Text('${str(r['date'])} · ${str(r['author'])} · ${str(r['subject'])}', style: HubFonts.sans(size: 12.5, color: c.text2)),
          ]),
        ),
    ]);
  }
}

class _HistoryView extends StatelessWidget {
  const _HistoryView({required this.data, required this.onClose});
  final Map<String, dynamic> data;
  final VoidCallback onClose;

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    final app = context.read<AppState>();
    final h = data['history'] == null ? null : mp(data['history']);
    final repoUrl = str(mp(app.statsRepos[app.selectedRepo])['url'], ushahidiRepoUrl).replaceAll(RegExp(r'/$'), '');
    return Container(
      padding: const EdgeInsets.fromLTRB(12, 10, 12, 12),
      decoration: BoxDecoration(color: c.surf, borderRadius: BorderRadius.circular(12), border: Border.all(color: c.line2)),
      child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        Row(children: [
          Icon(ph('git-commit'), size: 15, color: c.text),
          const SizedBox(width: 6),
          Expanded(child: Text('File history', style: HubFonts.sans(size: 13.5, weight: FontWeight.w600, color: c.text))),
          OutlineBtn(icon: 'x', label: '', tooltip: 'Close', onTap: onClose),
        ]),
        const SizedBox(height: 6),
        if (h == null) const Muted('No history recorded for this file.') else HistorySummary(history: h, repoUrl: repoUrl),
      ]),
    );
  }
}

/// "Why this result": the hybrid score terms and the ranks (whyPanelHtml).
class WhyPanel extends StatelessWidget {
  const WhyPanel({super.key, required this.source});
  final Map<String, dynamic> source;

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    final app = context.read<AppState>();
    final why = mp(source['why']);
    final w = {'exact_identifier': 0.10, 'identifier': 0.03, 'code': 0.01, 'structural': 0.01, 'implementation': 0.02, ...mp(app.stats?['weights'])};
    double num(Object? v) => dbl(v) ?? 0;
    final identifiers = strs(why['identifier_matches']);
    final codeWords = strs(why['code_matches']);
    final structural = strs(why['structural_matches']);
    final similarity = num(why['similarity']);
    final exact = num(why['exact_identifier_score']);
    final implementation = num(why['implementation_score']);
    (String, Color, double, double, double, String, String, bool) words(String label, List<String> list, Object? weight, String where, Color tone) => (
          label, tone, list.length.toDouble(), 5, num(weight) * list.length, list.join(', '),
          list.isNotEmpty ? '${list.length} × ${num(weight)}: question words found in $where (bar full at 5 words)' : 'no question word appears in $where', false,
        );
    final terms = [
      ('Semantic similarity', c.teal, similarity, 1.0, similarity, '1 − cosine distance ${num(why['distance']).toStringAsFixed(3)}',
          'Cosine similarity of the question and chunk embeddings: the base of the hybrid score (bar: 0 to 1)', true),
      ('Exact identifier', c.accent, exact, 3.0, num(w['exact_identifier']) * exact, exact > 0 ? '${exact.round()} of 3 names spelled out' : '',
          exact > 0 ? '${exact.round()} × ${num(w['exact_identifier'])}: every word of the file, class or method name appears in the question (bar: 0 to 3 names)' : 'no file, class or method name is fully spelled out in the question', false),
      words('Identifier words', identifiers, w['identifier'], 'the file / class / method / namespace names', c.violet),
      words('Code words', codeWords, w['code'], 'the code body', c.blue),
      words('Structural', structural, w['structural'], 'calls, parameter types and assignments', c.pink),
      ('Implementation', c.green, implementation, 1.0, num(w['implementation']) * implementation, implementation > 0 ? 'concrete method / function' : '',
          implementation > 0 ? '${num(w['implementation'])}: a concrete (non-abstract) method or function' : 'not a concrete method or function (interface, abstract method, file or doc chunk)', false),
    ];
    final bonus = terms.skip(1).fold<double>(0, (s, t) => s + t.$5);
    final score = dbl(source['score']) ?? similarity + bonus;
    final semantic = positiveInt(why['semantic_rank']);
    final hybrid = positiveInt(why['hybrid_rank']);
    final finalRank = positiveInt(why['final_rank']);
    Widget rank(String name, int? r, String tip) => Tooltip(
          message: tip,
          child: Container(
            padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
            decoration: BoxDecoration(color: c.surf2, borderRadius: BorderRadius.circular(999), border: Border.all(color: c.line)),
            child: Text.rich(TextSpan(children: [
              TextSpan(text: '$name ', style: HubFonts.mono(size: 11, color: c.text2)),
              TextSpan(text: r == null ? '–' : '#$r', style: HubFonts.mono(size: 11, weight: FontWeight.w600, color: c.text)),
            ])),
          ),
        );
    Widget? moved;
    if (boolOf(why['reranked_by_llm'])) {
      final delta = hybrid != null && finalRank != null ? hybrid - finalRank : 0;
      final text = delta > 0 ? 'moved up $delta by the LLM reranker' : (delta < 0 ? 'moved down ${-delta} by the LLM reranker' : 'position confirmed by the LLM reranker');
      final col = delta > 0 ? c.green : (delta < 0 ? c.red : c.amberInk);
      moved = Tooltip(
        message: 'The top ${app.rerankTopK} hybrid candidates were reordered by the LLM',
        child: Container(
          padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
          decoration: BoxDecoration(color: tint(col, 10), borderRadius: BorderRadius.circular(999), border: Border.all(color: tint(col, 35))),
          child: Row(mainAxisSize: MainAxisSize.min, children: [
            Icon(ph(delta > 0 ? 'trend-up' : (delta < 0 ? 'trend-down' : 'equals')), size: 12, color: col),
            const SizedBox(width: 4),
            Text(text, style: HubFonts.mono(size: 11, color: col)),
          ]),
        ),
      );
    } else if (finalRank != null) {
      moved = rank('not reranked by the LLM', null, 'Either no LLM was used (Code Search never uses one) or this chunk was outside the reranked window');
    }
    return Container(
      padding: const EdgeInsets.fromLTRB(12, 10, 12, 10),
      decoration: BoxDecoration(color: c.surf, borderRadius: BorderRadius.circular(12), border: Border.all(color: tint(c.teal, 28))),
      child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        Wrap(alignment: WrapAlignment.spaceBetween, crossAxisAlignment: WrapCrossAlignment.center, spacing: 8, children: [
          Row(mainAxisSize: MainAxisSize.min, children: [
            Icon(ph('chart-bar-horizontal'), size: 15, color: c.teal),
            const SizedBox(width: 5),
            Text('Why this result', style: HubFonts.sans(size: 13.5, weight: FontWeight.w600, color: c.teal)),
          ]),
          Tooltip(
            message: 'similarity ${similarity.toStringAsFixed(3)} + bonuses ${bonus.toStringAsFixed(3)}',
            child: Text.rich(TextSpan(children: [
              TextSpan(text: 'hybrid score ', style: HubFonts.mono(size: 11.5, color: c.text2)),
              TextSpan(text: score.toStringAsFixed(3), style: HubFonts.mono(size: 11.5, weight: FontWeight.w600, color: c.text)),
            ])),
          ),
        ]),
        const SizedBox(height: 10),
        for (final t in terms)
          Tooltip(
            message: t.$7,
            child: Padding(
              padding: const EdgeInsets.only(bottom: 8),
              child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
                Row(children: [
                  Expanded(child: Text(t.$1, style: HubFonts.sans(size: 12.5, color: t.$5 > 0 ? c.text : c.text3))),
                  Text('${!t.$8 && t.$5 > 0 ? '+' : ''}${t.$5.toStringAsFixed(3)}', style: HubFonts.mono(size: 12, color: t.$5 > 0 ? c.text : c.text3)),
                ]),
                const SizedBox(height: 4),
                ClipRRect(
                  borderRadius: BorderRadius.circular(4),
                  child: LinearProgressIndicator(
                    value: (t.$3 / t.$4).clamp(0, 1).toDouble(),
                    minHeight: 7,
                    backgroundColor: c.surf3,
                    valueColor: AlwaysStoppedAnimation(t.$5 > 0 ? t.$2 : c.text3),
                  ),
                ),
                if (t.$5 > 0 && t.$6.isNotEmpty) Padding(padding: const EdgeInsets.only(top: 3), child: Text(t.$6, style: HubFonts.mono(size: 11, color: c.text3))),
              ]),
            ),
          ),
        const Muted('Bars: each term on its own scale (similarity 0–1, names 0–3, words 0–5, implementation 0–1). Numbers: what the term adds to the hybrid score.', size: 11.5),
        Divider(color: c.line, height: 20),
        Wrap(spacing: 6, runSpacing: 6, crossAxisAlignment: WrapCrossAlignment.center, children: [
          rank('semantic', semantic, 'rank by vector similarity alone'),
          Icon(ph('arrow-right'), size: 12, color: c.text3),
          rank('hybrid', hybrid, 'rank after the identifier / code / structural bonuses'),
          Icon(ph('arrow-right'), size: 12, color: c.text3),
          rank('final', finalRank, 'rank shown to you (after the LLM reranker when it ran)'),
          ?moved,
        ]),
      ]),
    );
  }
}

/// One evidence item. [llmContext]: the API marked it in_prompt (the model read it as SOURCE n).
class SourceItemCard extends StatefulWidget {
  const SourceItemCard({
    super.key,
    required this.source,
    required this.rank,
    this.actions = true,
    this.why = true,
    this.llmContext = false,
    this.opensViewer = false,
    this.initiallyOpen = false,
    this.showHistory = false,
  });
  final Map<String, dynamic> source;
  final int rank;
  final bool actions;
  final bool why;
  final bool llmContext;

  /// Tap opens the full-screen code viewer instead of expanding in place (Code Search).
  final bool opensViewer;
  final bool initiallyOpen;
  final bool showHistory;

  @override
  State<SourceItemCard> createState() => SourceItemCardState();
}

class SourceItemCardState extends State<SourceItemCard> {
  late bool open = widget.initiallyOpen;
  bool whyOpen = false;
  bool flash = false;
  final slot = ToolSlot();

  /// A citation jumped here: open, scroll into view, flash.
  void reveal() {
    setState(() {
      open = true;
      flash = widget.llmContext;
    });
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted) return;
      Scrollable.ensureVisible(context, duration: const Duration(milliseconds: 350), alignment: 0.2);
      Future.delayed(const Duration(milliseconds: 1600), () {
        if (mounted) setState(() => flash = false);
      });
    });
  }

  @override
  void dispose() {
    slot.cancel?.cancel();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    final app = context.watch<AppState>();
    final s = widget.source;
    final external = str(s['url']).isNotEmpty;
    final file = str(s['file']);
    final slash = file.lastIndexOf('/');
    final dir = slash >= 0 ? file.substring(0, slash + 1) : '';
    final name = slash >= 0 ? file.substring(slash + 1) : file;
    final type = str(s['type']).toLowerCase();
    final lines = lineLabel(s['start_line'], s['end_line']);
    final matches = positiveInt(s['matches']);
    final context0 = [str(s['class']), str(s['method'])].where((x) => x.isNotEmpty).join('::');
    final repo = external ? repoForRepository(str(s['repository']), app.statsRepos) : str(s['repo'], app.defaultRepo);
    final multiRepo = repo.isNotEmpty && repo != app.defaultRepo;
    final href = external ? safeUrl(s['url']) : safeUrl(app.githubLink(file, s['start_line'], s['end_line'], repo));
    final score = dbl(s['score']);
    final language = external && type == 'content' ? 'plaintext' : languageFor(file, type);
    final canExplain = widget.actions && file.isNotEmpty && s['start_line'] != null && type != 'path';
    final canImpact = widget.actions && !external && file.isNotEmpty && s['start_line'] != null;
    final accentOpen = external ? c.violet : c.green;

    final top = Wrap(spacing: 7, runSpacing: 5, crossAxisAlignment: WrapCrossAlignment.center, children: [
      Tooltip(
        message: widget.llmContext ? 'SOURCE ${widget.rank}: in the model\'s prompt' : 'rank ${widget.rank}',
        child: Container(
          width: 24,
          height: 24,
          alignment: Alignment.center,
          decoration: BoxDecoration(color: c.surf2, borderRadius: BorderRadius.circular(7)),
          child: Text('${widget.rank}', style: HubFonts.mono(size: 11, weight: FontWeight.w600, color: c.text2)),
        ),
      ),
      if (widget.llmContext)
        Tooltip(
          message: 'Sent to the model as SOURCE ${widget.rank}: a (SOURCE ${widget.rank}) citation in the answer points at this code',
          child: Container(
            padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
            decoration: BoxDecoration(color: tint(c.accent, 14), borderRadius: BorderRadius.circular(6), border: Border.all(color: tint(c.accent, 35))),
            child: Text('IN PROMPT', style: HubFonts.sans(size: 9.5, weight: FontWeight.w800, color: c.amberInk).copyWith(letterSpacing: 0.6)),
          ),
        ),
      Text.rich(TextSpan(children: [
        WidgetSpan(alignment: PlaceholderAlignment.middle, child: Padding(padding: const EdgeInsets.only(right: 5), child: Icon(ph(fileIconName(file, type)), size: 14, color: c.green))),
        TextSpan(text: dir, style: HubFonts.mono(size: 12.5, color: c.text3)),
        TextSpan(text: name, style: HubFonts.mono(size: 12.5, weight: FontWeight.w600, color: c.text)),
      ])),
      if (lines.isNotEmpty)
        Container(
          padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 1),
          decoration: BoxDecoration(borderRadius: BorderRadius.circular(6), border: Border.all(color: c.line)),
          child: Text(lines, style: HubFonts.mono(size: 11, color: c.text3)),
        ),
      if (external && str(s['repository']).isNotEmpty) _RepoBadge(str(s['repository']).replaceFirst('github.com/', ''), c.violet, 'Sourcegraph repository'),
      if (!external && multiRepo) _RepoBadge(repo, c.teal, 'Indexed repository'),
      if (href.isNotEmpty)
        external
            ? LinkBtn(icon: 'arrow-square-out', label: 'Sourcegraph', url: href, tooltip: 'Open this match on Sourcegraph')
            : LinkBtn(icon: 'github-logo', label: 'GitHub', url: href, tooltip: 'Open these lines on GitHub at the indexed commit'),
    ]);

    final bottom = Wrap(spacing: 9, runSpacing: 4, crossAxisAlignment: WrapCrossAlignment.center, children: [
      if (context0.isNotEmpty) Text(context0, style: HubFonts.mono(size: 12.5, color: c.green)),
      if (type.isNotEmpty) _TypeBadge(type),
      if (external && matches != null) Text('$matches matching line${matches == 1 ? '' : 's'}', style: HubFonts.mono(size: 11.5, color: c.violet)),
      if (score != null)
        Tooltip(
          message: 'hybrid score (semantic similarity + identifier / code / structural bonuses)',
          child: Row(mainAxisSize: MainAxisSize.min, children: [
            SizedBox(
              width: 64,
              child: ClipRRect(
                borderRadius: BorderRadius.circular(3),
                child: LinearProgressIndicator(value: (score.clamp(0.04, 1)).toDouble(), minHeight: 5, backgroundColor: c.surf3, valueColor: AlwaysStoppedAnimation(c.teal)),
              ),
            ),
            const SizedBox(width: 6),
            Text(score.toStringAsFixed(2), style: HubFonts.mono(size: 11, color: c.text3)),
          ]),
        ),
    ]);

    final buttons = <Widget>[
      if (canExplain) ...[
        ActionBtn(icon: 'sparkle', label: 'Explain', busy: slot.loading && slot.kind == 'explain', tooltip: 'Ask the LLM what this code does', onTap: () => runChunkTool(context, slot, 'explain', s, () => setState(() {}))),
        ActionBtn(icon: 'git-diff', label: 'Suggest refactor', color: c.violet, busy: slot.loading && slot.kind == 'refactor', tooltip: 'Ask the LLM for one small refactor as a unified diff', onTap: () => runChunkTool(context, slot, 'refactor', s, () => setState(() {}))),
      ],
      if (canImpact)
        ActionBtn(icon: 'tree-structure', label: 'Impact', busy: slot.loading && slot.kind == 'impact', tooltip: 'What could break if this code changes: callers, API endpoints, tests and file history (no LLM)', onTap: () => runChunkTool(context, slot, 'impact', s, () => setState(() {}))),
      if (widget.why && s['why'] != null)
        ActionBtn(icon: 'chart-bar-horizontal', label: 'Why this result', color: c.teal, active: whyOpen, tooltip: 'How the hybrid score and the ranks came about', onTap: () => setState(() => whyOpen = !whyOpen)),
      if (widget.showHistory && file.isNotEmpty && repo.isNotEmpty)
        ActionBtn(icon: 'git-commit', label: 'File history', color: c.blue, busy: slot.loading && slot.kind == 'history', tooltip: 'Commits, contributors and recent changes of this file (no LLM)', onTap: () => runChunkTool(context, slot, 'history', s, () => setState(() {}))),
    ];

    return AnimatedContainer(
      duration: const Duration(milliseconds: 250),
      padding: const EdgeInsets.fromLTRB(11, 10, 11, 10),
      decoration: BoxDecoration(
        color: open ? c.bgElev : c.panel,
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: flash ? c.accent : (open ? tint(accentOpen, 40) : c.line), width: flash ? 2 : 1),
        boxShadow: flash ? [BoxShadow(color: tint(c.accent, 30), spreadRadius: 3)] : null,
      ),
      child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        InkWell(
          onTap: () {
            if (widget.opensViewer) {
              Navigator.of(context).push(MaterialPageRoute(builder: (_) => CodeViewScreen(source: s, rank: widget.rank)));
            } else {
              setState(() => open = !open);
            }
          },
          child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
            top,
            const SizedBox(height: 6),
            bottom,
            SummaryLine(str(s['summary'])),
          ]),
        ),
        if (open) ...[
          const SizedBox(height: 10),
          CodeBlock(str(s['content']), language: language),
          if (buttons.isNotEmpty) Padding(padding: const EdgeInsets.only(top: 10), child: Wrap(spacing: 7, runSpacing: 7, children: buttons)),
          if (whyOpen) Padding(padding: const EdgeInsets.only(top: 10), child: WhyPanel(source: s)),
          if (slot.kind != null) Padding(padding: const EdgeInsets.only(top: 10), child: ToolResultView(slot: slot, onClose: () => setState(slot.close))),
        ],
      ]),
    );
  }
}

class _RepoBadge extends StatelessWidget {
  const _RepoBadge(this.label, this.color, this.tip);
  final String label;
  final Color color;
  final String tip;
  @override
  Widget build(BuildContext context) => Tooltip(
        message: tip,
        child: Container(
          padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 1),
          decoration: BoxDecoration(color: tint(color, 10), borderRadius: BorderRadius.circular(999), border: Border.all(color: tint(color, 30))),
          child: Text(label, style: HubFonts.sans(size: 11, weight: FontWeight.w600, color: color)),
        ),
      );
}

class _TypeBadge extends StatelessWidget {
  const _TypeBadge(this.type);
  final String type;
  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    final parts = type.split(':');
    final kind = parts.first;
    final label = parts.length > 1 ? '$kind · ${parts[1]}' : kind;
    final color = switch (kind) {
      'method' || 'symbol' => c.violet,
      'function' => c.orange,
      'file' || 'path' => c.blue,
      'doc' => c.teal,
      'content' => c.pink,
      _ => null,
    };
    return Tooltip(
      message: parts.length > 1 ? 'Sourcegraph $kind match (${parts[1]})' : '$kind chunk',
      child: Container(
        padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
        decoration: BoxDecoration(color: color == null ? c.surf2 : tint(color, 14), borderRadius: BorderRadius.circular(6)),
        child: Text(label.toUpperCase(), style: HubFonts.sans(size: 10, weight: FontWeight.w700, color: color ?? c.text3).copyWith(letterSpacing: 0.5)),
      ),
    );
  }
}

/// "tap opens the code": one chunk full screen with every tool, including File history.
class CodeViewScreen extends StatelessWidget {
  const CodeViewScreen({super.key, required this.source, this.rank = 1});
  final Map<String, dynamic> source;
  final int rank;

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(title: Text(str(source['file']).split('/').last)),
        body: HubBackground(
          child: ListView(padding: const EdgeInsets.all(12), children: [
            SourceItemCard(source: source, rank: rank, initiallyOpen: true, showHistory: true),
          ]),
        ),
      );
}

/// Compact endpoint row (endpointRowHtml(e, true)): method, path, handler, middleware, code links.
class EndpointLine extends StatelessWidget {
  const EndpointLine({super.key, required this.endpoint, this.trailing = const []});
  final Map<String, dynamic> endpoint;
  final List<Widget> trailing;

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    final app = context.read<AppState>();
    final e = endpoint;
    final h = e['handler'] == null ? null : mp(e['handler']);
    final controller = str(e['controller']);
    Widget handler;
    if (controller.isEmpty) {
      handler = const Muted('no controller');
    } else if (controller == 'closure') {
      handler = const Muted('inline function');
    } else {
      handler = Text.rich(TextSpan(children: [
        TextSpan(text: '$controller::${str(e['action'], '?')}', style: HubFonts.mono(size: 12.5, color: c.green)),
        if (h != null && str(h['inherited_from']).isNotEmpty)
          TextSpan(text: '  inherited from ${str(h['inherited_from'])}', style: HubFonts.sans(size: 11.5, color: c.text3)),
      ]));
    }
    final code = h == null ? '' : app.githubLink(str(h['file']), h['start_line'], h['end_line']);
    final route = str(e['route_file']).isEmpty ? '' : app.githubLink(str(e['route_file']), e['route_line'], e['route_line']);
    return Container(
      padding: const EdgeInsets.fromLTRB(11, 9, 11, 9),
      decoration: BoxDecoration(color: tint(c.text, 3), borderRadius: BorderRadius.circular(12), border: Border.all(color: c.line)),
      child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        Wrap(spacing: 7, runSpacing: 5, crossAxisAlignment: WrapCrossAlignment.center, children: [
          MethodBadge(str(e['method'])),
          Text(str(e['path']), style: HubFonts.mono(size: 13, color: c.text)),
          Icon(ph('arrow-right'), size: 13, color: c.text3),
          handler,
        ]),
        const SizedBox(height: 6),
        Wrap(spacing: 6, runSpacing: 6, crossAxisAlignment: WrapCrossAlignment.center, children: [
          for (final m in strs(e['middleware'])) MiddlewareChip(m),
          if (code.isNotEmpty) LinkBtn(icon: 'github-logo', label: 'Handler code', url: code, tooltip: '${str(h?['file'])} lines ${str(h?['start_line'])}-${str(h?['end_line'])}'),
          if (route.isNotEmpty) LinkBtn(icon: 'signpost', label: 'Route', url: route, tooltip: 'Where the route is declared: ${str(e['route_file'])}:${str(e['route_line'])}'),
          ...trailing,
        ]),
      ]),
    );
  }
}

/// "Matching endpoints" card of an answer / investigation (endpointsCardHtml).
class EndpointsCard extends StatelessWidget {
  const EndpointsCard({super.key, required this.endpoints});
  final List<Map<String, dynamic>> endpoints;

  @override
  Widget build(BuildContext context) {
    if (endpoints.isEmpty) return const SizedBox.shrink();
    return InfoCard(
      icon: 'plugs-connected',
      titleWidget: Wrap(spacing: 8, crossAxisAlignment: WrapCrossAlignment.center, children: [
        Text('Matching endpoints', style: HubFonts.sans(size: 14, weight: FontWeight.w600, color: context.hub.text)),
        const Tag('from the route files'),
      ]),
      child: Column(children: [for (final e in endpoints) Padding(padding: const EdgeInsets.only(bottom: 7), child: EndpointLine(endpoint: e))]),
    );
  }
}
