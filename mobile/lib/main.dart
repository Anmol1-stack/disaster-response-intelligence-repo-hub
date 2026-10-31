// Disaster Response Intelligence Repo Hub — mobile client for the hub's FastAPI backend.
import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:google_fonts/google_fonts.dart';
import 'package:provider/provider.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'core/api.dart';
import 'core/state.dart';
import 'screens/shell.dart';
import 'theme/tokens.dart';
import 'widgets/evidence.dart';

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  configureFonts();
  final settings = await Settings.load(SecureSecretStore());
  final prefs = await SharedPreferences.getInstance();
  runApp(HubApp.create(settings: settings, history: HistoryStore(prefs)));
}

/// The fonts are bundled (assets/google_fonts): never fetched at run time.
void configureFonts() {
  GoogleFonts.config.allowRuntimeFetching = false;
  LicenseRegistry.addLicense(() async* {
    for (final f in ['manrope', 'inter', 'jetbrainsmono']) {
      yield LicenseEntryWithLineBreaks(['google_fonts', f], await rootBundle.loadString('assets/google_fonts/OFL-$f.txt'));
    }
  });
}

class HubApp extends StatelessWidget {
  const HubApp({super.key, required this.settings, required this.app, required this.history});

  final Settings settings;
  final AppState app;
  final HistoryStore history;

  /// Wires settings, the API client and the app state; [api] is replaced in tests (mocked HTTP).
  factory HubApp.create({required Settings settings, required HistoryStore history, HubApi? api}) {
    final client = api ??
        HubApi(baseUrl: () => settings.serverUrl, readToken: () => settings.accessCode, saveToken: settings.setAccessCode);
    final app = AppState(settings, client, history)..toolCacheClear = toolResultCache.clear;
    return HubApp(settings: settings, app: app, history: history);
  }

  @override
  Widget build(BuildContext context) {
    return MultiProvider(
      providers: [
        ChangeNotifierProvider.value(value: settings),
        ChangeNotifierProvider.value(value: history),
        ChangeNotifierProvider.value(value: app),
        ChangeNotifierProvider(create: (_) => ChatController(app)),
      ],
      child: Consumer<Settings>(
        builder: (context, s, _) => MaterialApp(
          title: 'DRIH Hub',
          debugShowCheckedModeBanner: false,
          theme: buildHubTheme(HubColors.lightTokens),
          darkTheme: buildHubTheme(HubColors.darkTokens),
          themeMode: s.themeMode,
          home: const HubShell(),
        ),
      ),
    );
  }
}
