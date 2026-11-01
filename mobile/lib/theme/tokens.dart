// Design tokens copied from rag/frontend/static/css/style.css (":root" = dark,
// ":root[data-theme=light]" = light). `color-mix(in srgb, X n%, transparent)`
// in the CSS becomes `X.withValues(alpha: n / 100)` here.
import 'package:flutter/material.dart';
import 'package:google_fonts/google_fonts.dart';

@immutable
class HubColors extends ThemeExtension<HubColors> {
  const HubColors({
    required this.dark,
    required this.bg,
    required this.bgElev,
    required this.panel,
    required this.sidebar,
    required this.text,
    required this.text2,
    required this.text3,
    required this.line,
    required this.line2,
    required this.surf,
    required this.surf2,
    required this.surf3,
    required this.accent,
    required this.accent2,
    required this.accentInk,
    required this.teal,
    required this.violet,
    required this.blue,
    required this.green,
    required this.red,
    required this.orange,
    required this.pink,
    required this.codeBg,
    required this.codeText,
    required this.orbA,
    required this.orbB,
    required this.orbC,
    required this.grid,
  });

  final bool dark;
  final Color bg, bgElev, panel, sidebar, text, text2, text3, line, line2, surf, surf2, surf3;
  final Color accent, accent2, accentInk, teal, violet, blue, green, red, orange, pink;
  final Color codeBg, codeText, orbA, orbB, orbC, grid;

  static const darkTokens = HubColors(
    dark: true,
    bg: Color(0xFF070B14),
    bgElev: Color(0xFF0D1220),
    panel: Color.fromRGBO(13, 18, 32, 0.66),
    sidebar: Color.fromRGBO(9, 13, 24, 0.97),
    text: Color(0xFFEEF2F8),
    text2: Color(0xFFA9B4C6),
    text3: Color(0xFF6F7B90),
    line: Color.fromRGBO(255, 255, 255, 0.08),
    line2: Color.fromRGBO(255, 255, 255, 0.16),
    surf: Color.fromRGBO(255, 255, 255, 0.035),
    surf2: Color.fromRGBO(255, 255, 255, 0.07),
    surf3: Color.fromRGBO(255, 255, 255, 0.11),
    accent: Color(0xFFFBBF24),
    accent2: Color(0xFFF59E0B),
    accentInk: Color(0xFF1A1203),
    teal: Color(0xFF2DD4BF),
    violet: Color(0xFFA78BFA),
    blue: Color(0xFF60A5FA),
    green: Color(0xFF4ADE80),
    red: Color(0xFFF87171),
    orange: Color(0xFFFB923C),
    pink: Color(0xFFF472B6),
    codeBg: Color(0xFF05070D),
    codeText: Color(0xFFD7DDE8),
    orbA: Color.fromRGBO(251, 191, 36, 0.22),
    orbB: Color.fromRGBO(45, 212, 191, 0.18),
    orbC: Color.fromRGBO(167, 139, 250, 0.2),
    grid: Color.fromRGBO(255, 255, 255, 0.05),
  );

  static const lightTokens = HubColors(
    dark: false,
    bg: Color(0xFFF3F5FA),
    bgElev: Color(0xFFFFFFFF),
    panel: Color.fromRGBO(255, 255, 255, 0.78),
    sidebar: Color.fromRGBO(255, 255, 255, 0.97),
    text: Color(0xFF0F172A),
    text2: Color(0xFF475569),
    text3: Color(0xFF6B7A90),
    line: Color.fromRGBO(15, 23, 42, 0.08),
    line2: Color.fromRGBO(15, 23, 42, 0.18),
    surf: Color.fromRGBO(15, 23, 42, 0.035),
    surf2: Color.fromRGBO(15, 23, 42, 0.06),
    surf3: Color.fromRGBO(15, 23, 42, 0.1),
    accent: Color(0xFFD97706),
    accent2: Color(0xFFB45309),
    accentInk: Color(0xFFFFFFFF),
    teal: Color(0xFF0F9D8F),
    violet: Color(0xFF7C3AED),
    blue: Color(0xFF2563EB),
    green: Color(0xFF15803D),
    red: Color(0xFFDC2626),
    orange: Color(0xFFEA580C),
    pink: Color(0xFFDB2777),
    // the web keeps the code panes dark in both themes
    codeBg: Color(0xFF05070D),
    codeText: Color(0xFFD7DDE8),
    orbA: Color.fromRGBO(251, 191, 36, 0.35),
    orbB: Color.fromRGBO(45, 212, 191, 0.3),
    orbC: Color.fromRGBO(167, 139, 250, 0.3),
    grid: Color.fromRGBO(15, 23, 42, 0.06),
  );

  /// Chip text on a tinted background: the light theme uses darker amber / teal
  /// (style.css: ">= 5.6:1 (amber-800 / teal-800)").
  Color get amberInk => dark ? accent : const Color(0xFF92400E);
  Color get tealInk => dark ? teal : const Color(0xFF115E59);
  Color get putPatch => dark ? const Color(0xFF60A5FA) : const Color(0xFF1D4ED8);

  /// The brand gradient (send button, brand mark, AI avatar).
  static const brandGradient = LinearGradient(
    begin: Alignment.topLeft,
    end: Alignment.bottomRight,
    colors: [Color(0xFFFDE68A), Color(0xFFF59E0B), Color(0xFFEF7C1A)],
    stops: [0, 0.58, 1],
  );

  /// The headline's ".grad" text gradient.
  static const headlineGradient = LinearGradient(
    colors: [Color(0xFFFDE68A), Color(0xFFFBBF24), Color(0xFF2DD4BF), Color(0xFFA78BFA)],
    stops: [0, 0.35, 0.7, 1],
  );

  @override
  HubColors copyWith() => this;

  @override
  HubColors lerp(ThemeExtension<HubColors>? other, double t) => t < 0.5 ? this : (other as HubColors? ?? this);
}

extension HubTheme on BuildContext {
  HubColors get hub => Theme.of(this).extension<HubColors>()!;
}

/// Fonts of the web page: Manrope (headings), Inter (text), JetBrains Mono (code).
/// The files are bundled under assets/google_fonts, so nothing is fetched at run time.
class HubFonts {
  static TextStyle display({double size = 16, FontWeight weight = FontWeight.w700, Color? color, double? height}) =>
      GoogleFonts.manrope(fontSize: size, fontWeight: weight, color: color, height: height);

  static TextStyle sans({double size = 14, FontWeight weight = FontWeight.w400, Color? color, double? height}) =>
      GoogleFonts.inter(fontSize: size, fontWeight: weight, color: color, height: height);

  static TextStyle mono({double size = 12, FontWeight weight = FontWeight.w400, Color? color, double? height}) =>
      GoogleFonts.jetBrainsMono(fontSize: size, fontWeight: weight, color: color, height: height);
}

ThemeData buildHubTheme(HubColors c) {
  final base = ThemeData(
    brightness: c.dark ? Brightness.dark : Brightness.light,
    useMaterial3: true,
    colorScheme: ColorScheme.fromSeed(
      seedColor: c.accent,
      brightness: c.dark ? Brightness.dark : Brightness.light,
      primary: c.accent,
      onPrimary: c.accentInk,
      surface: c.bgElev,
      onSurface: c.text,
      error: c.red,
    ),
    scaffoldBackgroundColor: c.bg,
    extensions: [c],
  );
  final text = base.textTheme.apply(fontFamily: GoogleFonts.inter().fontFamily, bodyColor: c.text, displayColor: c.text);
  return base.copyWith(
    textTheme: text,
    dividerColor: c.line,
    appBarTheme: AppBarTheme(
      backgroundColor: c.bg,
      surfaceTintColor: Colors.transparent,
      foregroundColor: c.text,
      elevation: 0,
      titleTextStyle: HubFonts.display(size: 18, weight: FontWeight.w800, color: c.text),
    ),
    drawerTheme: DrawerThemeData(backgroundColor: c.sidebar, surfaceTintColor: Colors.transparent),
    snackBarTheme: SnackBarThemeData(
      behavior: SnackBarBehavior.floating,
      backgroundColor: c.bgElev,
      contentTextStyle: HubFonts.sans(size: 13, color: c.text),
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(999), side: BorderSide(color: c.line2)),
    ),
    inputDecorationTheme: InputDecorationTheme(
      hintStyle: HubFonts.sans(size: 15, color: c.text3),
      border: InputBorder.none,
      isDense: true,
    ),
    tooltipTheme: TooltipThemeData(
      decoration: BoxDecoration(color: c.bgElev, border: Border.all(color: c.line2), borderRadius: BorderRadius.circular(10)),
      textStyle: HubFonts.sans(size: 12, color: c.text),
      waitDuration: const Duration(milliseconds: 300),
      showDuration: const Duration(seconds: 6),
      triggerMode: TooltipTriggerMode.longPress,
    ),
    dialogTheme: DialogThemeData(backgroundColor: c.bgElev, surfaceTintColor: Colors.transparent),
    popupMenuTheme: PopupMenuThemeData(color: c.bgElev, surfaceTintColor: Colors.transparent),
    progressIndicatorTheme: ProgressIndicatorThemeData(color: c.accent),
  );
}
