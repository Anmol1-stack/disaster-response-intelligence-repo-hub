// Settings: server URL (saved on the phone), access code (secure storage, sent
// as X-Hub-Token), optional wake URL with "Wake server" (GET the URL, then poll
// GET /healthz until the database is ready), "Test connection" (GET /healthz +
// GET /api/stats, plus which optional endpoints this server version has).
import 'dart:async';

import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../core/api.dart';
import '../core/state.dart';
import '../core/util.dart';
import '../theme/icons.dart';
import '../theme/tokens.dart';
import '../widgets/common.dart';

class SettingsScreen extends StatefulWidget {
  const SettingsScreen({super.key});
  @override
  State<SettingsScreen> createState() => _SettingsScreenState();
}

class _SettingsScreenState extends State<SettingsScreen> {
  late final Settings s = context.read<Settings>();
  late final _server = TextEditingController(text: s.serverUrl);
  late final _wake = TextEditingController(text: s.wakeUrl);
  final _code = TextEditingController();
  bool _showCode = false;
  String? _serverError;

  bool _testing = false;
  List<(bool?, String)>? _testLines;

  bool _waking = false;
  String? _wakeStatus;
  bool _wakeCancelled = false;

  @override
  void dispose() {
    _wakeCancelled = true;
    _server.dispose();
    _wake.dispose();
    _code.dispose();
    super.dispose();
  }

  Future<bool> _saveServer() async {
    final url = _server.text.trim();
    if (!isAllowedServerUrl(url)) {
      setState(() => _serverError = 'Use an https:// address. Plain http:// is allowed only for a local-network address (192.168.x.x, 10.x.x.x, localhost, *.local) while testing.');
      return false;
    }
    setState(() => _serverError = null);
    if (url.replaceAll(RegExp(r'/+$'), '') != s.serverUrl) {
      await s.setServerUrl(url);
      if (mounted) context.read<AppState>().refresh();
    }
    return true;
  }

  Future<void> _test() async {
    if (!await _saveServer()) return;
    if (!mounted) return;
    final app = context.read<AppState>();
    setState(() {
      _testing = true;
      _testLines = [];
    });
    final lines = <(bool?, String)>[];
    void add(bool? ok, String text) {
      lines.add((ok, text));
      if (mounted) setState(() => _testLines = List.of(lines));
    }

    try {
      final h = await app.api.get('/healthz', askToken: false, timeout: Timeouts.health);
      add(true, 'GET /healthz: ${str(h['status'], '?')}, database_ready = ${h['database_ready']}');
    } on ApiException catch (e) {
      add(false, 'GET /healthz: ${e.message}');
      if (mounted) setState(() => _testing = false);
      return;
    }
    try {
      final st = await app.api.get('/api/stats');
      final models = strs(st['models']);
      add(true, 'GET /api/stats: ${fmtNum(st['chunks'])} chunks, default model ${shortModel(str(st['default_model'], str(st['llm_model'])))}${models.isEmpty ? '' : ' (${models.length} offered)'}');
      add(boolOf(st['llm_configured']), boolOf(st['llm_configured']) ? 'LLM configured (${intOr(st['llm_keys'])} Groq key${intOr(st['llm_keys']) == 1 ? '' : 's'})' : 'No LLM key on the server: search-only answers');
    } on ApiException catch (e) {
      add(false, 'GET /api/stats: ${e.message}');
    }
    Future<void> feature(String label, Future<int> Function() call) async {
      try {
        final code = await call();
        add(code != 404, code == 404 ? '$label: not on this server (older API), the screen shows a note' : '$label: available');
      } on ApiException catch (e) {
        add(e.notFound ? false : null, e.notFound ? '$label: not on this server (older API), the screen shows a note' : '$label: ${e.message}');
      }
    }

    await feature('Code bases (/api/repos)', () => app.api.probe('/api/repos'));
    await feature('Test Dataset (/api/questions)', () => app.api.probe('/api/questions'));
    await feature('Scenarios (/api/scenarios)', () => app.api.probe('/api/scenarios'));
    // a GET to a POST-only route answers 405 (or 401 before routing): it exists and nothing runs
    await feature('Investigate (/api/investigate)', () => app.api.probe('/api/investigate'));
    if (mounted) setState(() => _testing = false);
    await app.refresh();
  }

  Future<void> _wakeServer() async {
    final url = _wake.text.trim();
    if (safeUrl(url).isEmpty) {
      setState(() => _wakeStatus = 'Enter the wake link (https://...) first.');
      return;
    }
    await s.setWakeUrl(url);
    if (!mounted) return;
    final app = context.read<AppState>();
    setState(() {
      _waking = true;
      _wakeCancelled = false;
      _wakeStatus = 'Calling the wake link…';
    });
    try {
      final code = await app.api.getPlain(url);
      if (mounted) setState(() => _wakeStatus = 'Wake link answered HTTP $code. Waiting for the server…');
    } on Exception catch (e) {
      if (mounted) setState(() => _wakeStatus = 'The wake link did not answer ($e). Still checking the server…');
    }
    final started = DateTime.now();
    while (mounted && !_wakeCancelled && DateTime.now().difference(started) < const Duration(minutes: 5)) {
      try {
        final h = await app.api.get('/healthz', askToken: false, timeout: Timeouts.health);
        if (h['database_ready'] == true) {
          if (mounted) setState(() => _wakeStatus = 'The server is awake (after ${DateTime.now().difference(started).inSeconds} s).');
          await app.refresh();
          break;
        }
        if (mounted) setState(() => _wakeStatus = 'Server is up, loading its database… (${DateTime.now().difference(started).inSeconds} s)');
      } on ApiException {
        if (mounted) setState(() => _wakeStatus = 'Starting… (${DateTime.now().difference(started).inSeconds} s; usually about two minutes)');
      }
      await Future.delayed(const Duration(seconds: 5));
    }
    if (mounted) {
      setState(() {
        _waking = false;
        if (_wakeCancelled) _wakeStatus = 'Stopped waiting.';
      });
    }
  }

  InputDecoration _decoration(HubColors c, String hint, {Widget? suffix, String? error}) => InputDecoration(
        hintText: hint,
        errorText: error,
        errorMaxLines: 4,
        suffixIcon: suffix,
        filled: true,
        fillColor: c.surf,
        contentPadding: const EdgeInsets.symmetric(horizontal: 12, vertical: 12),
        border: OutlineInputBorder(borderRadius: BorderRadius.circular(12), borderSide: BorderSide(color: c.line2)),
        enabledBorder: OutlineInputBorder(borderRadius: BorderRadius.circular(12), borderSide: BorderSide(color: c.line2)),
        focusedBorder: OutlineInputBorder(borderRadius: BorderRadius.circular(12), borderSide: BorderSide(color: tint(c.accent, 60))),
      );

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    final settings = context.watch<Settings>();
    Widget label(String t) => MiniHeading(t);
    return PagePanel(
      title: 'Settings',
      subtitle: 'Which hub server the app talks to. Everything is saved on this phone; the access code is kept in the secure storage (Keychain / Keystore).',
      children: [
        label('Server URL'),
        TextField(
          controller: _server,
          keyboardType: TextInputType.url,
          autocorrect: false,
          style: HubFonts.mono(size: 13.5, color: c.text),
          decoration: _decoration(c, defaultServerUrl, error: _serverError),
          onSubmitted: (_) => _saveServer(),
        ),
        const SizedBox(height: 8),
        Wrap(spacing: 8, runSpacing: 8, children: [
          ActionBtn(icon: 'check', label: 'Save', onTap: _saveServer),
          OutlineBtn(icon: 'arrow-clockwise', label: 'Default', onTap: () => setState(() => _server.text = defaultServerUrl)),
        ]),
        label('Access code'),
        Text(
            settings.hasAccessCode
                ? 'A code is saved and sent as the X-Hub-Token header with every request.'
                : 'No code saved. The app asks for it when the server answers 401.',
            style: HubFonts.sans(size: 13, color: c.text2)),
        const SizedBox(height: 8),
        TextField(
          controller: _code,
          obscureText: !_showCode,
          autocorrect: false,
          enableSuggestions: false,
          style: HubFonts.mono(size: 13.5, color: c.text),
          decoration: _decoration(c, settings.hasAccessCode ? 'type a new code to replace it' : 'access code',
              suffix: IconButton(icon: Icon(ph(_showCode ? 'eye-slash' : 'eye'), size: 18), onPressed: () => setState(() => _showCode = !_showCode))),
        ),
        const SizedBox(height: 8),
        Wrap(spacing: 8, runSpacing: 8, children: [
          ActionBtn(
            icon: 'key',
            label: 'Save code',
            onTap: () async {
              if (_code.text.trim().isEmpty) return;
              await settings.setAccessCode(_code.text);
              _code.clear();
              if (context.mounted) toast(context, 'Access code saved');
            },
          ),
          if (settings.hasAccessCode)
            OutlineBtn(
              icon: 'trash',
              label: 'Forget code',
              onTap: () async {
                await settings.setAccessCode('');
                if (context.mounted) toast(context, 'Access code removed', icon: 'trash');
              },
            ),
        ]),
        label('Test connection'),
        Wrap(spacing: 8, runSpacing: 8, children: [
          SendButton(icon: 'plug', label: 'Test connection', busy: _testing, onTap: _test),
        ]),
        if (_testLines != null) ...[
          const SizedBox(height: 10),
          for (final l in _testLines!)
            Padding(
              padding: const EdgeInsets.only(bottom: 5),
              child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Icon(ph(l.$1 == true ? 'check-circle' : (l.$1 == false ? 'x-circle' : 'warning')), size: 16, color: l.$1 == true ? c.green : (l.$1 == false ? c.red : c.accent)),
                const SizedBox(width: 7),
                Expanded(child: Text(l.$2, style: HubFonts.sans(size: 13, color: c.text, height: 1.4))),
              ]),
            ),
        ],
        label('Wake URL (optional)'),
        const Muted('The live server stops itself when nobody uses it. Its wake link starts it again; the app then checks GET /healthz every 5 s until the database is ready (about two minutes).', size: 12.5),
        const SizedBox(height: 8),
        TextField(
          controller: _wake,
          keyboardType: TextInputType.url,
          autocorrect: false,
          style: HubFonts.mono(size: 13.5, color: c.text),
          decoration: _decoration(c, 'https://….lambda-url.….on.aws/'),
          onSubmitted: (v) => settings.setWakeUrl(v),
        ),
        const SizedBox(height: 8),
        Wrap(spacing: 8, runSpacing: 8, crossAxisAlignment: WrapCrossAlignment.center, children: [
          SendButton(icon: 'power', label: 'Wake server', busy: _waking, onTap: _wakeServer),
          if (_waking) OutlineBtn(icon: 'x', label: 'Stop waiting', onTap: () => setState(() => _wakeCancelled = true)),
        ]),
        if (_wakeStatus != null) Padding(padding: const EdgeInsets.only(top: 8), child: Text(_wakeStatus!, style: HubFonts.sans(size: 13, color: c.text2))),
        label('Theme'),
        Segmented(
          options: const [('dark', 'Dark', 'moon'), ('light', 'Light', 'sun'), ('system', 'System', 'gear-six')],
          selected: settings.theme,
          onChanged: settings.setTheme,
        ),
        const SizedBox(height: 18),
        const Muted('AI features (Ask, Explain, Suggest refactor, Investigate) use the server\'s Groq keys and run only when you tap. Everything else is search and data from the server, without AI.', size: 12),
      ],
    );
  }
}
