// Investigate (POST /api/investigate with "incident", "use_ai", "repo"): a crew of
// four AI agents (about 10 AI calls, 1-3 minutes) or, with the switch off, an
// instant rule-based trace without AI. Runs only on a tap. Whether this server
// version has the endpoint is checked with a GET (405 = present, nothing runs).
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
import 'ask.dart' show intentChip;

const crew = [
  ('finder', 'Finder', 'magnifying-glass', 'finds where the data enters'),
  ('tracer', 'Tracer', 'flow-arrow', 'follows the code path'),
  ('checker', 'Checker', 'test-tube', 'checks tests and recent changes'),
  ('writer', 'Writer', 'note-pencil', 'writes the report'),
];

class InvestigateScreen extends StatefulWidget {
  const InvestigateScreen({super.key});
  @override
  State<InvestigateScreen> createState() => _InvestigateScreenState();
}

class _InvestigateScreenState extends State<InvestigateScreen> {
  final _input = TextEditingController();
  bool _useAi = true;
  bool? _available;
  bool _running = false;
  bool _runningAi = true;
  int _crewStep = 0;
  Timer? _ticker;
  CancelToken? _cancel;
  Map<String, dynamic>? _result;
  String? _error;

  @override
  void initState() {
    super.initState();
    _probe();
  }

  @override
  void dispose() {
    _ticker?.cancel();
    _cancel?.cancel();
    _input.dispose();
    super.dispose();
  }

  Future<void> _probe() async {
    try {
      final code = await context.read<AppState>().api.probe('/api/investigate');
      if (mounted) setState(() => _available = code != 404);
    } on ApiException {
      if (mounted) setState(() => _available = true); // unreachable server: the run shows the real error
    }
  }

  Future<void> _run([String? text]) async {
    final incident = (text ?? _input.text).trim();
    if (incident.length < 10 || _running) {
      if (incident.length < 10) toast(context, 'Describe the incident in at least 10 characters', icon: 'warning');
      return;
    }
    FocusScope.of(context).unfocus();
    final app = context.read<AppState>();
    _input.text = incident;
    final useAi = _useAi;
    setState(() {
      _running = true;
      _runningAi = useAi;
      _crewStep = 0;
      _result = null;
      _error = null;
      _cancel = CancelToken();
    });
    // the server runs the agents in sequence without streaming: the stepper advances on a timer (as on the web)
    if (useAi) {
      _ticker = Timer.periodic(const Duration(seconds: 25), (_) {
        if (mounted) setState(() => _crewStep = (_crewStep + 1).clamp(0, crew.length - 1));
      });
    }
    try {
      final body = <String, dynamic>{'incident': incident, 'use_ai': useAi, ...app.repoQuery};
      if (app.currentModel.isNotEmpty) body['model'] = app.currentModel;
      final data = await app.api.post('/api/investigate', body, timeout: useAi ? Timeouts.investigateAi : Timeouts.ai, cancel: _cancel);
      if (mounted) setState(() => _result = data);
    } on ApiException catch (e) {
      if (mounted) setState(() => _error = e.cancelled ? 'Cancelled: the app stopped waiting (the server may still finish the run).' : e.message);
    } finally {
      _ticker?.cancel();
      if (mounted) setState(() => _running = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    final app = context.watch<AppState>();
    final incidents = maps(app.aboutOrFallback['incidents']);
    final children = <Widget>[];
    if (_available == false) {
      children.add(const EmptyState(icon: 'detective', text: 'This server runs an older version of the hub API without Investigate (/api/investigate answered 404). Update the server to use it.'));
    } else {
      children.addAll([
        TextField(
          controller: _input,
          minLines: 3,
          maxLines: 6,
          maxLength: 1500,
          style: HubFonts.sans(size: 15, color: c.text, height: 1.5),
          decoration: InputDecoration(
            hintText: 'e.g. ${incidents.isEmpty ? 'SMS reports from Twilio are arriving with an empty message text' : str(incidents.first['text'])}',
            hintMaxLines: 3,
            filled: true,
            fillColor: c.surf,
            contentPadding: const EdgeInsets.all(14),
            border: OutlineInputBorder(borderRadius: BorderRadius.circular(14), borderSide: BorderSide(color: c.line2)),
            enabledBorder: OutlineInputBorder(borderRadius: BorderRadius.circular(14), borderSide: BorderSide(color: c.line2)),
            focusedBorder: OutlineInputBorder(borderRadius: BorderRadius.circular(14), borderSide: BorderSide(color: c.violet)),
          ),
        ),
        const SizedBox(height: 4),
        // wraps instead of overflowing on narrow screens or with a large text size
        Wrap(alignment: WrapAlignment.spaceBetween, crossAxisAlignment: WrapCrossAlignment.center, spacing: 8, runSpacing: 8, children: [
          HubSwitch(
            label: 'AI agents',
            value: _useAi,
            tooltip: 'On: the four AI agents run (about 10 AI calls, 1-3 minutes). Off: an instant rule-based trace with no AI call.',
            onChanged: (v) => setState(() => _useAi = v),
          ),
          SendButton(icon: 'detective', label: 'Investigate', busy: _running, tooltip: 'Investigate', onTap: () => _run()),
        ]),
        const SizedBox(height: 10),
        Wrap(spacing: 6, runSpacing: 6, children: [
          for (final i in incidents) ChipBtn(label: str(i['label']), onTap: _running ? null : () => _run(str(i['text']))),
        ]),
        const SizedBox(height: 14),
        if (_running) _progress(c),
        if (_error != null) ErrorCard(message: _error!, title: 'Investigation failed'),
        if (_result != null) _report(context, _result!),
      ]);
    }
    return PagePanel(
      title: 'Investigate',
      pill: const Tag('a crew of 4 AI agents · finder, tracer, checker, writer', tone: TagTone.violet, icon: 'detective', big: true),
      subtitle:
          'Describe what is going wrong in plain words. Four AI agents investigate like a team: one finds where the data enters, one follows the code path, one checks tests and recent changes, one writes a short incident report with the files to open first. Without AI agents you get the same evidence as a quick rule-based trace.',
      children: children,
    );
  }

  Widget _progress(HubColors c) {
    if (!_runningAi) {
      return BusyLine('Tracing the incident without AI (search, endpoints, impact, history)…', onCancel: () => _cancel?.cancel());
    }
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      for (var i = 0; i < crew.length; i++)
        Container(
          margin: const EdgeInsets.only(bottom: 6),
          padding: const EdgeInsets.all(10),
          decoration: BoxDecoration(
            color: i == _crewStep ? tint(c.violet, 8) : null,
            borderRadius: BorderRadius.circular(12),
            border: Border.all(color: i == _crewStep ? c.violet : c.line),
          ),
          child: Row(children: [
            Icon(ph(crew[i].$3), size: 18, color: i == _crewStep ? c.violet : c.text3),
            const SizedBox(width: 10),
            Text(crew[i].$2, style: HubFonts.sans(size: 14, weight: FontWeight.w700, color: i == _crewStep ? c.violet : c.text2)),
            const SizedBox(width: 8),
            Expanded(child: Text(crew[i].$4, style: HubFonts.sans(size: 12.5, color: i == _crewStep ? c.text : c.text3))),
            if (i == _crewStep) const TypingDots(),
          ]),
        ),
      const Muted('The agents run one after another on the server; this usually takes one to three minutes.', size: 12.5),
      const SizedBox(height: 8),
      Align(alignment: Alignment.centerLeft, child: OutlineBtn(icon: 'x', label: 'Cancel', onTap: () => _cancel?.cancel())),
      const SizedBox(height: 12),
    ]);
  }

  Widget _report(BuildContext context, Map<String, dynamic> d) {
    final c = context.hub;
    final usage = mp(d['usage']);
    final t = mp(d['timings']);
    final calls = lst(usage['calls']).length;
    final evidence = maps(d['evidence']);
    final steps = maps(d['steps']);
    final gap = const SizedBox(height: 12);
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      Wrap(spacing: 6, runSpacing: 6, children: [
        str(d['mode']) == 'agents'
            ? const MetaChip(icon: 'detective', label: 'AI agents', tone: ChipTone.strong, tooltip: 'Report written by the four AI agents')
            : const MetaChip(icon: 'list-checks', label: 'rule-based trace', tone: ChipTone.muted, tooltip: 'Rule-based trace: search, endpoints, impact and history, no AI call'),
        MetaChip(icon: 'timer', label: fmtMs(t['total_ms'])),
        if (calls > 0) MetaChip(icon: 'coins', label: '$calls AI calls · ${fmtNum(intOr(usage['prompt_tokens']) + intOr(usage['completion_tokens']))} tokens', tooltip: 'Groq calls made by the agents'),
        if (str(d['llm_model']).isNotEmpty) MetaChip(icon: 'robot', label: str(d['llm_model']).split('/').last, tooltip: str(d['llm_model'])),
        if (str(d['prompt_version']).isNotEmpty) MetaChip(icon: 'scroll', label: str(d['prompt_version']), tooltip: 'Prompt version of the crew'),
        ?intentChip(d['intent']),
      ]),
      gap,
      if (str(d['warning']).isNotEmpty) ...[WarningCard(title: 'Note', child: Text(str(d['warning']), style: HubFonts.sans(size: 14, color: c.text, height: 1.5))), gap],
      InfoCard(
        accent: c.blue,
        icon: 'clipboard-text',
        title: 'Incident report',
        trailing: [OutlineBtn(icon: 'copy', label: 'Copy', onTap: () => copyText(context, str(d['report'])))],
        child: HubMarkdown(str(d['report'])),
      ),
      if (maps(d['endpoints']).isNotEmpty) ...[gap, EndpointsCard(endpoints: maps(d['endpoints']))],
      if (evidence.isNotEmpty) ...[
        gap,
        InfoCard(
          accent: c.green,
          icon: 'file-code',
          titleWidget: Wrap(spacing: 6, crossAxisAlignment: WrapCrossAlignment.center, children: [
            Text('Evidence the trace found', style: HubFonts.sans(size: 14, weight: FontWeight.w600, color: c.green)),
            Tag('${evidence.length} chunks'),
          ]),
          child: Column(children: [
            for (var i = 0; i < evidence.length; i++) Padding(padding: const EdgeInsets.only(bottom: 8), child: SourceItemCard(source: evidence[i], rank: i + 1, why: false)),
          ]),
        ),
      ],
      if (steps.isNotEmpty) ...[
        gap,
        InfoCard(
          icon: 'users-three',
          title: 'What each agent found',
          child: Column(children: [for (final s in steps) _AgentStep(step: s)]),
        ),
      ],
    ]);
  }
}

class _AgentStep extends StatefulWidget {
  const _AgentStep({required this.step});
  final Map<String, dynamic> step;
  @override
  State<_AgentStep> createState() => _AgentStepState();
}

class _AgentStepState extends State<_AgentStep> {
  bool _open = false;
  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    final s = widget.step;
    final icon = crew.where((x) => x.$1 == str(s['agent'])).map((x) => x.$3).firstOrNull ?? 'user';
    return Container(
      margin: const EdgeInsets.only(bottom: 7),
      padding: const EdgeInsets.symmetric(horizontal: 11, vertical: 8),
      decoration: BoxDecoration(borderRadius: BorderRadius.circular(10), border: Border.all(color: c.line)),
      child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        InkWell(
          onTap: () => setState(() => _open = !_open),
          child: Row(children: [
            Icon(ph(icon), size: 16, color: c.text),
            const SizedBox(width: 7),
            Expanded(child: Text(str(s['role']), style: HubFonts.sans(size: 14, weight: FontWeight.w600, color: c.text))),
            Icon(ph(_open ? 'caret-down' : 'caret-right'), size: 13, color: c.text3),
          ]),
        ),
        if (_open) Padding(padding: const EdgeInsets.only(top: 8), child: HubMarkdown(str(s['output']), size: 13.5)),
      ]),
    );
  }
}
