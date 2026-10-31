// Repository tab: what the picked code base is (GET /api/repos "about" data, or
// index.html's Ushahidi texts on an older server), its highlights and flow.
import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../core/state.dart';
import '../core/static_content.dart';
import '../core/util.dart';
import '../theme/icons.dart';
import '../theme/tokens.dart';
import '../widgets/common.dart';

Color hexColor(String hex, Color fallback) {
  final h = hex.replaceFirst('#', '');
  final v = int.tryParse(h.length == 6 ? 'FF$h' : h, radix: 16);
  return v == null ? fallback : Color(v);
}

/// `.repo-grid-card`
class GridCard extends StatelessWidget {
  const GridCard({super.key, required this.item});
  final Map<String, dynamic> item;
  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    return Container(
      margin: const EdgeInsets.only(bottom: 10),
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(color: c.surf, borderRadius: BorderRadius.circular(14), border: Border.all(color: c.line)),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Icon(ph(str(item['icon'], 'folder')), size: 24, color: hexColor(str(item['color']), c.blue)),
        const SizedBox(height: 8),
        Text(str(item['title']), style: HubFonts.sans(size: 15, weight: FontWeight.w600, color: c.text)),
        const SizedBox(height: 4),
        Text(str(item['text']), style: HubFonts.sans(size: 13.5, color: c.text2, height: 1.45)),
      ]),
    );
  }
}

/// `.repo-flow`: cards joined by down arrows; [step] adds "STEP n".
class FlowCards extends StatelessWidget {
  const FlowCards({super.key, required this.items, this.steps = false});
  final List<Map<String, dynamic>> items;
  final bool steps;
  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    return Column(children: [
      for (var i = 0; i < items.length; i++) ...[
        if (i > 0) Padding(padding: const EdgeInsets.symmetric(vertical: 6), child: Icon(ph('arrow-down'), size: 18, color: c.text3)),
        Container(
          padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 14),
          decoration: BoxDecoration(
            color: c.surf,
            borderRadius: BorderRadius.circular(14),
            border: Border.all(color: hexColor(str(items[i]['color']), c.blue).withValues(alpha: 0.5)),
          ),
          child: Row(children: [
            Icon(ph(str(items[i]['icon'], 'arrow-right')), size: 24, color: hexColor(str(items[i]['color']), c.blue)),
            const SizedBox(width: 14),
            Expanded(
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                if (steps) Text('STEP ${i + 1}', style: HubFonts.sans(size: 10.5, weight: FontWeight.w700, color: c.text2).copyWith(letterSpacing: 1)),
                Text(str(items[i]['title']), style: HubFonts.sans(size: 15, weight: FontWeight.w600, color: c.text)),
                const SizedBox(height: 2),
                Text(str(items[i]['text']), style: HubFonts.sans(size: 13.5, color: c.text2, height: 1.4)),
              ]),
            ),
          ]),
        ),
      ],
    ]);
  }
}

class RepositoryScreen extends StatelessWidget {
  const RepositoryScreen({super.key});

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    final app = context.watch<AppState>();
    final info = app.currentRepoInfo ?? const <String, dynamic>{};
    final about = app.aboutOrFallback;
    final label = str(info['label'], app.selectedRepo == 'ushahidi' ? 'Ushahidi Repository' : app.selectedRepo);
    final url = safeUrl(info['url'] ?? (app.selectedRepo == 'ushahidi' ? ushahidiRepoUrl : ''));
    final stat = mp(app.statsRepos[app.selectedRepo]);
    final languages = strs(info['languages'] ?? stat['languages']).where((l) => l != 'markdown').toList();
    final chunks = info['chunks'] ?? stat['chunks'];
    final commit = str(info['commit'], str(stat['commit']));
    final significance = app.selectedRepo == 'ushahidi' ? strs(fallbackAbout['significance']) : const <String>[];
    return ListView(padding: const EdgeInsets.fromLTRB(12, 8, 12, 32), children: [
      Container(
        padding: const EdgeInsets.fromLTRB(18, 24, 18, 24),
        decoration: BoxDecoration(color: c.panel, borderRadius: BorderRadius.circular(16), border: Border.all(color: c.line)),
        child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          Icon(ph('globe'), size: 40, color: const Color(0xFFFBBF24)),
          const SizedBox(height: 8),
          Text(label, textAlign: TextAlign.center, style: HubFonts.display(size: 26, weight: FontWeight.w800, color: c.text)),
          const SizedBox(height: 4),
          Text(str(about['tagline']), textAlign: TextAlign.center, style: HubFonts.sans(size: 14.5, color: c.text2)),
          const SizedBox(height: 12),
          Text(str(about['summary']), textAlign: TextAlign.center, style: HubFonts.sans(size: 15.5, weight: FontWeight.w500, color: c.text, height: 1.5)),
          if (chunks != null) ...[
            const SizedBox(height: 10),
            Muted('${languages.join(', ')} · ${fmtNum(chunks)} indexed chunks · commit ${commit.length > 10 ? commit.substring(0, 10) : commit}', size: 12.5),
          ],
          Divider(color: c.line, height: 36),
          if (maps(about['highlights']).isNotEmpty) ...[
            const SectionTitle('What does this repository contain?', top: 0),
            for (final h in maps(about['highlights'])) GridCard(item: h),
          ],
          if (maps(about['flow']).isNotEmpty) ...[
            SectionTitle('How does ${str(about['short'], label)} work?'),
            FlowCards(items: maps(about['flow'])),
          ],
          if (significance.isNotEmpty) ...[
            const SectionTitle('Why is this codebase significant?'),
            Text(significance.first, style: HubFonts.sans(size: 14.5, weight: FontWeight.w500, color: c.text, height: 1.6)),
            const SizedBox(height: 10),
            Text(significance.last, style: HubFonts.sans(size: 14.5, color: c.text2, height: 1.6)),
          ],
          if (url.isNotEmpty) ...[
            const SizedBox(height: 28),
            Center(child: OutlineBtn(icon: 'github-logo', label: 'View Source on GitHub', onTap: () => openUrl(context, url))),
          ],
        ]),
      ),
    ]);
  }
}
