// Ask (POST /api/ask): hero, sample cards, chat with follow-up history, model
// picker and the rich answer (renderRichAnswer in script.js). The AI endpoint is
// called only when the user taps Send, a sample card or a Test Dataset question.
import 'dart:async';

import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../core/state.dart';
import '../core/util.dart';
import '../theme/icons.dart';
import '../theme/tokens.dart';
import '../widgets/common.dart';
import '../widgets/evidence.dart';
import '../widgets/rich.dart';

const _placeholders = [
  'Ask anything about the indexed code…',
  'Where is an incoming SMS report parsed?',
  'How does the V5 posts API check permissions?',
  'What does the UpdateUsecase do?',
  'Which data source plugins exist?',
];

class AskScreen extends StatefulWidget {
  const AskScreen({super.key});
  @override
  State<AskScreen> createState() => _AskScreenState();
}

class _AskScreenState extends State<AskScreen> {
  final _scroll = ScrollController();
  final _focus = FocusNode();
  Timer? _rotate;
  int _placeholder = 0;
  int _seen = 0;
  bool _showQuestions = false;   // sample questions folded under the search bar until asked for

  @override
  void initState() {
    super.initState();
    _rotate = Timer.periodic(const Duration(milliseconds: 3500), (_) {
      final chat = context.read<ChatController>();
      if (_focus.hasFocus || chat.input.text.isNotEmpty || chat.entries.isNotEmpty) return;
      setState(() => _placeholder++);
    });
  }

  @override
  void dispose() {
    _rotate?.cancel();
    _scroll.dispose();
    _focus.dispose();
    super.dispose();
  }

  List<String> _examples(AppState app) {
    final list = strs(app.aboutOrFallback['search_examples']);
    return list.isEmpty || app.about.isEmpty ? _placeholders : ['Ask anything about the indexed code…', ...list];
  }

  void _scrollToEnd() {
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (_scroll.hasClients) _scroll.animateTo(_scroll.position.maxScrollExtent, duration: const Duration(milliseconds: 300), curve: Curves.easeOut);
    });
  }

  @override
  Widget build(BuildContext context) {
    final app = context.watch<AppState>();
    final chat = context.watch<ChatController>();
    final c = context.hub;
    if (chat.entries.length != _seen) {
      _seen = chat.entries.length;
      _scrollToEnd();
    }
    final examples = _examples(app);
    final hint = chat.entries.isNotEmpty
        ? 'Ask a follow-up… ("where is it validated?" works: the last turns are sent along)'
        : examples[_placeholder % examples.length];
    final composer = _Composer(focus: _focus, hint: hint);

    if (chat.entries.isEmpty) {
      final about = app.aboutOrFallback;
      final cards = maps(about['sample_questions']);
      // Tagline and search bar sit in the middle of the screen; the sample questions fold into a
      // small "Try a sample question" toggle under the search bar instead of filling the page.
      return LayoutBuilder(
        builder: (context, box) => SingleChildScrollView(
          padding: const EdgeInsets.fromLTRB(16, 18, 16, 32),
          child: ConstrainedBox(
            constraints: BoxConstraints(minHeight: box.maxHeight - 50),
            child: Column(mainAxisAlignment: MainAxisAlignment.center, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        Text.rich(
          TextSpan(children: [
            const TextSpan(text: 'Understand '),
            WidgetSpan(
              alignment: PlaceholderAlignment.baseline,
              baseline: TextBaseline.alphabetic,
              child: ShaderMask(
                shaderCallback: (r) => HubColors.headlineGradient.createShader(r),
                child: Text(str(about['short'], str(app.currentRepoInfo?['label'], 'Ushahidi')),
                    style: HubFonts.display(size: 35, weight: FontWeight.w800, color: Colors.white, height: 1.06)),
              ),
            ),
            const TextSpan(text: '\nin seconds, not days.'),
          ]),
          textAlign: TextAlign.center,
          style: HubFonts.display(size: 35, weight: FontWeight.w800, color: c.text, height: 1.12).copyWith(letterSpacing: -1),
        ),
        const SizedBox(height: 22),
        composer,
        if (app.stats == null && app.statsError != null) ...[
          const SizedBox(height: 14),
          ErrorCard(
            title: 'Cannot reach the hub',
            message: '${app.statsError}\n\nServer: ${app.settings.serverUrl}',
            action: Wrap(spacing: 8, children: [
              OutlineBtn(icon: 'gear-six', label: 'Settings', onTap: () => app.go(HubTab.settings)),
              OutlineBtn(icon: 'arrow-clockwise', label: 'Retry', onTap: app.refresh),
            ]),
          ),
        ],
        if (cards.isNotEmpty) ...[
          const SizedBox(height: 18),
          Center(
            child: _QuestionsToggle(
              count: cards.length,
              open: _showQuestions,
              onTap: () => setState(() => _showQuestions = !_showQuestions),
            ),
          ),
          AnimatedSize(
            duration: const Duration(milliseconds: 220),
            curve: Curves.easeOut,
            alignment: Alignment.topCenter,
            child: _showQuestions
                ? Padding(
                    padding: const EdgeInsets.only(top: 12),
                    child: Column(children: [
                      for (final q in cards) Padding(padding: const EdgeInsets.only(bottom: 8), child: _QCard(q)),
                    ]),
                  )
                : const SizedBox(width: double.infinity),
          ),
        ],
            ]),
          ),
        ),
      );
    }

    return Column(children: [
      Padding(
        padding: const EdgeInsets.fromLTRB(16, 4, 12, 4),
        child: Row(children: [
          Icon(ph('chat-circle-dots'), size: 19, color: c.accent),
          const SizedBox(width: 7),
          Text('Ask', style: HubFonts.display(size: 17, weight: FontWeight.w700, color: c.text)),
          const Spacer(),
          OutlineBtn(icon: 'plus', label: 'New chat', tooltip: 'Start a fresh conversation (history is kept)', onTap: chat.newChat),
        ]),
      ),
      Expanded(
        child: ListView.builder(
          controller: _scroll,
          padding: const EdgeInsets.fromLTRB(12, 6, 12, 16),
          itemCount: chat.entries.length,
          itemBuilder: (_, i) => _EntryView(entry: chat.entries[i]),
        ),
      ),
      Padding(
        padding: const EdgeInsets.fromLTRB(12, 4, 12, 10),
        child: Column(children: [
          composer,
          const SizedBox(height: 6),
          Muted('Follow-ups carry the last ${chat.turns.length.clamp(0, ChatController.historyTurns)} turn${chat.turns.length == 1 ? '' : 's'} of this chat', size: 11.5),
        ]),
      ),
    ]);
  }
}

class _Composer extends StatelessWidget {
  const _Composer({required this.focus, required this.hint});
  final FocusNode focus;
  final String hint;

  @override
  Widget build(BuildContext context) {
    final app = context.watch<AppState>();
    final chat = context.watch<ChatController>();
    final settings = context.watch<Settings>();
    final models = app.models;
    return HubSearchBox(
      controller: chat.input,
      focusNode: focus,
      hint: hint,
      icon: 'sparkle',
      maxLength: 1000,
      onSubmit: (_) => chat.ask(),
      wrapTrailing: true,
      trailing: [
        Expanded(
          child: HubSelect<String>(
            expand: true,
            value: app.currentModel,
            tooltip: 'LLM that reranks the evidence and writes the answer (blank = server default); the local model writes a short answer without reranking',
            items: [
              ('', 'default · ${shortModel(app.defaultModel.isEmpty ? 'model' : app.defaultModel)}'),
              for (final m in models) (m, shortModel(m)),
            ],
            onChanged: settings.setModel,
          ),
        ),
        SendButton(icon: 'arrow-up', tooltip: 'Ask', busy: chat.busy, onTap: chat.ask),
      ],
    );
  }
}

/// The pill under the search bar that opens and closes the sample questions.
class _QuestionsToggle extends StatelessWidget {
  const _QuestionsToggle({required this.count, required this.open, required this.onTap});
  final int count;
  final bool open;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    return InkWell(
      borderRadius: BorderRadius.circular(20),
      onTap: onTap,
      child: Container(
        padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 8),
        decoration: BoxDecoration(color: c.panel, borderRadius: BorderRadius.circular(20), border: Border.all(color: c.line)),
        child: Row(mainAxisSize: MainAxisSize.min, children: [
          Icon(ph('lightbulb'), size: 15, color: c.accent),
          const SizedBox(width: 7),
          Flexible(
            child: Text('Try a sample question ($count)', overflow: TextOverflow.ellipsis,
                style: HubFonts.sans(size: 13, weight: FontWeight.w500, color: c.text2)),
          ),
          const SizedBox(width: 6),
          AnimatedRotation(
            turns: open ? 0.5 : 0,
            duration: const Duration(milliseconds: 200),
            child: Icon(ph('caret-down'), size: 14, color: c.text3),
          ),
        ]),
      ),
    );
  }
}

/// `.qcard`: a sample question; a tap asks it (as on the web).
class _QCard extends StatelessWidget {
  const _QCard(this.q);
  final Map<String, dynamic> q;

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    final color = switch (str(q['color'])) {
      'teal' => c.teal,
      'violet' => c.violet,
      'blue' => c.blue,
      'green' => c.green,
      'pink' => c.pink,
      _ => c.accent,
    };
    return InkWell(
      borderRadius: BorderRadius.circular(11),
      onTap: () => context.read<ChatController>().fill(str(q['question']), send: true),
      child: Container(
        padding: const EdgeInsets.fromLTRB(12, 9, 10, 9),
        decoration: BoxDecoration(color: c.panel, borderRadius: BorderRadius.circular(11), border: Border.all(color: c.line)),
        child: Row(children: [
          Container(
            width: 28,
            height: 28,
            decoration: BoxDecoration(color: tint(color, 14), borderRadius: BorderRadius.circular(8)),
            child: Icon(ph(str(q['icon'], 'chat-circle-dots')), size: 15, color: color),
          ),
          const SizedBox(width: 10),
          Expanded(
            child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Text(str(q['category']).toUpperCase(), style: HubFonts.sans(size: 9.5, weight: FontWeight.w700, color: c.text3).copyWith(letterSpacing: 0.8)),
              const SizedBox(height: 2),
              Text(str(q['short'], str(q['question'])), style: HubFonts.sans(size: 13.5, weight: FontWeight.w500, color: c.text, height: 1.3)),
            ]),
          ),
          Icon(ph('arrow-up-right'), size: 16, color: c.text3),
        ]),
      ),
    );
  }
}

class _EntryView extends StatelessWidget {
  const _EntryView({required this.entry});
  final ChatEntry entry;

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    return Padding(
      padding: const EdgeInsets.only(bottom: 16),
      child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        Align(
          alignment: Alignment.centerRight,
          child: Container(
            margin: const EdgeInsets.only(left: 40, bottom: 12),
            padding: const EdgeInsets.symmetric(horizontal: 15, vertical: 11),
            decoration: BoxDecoration(
              color: tint(c.accent, 14),
              border: Border.all(color: tint(c.accent, 32)),
              borderRadius: const BorderRadius.only(topLeft: Radius.circular(18), topRight: Radius.circular(18), bottomLeft: Radius.circular(18), bottomRight: Radius.circular(6)),
            ),
            child: SelectableText(entry.question, style: HubFonts.sans(size: 15, weight: FontWeight.w500, color: c.text)),
          ),
        ),
        Container(
          padding: const EdgeInsets.fromLTRB(12, 12, 12, 12),
          decoration: BoxDecoration(
            color: c.panel,
            borderRadius: BorderRadius.circular(16),
            border: Border.all(color: c.line),
            boxShadow: const [BoxShadow(color: Color(0x22000000), blurRadius: 24, offset: Offset(0, 8))],
          ),
          child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
            Container(
              width: 28,
              height: 28,
              alignment: Alignment.center,
              decoration: BoxDecoration(gradient: HubColors.brandGradient, borderRadius: BorderRadius.circular(8)),
              child: Icon(ph('robot'), size: 16, color: const Color(0xFF1A1203)),
            ),
            const SizedBox(height: 10),
            if (entry.loading)
              _Pipeline(onCancel: () => entry.cancel.cancel())
            else if (entry.error != null)
              ErrorCard(message: entry.error!)
            else
              AnswerView(entry: entry),
          ]),
        ),
      ]),
    );
  }
}

/// The three pipeline steps shown while an answer is produced (PROGRESS_STEPS), with Cancel.
class _Pipeline extends StatefulWidget {
  const _Pipeline({required this.onCancel});
  final VoidCallback onCancel;
  @override
  State<_Pipeline> createState() => _PipelineState();
}

class _PipelineState extends State<_Pipeline> {
  int _step = 0;
  final _timers = <Timer>[];

  @override
  void initState() {
    super.initState();
    _timers.add(Timer(const Duration(milliseconds: 1200), () => setState(() => _step = 1)));
    _timers.add(Timer(const Duration(milliseconds: 4500), () => setState(() => _step = 2)));
  }

  @override
  void dispose() {
    for (final t in _timers) {
      t.cancel();
    }
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    final app = context.read<AppState>();
    final steps = [
      ('Searching the index', 'magnifying-glass'),
      ('Reranking the top ${app.rerankTopK} with the LLM', 'sort-ascending'),
      ('Writing the answer and drawing the diagram', 'brain'),
    ];
    return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      for (var i = 0; i < steps.length; i++)
        Opacity(
          opacity: i == _step ? 1 : (i < _step ? 0.9 : 0.55),
          child: Padding(
            padding: const EdgeInsets.only(bottom: 8),
            child: Row(children: [
              Container(
                width: 26,
                height: 26,
                decoration: BoxDecoration(
                  color: i < _step ? tint(c.green, 18) : (i == _step ? tint(c.accent, 18) : c.surf2),
                  borderRadius: BorderRadius.circular(8),
                ),
                child: Icon(ph(i < _step ? 'check' : steps[i].$2), size: 15, color: i < _step ? c.green : (i == _step ? c.accent : c.text3)),
              ),
              const SizedBox(width: 9),
              Flexible(child: Text(steps[i].$1, style: HubFonts.sans(size: 13.5, color: i == _step ? c.text : c.text2))),
              if (i == _step) ...[const SizedBox(width: 8), const TypingDots()],
            ]),
          ),
        ),
      Muted('AI answers take 10–60 s.', size: 12),
      const SizedBox(height: 8),
      OutlineBtn(icon: 'x', label: 'Cancel', onTap: widget.onCancel),
    ]);
  }
}

const _intentIcons = {'permission': 'shield-check', 'api': 'plugs-connected', 'flow': 'flow-arrow', 'locate': 'map-pin', 'explain': 'lightbulb'};
const _intentEffects = {
  'permission': 'Policy, authorizer and role classes got a small ranking bonus, and the answer focuses on who may do what and where it is checked.',
  'api': 'Route files and controllers got a small ranking bonus, and the answer leads with endpoint → controller → method.',
  'flow': 'The answer is written as numbered steps in the order they happen.',
  'locate': 'The answer leads with the exact files, classes and methods.',
  'explain': 'The answer explains how it works, from the purpose to the details.',
};

/// The question-type chip (intentChipHtml); also used by Investigate.
Widget? intentChip(Object? intentData) {
  final intent = mp(intentData);
  final name = str(intent['intent']);
  if (name.isEmpty) return null;
  final why = str(intent['matched']).isNotEmpty ? 'Detected from “${str(intent['matched'])}”. ' : 'No specific type matched, so it is treated as an explanation. ';
  return MetaChip(
    icon: _intentIcons[name] ?? 'question',
    label: str(intent['label'], name),
    tone: ChipTone.intent,
    mono: false,
    tooltip: 'Question type: ${str(intent['label'])} (${str(intent['description'])}). $why${_intentEffects[name] ?? ''}',
  );
}

Widget? evidenceChip(Object? evidenceData) {
  final e = mp(evidenceData);
  final level = str(e['level']);
  if (level.isEmpty) return null;
  final (tone, icon) = switch (level) {
    'strong' => (ChipTone.ok, 'seal-check'),
    'weak' => (ChipTone.warn, 'warning'),
    'insufficient' => (ChipTone.bad, 'prohibit'),
    _ => (ChipTone.normal, 'gauge'),
  };
  return MetaChip(
    icon: icon,
    label: str(e['label'], level),
    tone: tone,
    mono: false,
    tooltip: '${str(e['label'])}: ${strs(e['reasons']).join('; ')}.\nThe level comes from how well the best retrieved code matches (thresholds calibrated on answerable and unanswerable questions) and, for an answer, from its citations.',
  );
}

class AnswerView extends StatefulWidget {
  const AnswerView({super.key, required this.entry});
  final ChatEntry entry;
  @override
  State<AnswerView> createState() => _AnswerViewState();
}

class _AnswerViewState extends State<AnswerView> {
  late final Map<String, dynamic> d = widget.entry.data ?? {};
  late final List<Map<String, dynamic>> sources = maps(d['sources']);
  late final List<GlobalKey<SourceItemCardState>> keys = List.generate(sources.length, (_) => GlobalKey<SourceItemCardState>());
  late bool sourcesOpen = str(mp(d['answer'])['simple']).isEmpty;

  void _cite(int n) {
    if (n < 1 || n > sources.length) {
      toast(context, 'SOURCE $n is not among the shown evidence', icon: 'warning');
      return;
    }
    setState(() => sourcesOpen = true);
    WidgetsBinding.instance.addPostFrameCallback((_) {
      keys[n - 1].currentState?.reveal();
      if (sources[n - 1]['in_prompt'] != true) {
        toast(context, 'SOURCE $n was not in the model\'s prompt: the citation cannot point at code it read', icon: 'warning');
      }
    });
  }

  ({ChipTone tone, String icon, String label, String tip})? _citation(Map<String, dynamic> citations, int inPrompt) {
    if (citations.isEmpty) return null;
    final cited = lst(citations['cited']).map(str).toList();
    final invalid = lst(citations['invalid']).map(str).toList();
    final files = strs(citations['cited_files']).join('\n');
    final uncited = lst(citations['uncited_sources']).map(str).toList();
    if (invalid.isNotEmpty) {
      return (
        tone: ChipTone.bad,
        icon: 'seal-warning',
        label: 'invalid citation${invalid.length > 1 ? 's' : ''}: SOURCE ${invalid.join(', ')}',
        tip: 'The answer cites SOURCE ${invalid.join(', ')}, but only ${inPrompt == 0 ? 3 : inPrompt} sources were given to the model. Treat those claims as unverified.'
      );
    }
    if (cited.isEmpty) {
      return (tone: ChipTone.warn, icon: 'question', label: 'no citations', tip: 'The answer cites none of the retrieved sources, so nothing in it is traceable to the code shown below.');
    }
    if (boolOf(citations['grounded']) && uncited.isEmpty) {
      return (tone: ChipTone.ok, icon: 'seal-check', label: 'grounded · all ${cited.length} sources cited', tip: 'Every source given to the model is cited:\n$files');
    }
    return (tone: ChipTone.ok, icon: 'seal-check', label: 'grounded · SOURCE ${cited.join(', ')}', tip: 'Valid citations to:\n$files\nNot cited: SOURCE ${uncited.join(', ')}');
  }

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    final app = context.watch<AppState>();
    final chat = context.read<ChatController>();
    final entry = widget.entry;
    final answer = mp(d['answer']);
    final t = mp(d['timings']);
    final inPrompt = sources.where((s) => s['in_prompt'] == true).length;
    final simple = str(answer['simple']);
    final technical = str(answer['technical']);
    final general = boolOf(d['general']);
    final provider = str(d['llm_provider']);
    final cite = _citation(mp(answer['citations']), inPrompt);
    final reranked = sources.any((s) => boolOf(mp(s['why'])['reranked_by_llm']));

    final chips = <Widget>[
      ?intentChip(d['intent']),
      ?evidenceChip(d['evidence']),
      if (general)
        const MetaChip(icon: 'globe', label: 'general knowledge', tone: ChipTone.warn, tooltip: 'Nothing in the indexed code matched the question, so the model answered from its general knowledge; nothing in this answer is verified against the repository'),
      MetaChip(icon: 'timer', label: fmtMs(t['total_ms'] ?? entry.clientMs), tone: ChipTone.strong),
      if (t['retrieval_ms'] != null) MetaChip(icon: 'magnifying-glass', label: 'search ${fmtMs(t['retrieval_ms'])}', tooltip: 'vector + hybrid search'),
      if (boolOf(d['llm_used'])) ...[
        reranked
            ? MetaChip(icon: 'sort-ascending', label: 'rerank ${fmtMs(t['rerank_ms'])}', tooltip: 'LLM reranking of the top ${app.rerankTopK} hybrid candidates')
            : const MetaChip(icon: 'sort-ascending', label: 'no reranking', tone: ChipTone.muted, tooltip: 'The LLM reranker did not run (the local model never reranks; a Groq rerank is skipped when every key failed): the evidence is in hybrid-score order'),
        MetaChip(icon: 'brain', label: 'answer ${fmtMs(t['generation_ms'])}', tooltip: 'LLM answer generation'),
      ],
      MetaChip(icon: 'files', label: '${sources.length} sources'),
      if (str(d['llm_model']).isNotEmpty) MetaChip(icon: 'robot', label: str(d['llm_model']).split('/').last, tooltip: 'Model that wrote this answer (${str(d['llm_model'])})'),
      if (str(d['prompt_version']).isNotEmpty) MetaChip(icon: 'scroll', label: str(d['prompt_version']), tooltip: 'Prompt template version'),
      if (provider.startsWith('ollama'))
        MetaChip(icon: 'cpu', label: 'local ${provider.split(':').skip(1).join(':')}', tone: ChipTone.strong, tooltip: 'Answered by the local model on the server\'s CPU (the note below says why)')
      else if (provider.startsWith('groq#'))
        MetaChip(icon: 'key', label: 'key ${provider.substring(5)}', tooltip: 'Which Groq key answered'),
      if (cite != null) MetaChip(icon: cite.icon, label: cite.label, tone: cite.tone, tooltip: cite.tip, mono: false),
      if (boolOf(d['cached']))
        MetaChip(icon: 'lightning', label: 'cached', tooltip: 'Served from the answer cache: this question was answered at ${str(d['cached_at'])} (UTC). No new LLM call and no tokens; the times shown are from that first answer.'),
      if (simple.isNotEmpty) OutlineBtn(icon: 'copy', label: 'Copy', tooltip: 'Copy the answer as text', onTap: () => copyText(context, [simple, technical].where((x) => x.isNotEmpty).join('\n\n'))),
      if (simple.isNotEmpty || boolOf(d['abstained']))
        entry.feedback != null
            ? Row(mainAxisSize: MainAxisSize.min, children: [
                Icon(ph('check'), size: 13, color: c.text3),
                const SizedBox(width: 4),
                Muted('Thanks, recorded (${entry.feedback == 'up' ? 'helpful' : 'not helpful'})', size: 12.5),
              ])
            : Tooltip(
                message: 'Was this helpful? Ratings are recorded on the server',
                child: Row(mainAxisSize: MainAxisSize.min, children: [
                  OutlineBtn(icon: 'thumbs-up', label: '', tooltip: 'Helpful', onTap: entry.feedbackBusy ? null : () => _feedback(chat, 'up')),
                  const SizedBox(width: 4),
                  OutlineBtn(icon: 'thumbs-down', label: '', tooltip: 'Not helpful', onTap: entry.feedbackBusy ? null : () => _feedback(chat, 'down')),
                ]),
              ),
    ];

    final warning = str(d['warning']);
    Widget? note;
    if (general) {
      note = InfoCard(accent: c.accent, icon: 'globe', title: 'General answer · not from the code', child: Text(warning, style: HubFonts.sans(size: 13.5, color: c.text2, height: 1.5)));
    } else if (boolOf(d['out_of_scope'])) {
      note = WarningCard(title: 'Out of scope', icon: 'prohibit', child: Text(warning, style: HubFonts.sans(size: 14, color: c.text, height: 1.5)));
    } else if (boolOf(d['abstained'])) {
      note = WarningCard(
        title: 'Not enough evidence',
        icon: 'prohibit',
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text(warning, style: HubFonts.sans(size: 14, color: c.text, height: 1.5)),
          const SizedBox(height: 8),
          for (final tip in const [
            'Name the feature, class or file you mean (for example PostController or data sources).',
            'Check that the question is about the indexed code base.',
            'Use Code Search to browse the closest matches instantly.',
          ])
            Text('• $tip', style: HubFonts.sans(size: 13.5, color: c.text2, height: 1.55)),
        ]),
      );
    } else if (warning.isNotEmpty) {
      note = WarningCard(title: boolOf(d['llm_used']) ? 'Note' : 'Search results only', child: Text(warning, style: HubFonts.sans(size: 14, color: c.text, height: 1.5)));
    }

    final diagram = [str(answer['diagram_code']), str(answer['fallback_diagram_code'])].where((x) => x.trim().isNotEmpty).toList();
    final gap = const SizedBox(height: 12);
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      Wrap(spacing: 6, runSpacing: 6, crossAxisAlignment: WrapCrossAlignment.center, children: chips),
      const SizedBox(height: 12),
      if (str(d['retrieval_context']).isNotEmpty) ...[
        Tooltip(
          message: 'A short follow-up embeds badly alone, so the previous question was added to the search embedding only; identifier matching, reranking and the answer used your exact question',
          child: Container(
            padding: const EdgeInsets.symmetric(horizontal: 11, vertical: 8),
            decoration: BoxDecoration(color: c.surf, borderRadius: BorderRadius.circular(10), border: Border.all(color: c.line2)),
            child: Text.rich(TextSpan(children: [
              WidgetSpan(child: Padding(padding: const EdgeInsets.only(right: 5), child: Icon(ph('arrows-merge'), size: 14, color: c.teal))),
              TextSpan(text: 'Follow-up: the previous question was added to the search (embedding only): ', style: HubFonts.sans(size: 12.5, color: c.text2)),
              TextSpan(text: str(d['retrieval_context']), style: HubFonts.mono(size: 12, color: c.text)),
            ])),
          ),
        ),
        gap,
      ],
      if (note != null) ...[note, gap],
      if (maps(d['endpoints']).isNotEmpty) ...[EndpointsCard(endpoints: maps(d['endpoints'])), gap],
      if (simple.isNotEmpty) ...[
        InfoCard(accent: c.blue, icon: general ? 'globe' : 'info', title: general ? 'Answer (general knowledge)' : 'AI Summary', child: HubMarkdown(simple, onCite: _cite)),
        gap,
      ],
      if (technical.isNotEmpty) ...[
        InfoCard(accent: c.violet, icon: 'code', title: 'Technical Details', child: HubMarkdown(technical, onCite: _cite)),
        gap,
      ],
      if (diagram.isNotEmpty) ...[DiagramCard(candidates: diagram), gap],
      if (sources.isNotEmpty)
        InfoCard(
          accent: c.green,
          icon: 'file-code',
          onHeaderTap: () => setState(() => sourcesOpen = !sourcesOpen),
          titleWidget: Wrap(spacing: 6, runSpacing: 4, crossAxisAlignment: WrapCrossAlignment.center, children: [
            Text(boolOf(d['abstained']) ? 'Closest code (not a confident match)' : 'Repository Evidence', style: HubFonts.sans(size: 14, weight: FontWeight.w600, color: c.green)),
            Tag('${sources.length} retrieved chunks'),
            inPrompt > 0
                ? Tooltip(message: 'SOURCE 1-$inPrompt were in the model\'s prompt; the rest are shown for context', child: Tag('$inPrompt sent to the model'))
                : const Tooltip(message: 'No model read these chunks: search results only', child: Tag('not sent to a model')),
          ]),
          trailing: [AnimatedRotation(turns: sourcesOpen ? 0.5 : 0, duration: const Duration(milliseconds: 250), child: Icon(ph('caret-down'), size: 16, color: c.green))],
          padBody: sourcesOpen,
          child: sourcesOpen
              ? Column(children: [
                  for (var i = 0; i < sources.length; i++)
                    Padding(
                      padding: const EdgeInsets.only(bottom: 8),
                      child: SourceItemCard(key: keys[i], source: sources[i], rank: i + 1, llmContext: sources[i]['in_prompt'] == true),
                    ),
                ])
              : const SizedBox.shrink(),
        ),
    ]);
  }

  Future<void> _feedback(ChatController chat, String rating) async {
    try {
      await chat.sendFeedback(widget.entry, rating);
    } catch (e) {
      if (mounted) toast(context, e.toString(), icon: 'warning');
    }
  }
}
