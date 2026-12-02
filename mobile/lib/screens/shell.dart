// The web page's sidebar as a navigation drawer: brand, "Code base" picker,
// Workspace / Project tabs in the same order with the same icons and tags,
// theme switch and the repository's GitHub link at the bottom.
import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../core/state.dart';
import '../core/util.dart';
import '../theme/icons.dart';
import '../theme/tokens.dart';
import '../widgets/common.dart';
import 'about.dart';
import 'ask.dart';
import 'assistants.dart';
import 'catalog.dart';
import 'code_search.dart';
import 'concepts.dart';
import 'dataset.dart';
import 'history.dart';
import 'investigate.dart';
import 'repository.dart';
import 'scenarios.dart';
import 'settings.dart';

class HubShell extends StatefulWidget {
  const HubShell({super.key});
  @override
  State<HubShell> createState() => _HubShellState();
}

class _HubShellState extends State<HubShell> {
  @override
  void initState() {
    super.initState();
    final app = context.read<AppState>();
    app.api.onNeedToken = _askForToken;
    WidgetsBinding.instance.addPostFrameCallback((_) => app.refresh());
  }

  /// The web page's window.prompt for the access code (HUB_ACCESS_TOKEN on the server).
  Future<String?> _askForToken(bool rejected) async {
    final controller = TextEditingController();
    final c = context.hub;
    final result = await showDialog<String>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: Text('Access code', style: HubFonts.display(size: 18, color: c.text)),
        content: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text(
              rejected
                  ? 'The saved access code was not accepted. Type the current access code for this hub:'
                  : 'This hub is protected by an access code. Type the code you were given (it is kept in the phone\'s secure storage):',
              style: HubFonts.sans(size: 14, color: c.text2, height: 1.45)),
          const SizedBox(height: 12),
          TextField(
            controller: controller,
            autofocus: true,
            obscureText: true,
            autocorrect: false,
            enableSuggestions: false,
            style: HubFonts.mono(size: 14, color: c.text),
            decoration: InputDecoration(
              hintText: 'access code',
              border: OutlineInputBorder(borderRadius: BorderRadius.circular(10)),
              contentPadding: const EdgeInsets.all(12),
            ),
            onSubmitted: (v) => Navigator.pop(ctx, v),
          ),
        ]),
        actions: [
          TextButton(onPressed: () => Navigator.pop(ctx), child: const Text('Cancel')),
          FilledButton(onPressed: () => Navigator.pop(ctx, controller.text), child: const Text('Save')),
        ],
      ),
    );
    return result;
  }

  Widget _screen(HubTab tab) => switch (tab) {
        HubTab.ask => const AskScreen(),
        HubTab.investigate => const InvestigateScreen(),
        HubTab.scenarios => const ScenariosScreen(),
        HubTab.codeSearch => const CodeSearchScreen(),
        HubTab.catalog => const CatalogScreen(),
        HubTab.concepts => const ConceptsScreen(),
        HubTab.dataset => const DatasetScreen(),
        HubTab.history => const HistoryScreen(),
        HubTab.repository => const RepositoryScreen(),
        HubTab.assistants => const AssistantsScreen(),
        HubTab.about => const AboutScreen(),
        HubTab.settings => const SettingsScreen(),
      };

  @override
  Widget build(BuildContext context) {
    final app = context.watch<AppState>();
    final c = context.hub;
    return Scaffold(
      appBar: AppBar(
        titleSpacing: 4,
        title: Row(children: [
          Icon(ph(app.tab.icon), size: 20, color: c.accent),
          const SizedBox(width: 8),
          Flexible(child: Text(app.tab.label, overflow: TextOverflow.ellipsis)),
        ]),
        actions: [
          if (app.loadingStats) const Padding(padding: EdgeInsets.only(right: 16), child: TypingDots()),
        ],
      ),
      drawer: const HubDrawer(),
      body: HubBackground(
        child: SafeArea(
          top: false,
          // Visited tabs stay alive (state kept) but hidden ones are offstage and do not animate
          child: Stack(fit: StackFit.expand, children: [
            for (final t in HubTab.values)
              if (app.visited.contains(t))
                Offstage(
                  offstage: app.tab != t,
                  child: TickerMode(
                    enabled: app.tab == t,
                    child: KeyedSubtree(key: ValueKey('${t.name}-${app.repoGeneration}'), child: _screen(t)),
                  ),
                ),
          ]),
        ),
      ),
    );
  }
}

class HubDrawer extends StatelessWidget {
  const HubDrawer({super.key});

  @override
  Widget build(BuildContext context) {
    final app = context.watch<AppState>();
    final settings = context.watch<Settings>();
    final c = context.hub;
    final repos = app.pickerOff ? const <Map<String, dynamic>>[] : app.pickerRepos;
    final about = app.aboutOrFallback;
    final repoUrl = safeUrl(app.currentRepoInfo?['url'] ?? ushahidiRepoUrl);
    Widget tile(HubTab t, {Widget? tag}) {
      if (app.isHidden(t)) return const SizedBox.shrink();
      final active = app.tab == t;
      return Padding(
        padding: const EdgeInsets.symmetric(vertical: 1.5),
        child: InkWell(
          borderRadius: BorderRadius.circular(11),
          onTap: () {
            app.go(t);
            Navigator.of(context).maybePop();
          },
          child: Container(
            padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 7),
            decoration: BoxDecoration(
              color: active ? tint(c.accent, 10) : null,
              borderRadius: BorderRadius.circular(11),
              border: Border.all(color: active ? tint(c.accent, 30) : Colors.transparent),
            ),
            child: Row(children: [
              Container(
                width: 30,
                height: 30,
                decoration: BoxDecoration(
                  color: active ? c.accent : c.surf2,
                  borderRadius: BorderRadius.circular(9),
                  boxShadow: active ? [BoxShadow(color: tint(c.accent, 40), blurRadius: 12, offset: const Offset(0, 4))] : null,
                ),
                child: Icon(ph(t.icon), size: 17, color: active ? c.accentInk : c.text2),
              ),
              const SizedBox(width: 11),
              Expanded(child: Text(t.label, style: HubFonts.sans(size: 15, weight: FontWeight.w500, color: active ? c.text : c.text2))),
              ?tag,
            ]),
          ),
        ),
      );
    }

    Widget label(String text) => Padding(
          padding: const EdgeInsets.fromLTRB(12, 16, 12, 6),
          child: Text(text.toUpperCase(), style: HubFonts.sans(size: 10.5, weight: FontWeight.w700, color: c.text3).copyWith(letterSpacing: 1.4)),
        );

    return Drawer(
      width: 296,
      child: SafeArea(
        child: Column(children: [
          Expanded(
            child: ListView(padding: const EdgeInsets.fromLTRB(14, 16, 14, 8), children: [
              InkWell(
                onTap: () {
                  app.go(HubTab.ask);
                  Navigator.of(context).maybePop();
                },
                child: Row(children: [
                  Container(
                    width: 40,
                    height: 40,
                    decoration: BoxDecoration(
                      gradient: HubColors.brandGradient,
                      borderRadius: BorderRadius.circular(12),
                      boxShadow: const [BoxShadow(color: Color(0x59F59E0B), blurRadius: 22, offset: Offset(0, 8))],
                    ),
                    child: Icon(ph('lifebuoy', fill: true), size: 24, color: const Color(0xFF1A1203)),
                  ),
                  const SizedBox(width: 12),
                  Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                    Text(repos.length > 1 ? 'Disaster Response AI' : 'Ushahidi AI', style: HubFonts.display(size: 17, weight: FontWeight.w800, color: c.text)),
                    Text('Repo Intelligence Hub', style: HubFonts.sans(size: 11.5, color: c.text3)),
                  ]),
                ]),
              ),
              const SizedBox(height: 16),
              Row(children: [
                Icon(ph('books'), size: 13, color: c.text3),
                const SizedBox(width: 5),
                Text('CODE BASE', style: HubFonts.sans(size: 10.5, weight: FontWeight.w700, color: c.text3).copyWith(letterSpacing: 0.5)),
              ]),
              const SizedBox(height: 6),
              if (app.reposMissing)
                const Muted('This server\'s API does not list code bases (an older version): the app uses its default code base.', size: 12)
              else if (repos.isEmpty)
                Muted(app.repos == null ? 'Loading…' : str(app.statsRepos[app.defaultRepo] is Map ? mp(app.statsRepos[app.defaultRepo])['label'] : '', app.defaultRepo), size: 13)
              else
                HubSelect<String>(
                  expand: true,
                  value: app.selectedRepo,
                  tooltip: 'Code base to work on',
                  items: [for (final r in repos) (str(r['name']), str(r['label'], str(r['name'])))],
                  onChanged: (v) {
                    if (v != app.selectedRepo) {
                      context.read<ChatController>().newChat();
                      app.pickRepo(v);
                    }
                  },
                ),
              label('Workspace'),
              tile(HubTab.ask),
              tile(HubTab.investigate, tag: const Tag('agents', tone: TagTone.violet)),
              tile(HubTab.scenarios),
              tile(HubTab.codeSearch, tag: const Tag('instant', tone: TagTone.teal)),
              tile(HubTab.catalog, tag: Tag(app.catalogCount == null ? '–' : fmtNum(app.catalogCount))),
              tile(HubTab.concepts),
              tile(HubTab.dataset),
              tile(HubTab.history, tag: Tag('${context.watch<HistoryStore>().count}')),
              label('Project'),
              tile(HubTab.repository),
              tile(HubTab.assistants, tag: const Tag('mcp', tone: TagTone.amber)),
              tile(HubTab.about),
              label('App'),
              tile(HubTab.settings),
            ]),
          ),
          Padding(
            padding: const EdgeInsets.fromLTRB(14, 6, 14, 12),
            child: Row(children: [
              Expanded(
                child: OutlineBtn(
                  icon: c.dark ? 'sun' : 'moon',
                  label: c.dark ? 'Light' : 'Dark',
                  tooltip: 'Switch between dark and light theme',
                  onTap: () => settings.setTheme(c.dark ? 'light' : 'dark'),
                ),
              ),
              const SizedBox(width: 8),
              Expanded(child: LinkBtn(icon: 'github-logo', label: str(about['short'], 'Ushahidi'), url: repoUrl, tooltip: 'The code base on GitHub')),
            ]),
          ),
        ]),
      ),
    );
  }
}
