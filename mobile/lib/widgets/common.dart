// The web page's component language (style.css): glass panels, info cards with
// a coloured left edge, meta chips, tags / pills, pill buttons, the gradient
// send button, the search box, segmented controls and the on/off switch.
import 'dart:math' as math;

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:url_launcher/url_launcher.dart';

import '../core/util.dart';
import '../theme/icons.dart';
import '../theme/tokens.dart';

Color tint(Color c, double percent) => c.withValues(alpha: percent / 100);

/// Opens an http(s) link in the browser; anything else is refused.
Future<void> openUrl(BuildContext context, String url) async {
  final safe = safeUrl(url);
  if (safe.isEmpty) return;
  final ok = await launchUrl(Uri.parse(safe), mode: LaunchMode.externalApplication);
  if (!ok && context.mounted) toast(context, 'Could not open the link', icon: 'warning');
}

void toast(BuildContext context, String message, {String icon = 'check-circle'}) {
  final c = context.hub;
  ScaffoldMessenger.of(context)
    ..hideCurrentSnackBar()
    ..showSnackBar(SnackBar(
      duration: const Duration(milliseconds: 2200),
      content: Row(children: [
        Icon(ph(icon), size: 16, color: icon == 'warning' ? c.accent : c.green),
        const SizedBox(width: 8),
        Expanded(child: Text(message)),
      ]),
    ));
}

Future<void> copyText(BuildContext context, String text) async {
  await Clipboard.setData(ClipboardData(text: text));
  if (context.mounted) toast(context, 'Copied to the clipboard');
}

/// The aurora orbs and the dot grid behind every page.
class HubBackground extends StatelessWidget {
  const HubBackground({super.key, required this.child});
  final Widget child;

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    return Stack(children: [
      Positioned.fill(child: ColoredBox(color: c.bg)),
      Positioned.fill(child: IgnorePointer(child: CustomPaint(painter: _OrbPainter(c)))),
      child,
    ]);
  }
}

class _OrbPainter extends CustomPainter {
  _OrbPainter(this.c);
  final HubColors c;

  @override
  void paint(Canvas canvas, Size size) {
    void orb(Offset center, double r, Color color) {
      canvas.drawCircle(
          center,
          r,
          Paint()
            ..shader = RadialGradient(colors: [color, color.withValues(alpha: 0)]).createShader(Rect.fromCircle(center: center, radius: r)));
    }

    final w = size.width;
    orb(Offset(w * 0.1, -w * 0.05), w * 0.75, c.orbA);
    orb(Offset(w * 1.0, w * 0.25), w * 0.6, c.orbB);
    orb(Offset(w * 0.55, size.height * 1.02), w * 0.7, c.orbC);
    final dot = Paint()..color = c.grid;
    for (double y = 13; y < math.min(size.height, 900); y += 26) {
      for (double x = 13; x < w; x += 26) {
        canvas.drawCircle(Offset(x, y), 1, dot);
      }
    }
  }

  @override
  bool shouldRepaint(_OrbPainter old) => old.c != c;
}

/// `.glass-panel` with `.page-head` (title + pill) and `.subtitle`.
class PagePanel extends StatelessWidget {
  const PagePanel({super.key, required this.title, this.pill, this.subtitle, required this.children, this.headTrailing});
  final String title;
  final Widget? pill;
  final Widget? headTrailing;
  final String? subtitle;
  final List<Widget> children;

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    return ListView(
      padding: const EdgeInsets.fromLTRB(12, 8, 12, 32),
      children: [
        Container(
          padding: const EdgeInsets.fromLTRB(18, 20, 18, 20),
          decoration: BoxDecoration(color: c.panel, borderRadius: BorderRadius.circular(16), border: Border.all(color: c.line)),
          child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
            Wrap(spacing: 10, runSpacing: 6, crossAxisAlignment: WrapCrossAlignment.center, children: [
              Text(title, style: HubFonts.display(size: 24, weight: FontWeight.w800, color: c.text)),
              ?pill,
              ?headTrailing,
            ]),
            if (subtitle != null) ...[
              const SizedBox(height: 8),
              Text(subtitle!, style: HubFonts.sans(size: 14, color: c.text2, height: 1.5)),
            ],
            const SizedBox(height: 18),
            ...children,
          ]),
        ),
      ],
    );
  }
}

/// `.info-card` with its `.card-header`; [accent] is the coloured left edge.
class InfoCard extends StatelessWidget {
  const InfoCard({
    super.key,
    this.accent,
    this.icon,
    this.title,
    this.titleWidget,
    this.trailing,
    required this.child,
    this.onHeaderTap,
    this.padBody = true,
  });
  final Color? accent;
  final String? icon;
  final String? title;
  final Widget? titleWidget;
  final List<Widget>? trailing;
  final Widget child;
  final VoidCallback? onHeaderTap;
  final bool padBody;

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    final a = accent ?? c.text;
    final header = (title != null || titleWidget != null)
        ? InkWell(
            onTap: onHeaderTap,
            child: Container(
              padding: const EdgeInsets.fromLTRB(14, 10, 12, 10),
              decoration: BoxDecoration(
                color: accent == null ? null : tint(a, 7),
                border: Border(bottom: BorderSide(color: c.line)),
              ),
              child: Row(children: [
                if (icon != null)
                  Container(
                    width: 26,
                    height: 26,
                    margin: const EdgeInsets.only(right: 9),
                    decoration: BoxDecoration(color: tint(a, 16), borderRadius: BorderRadius.circular(8)),
                    child: Icon(ph(icon), size: 15, color: a),
                  ),
                Expanded(
                  child: titleWidget ??
                      Text(title!, style: HubFonts.sans(size: 14, weight: FontWeight.w600, color: accent ?? c.text)),
                ),
                ...?trailing,
              ]),
            ),
          )
        : const SizedBox.shrink();
    return Container(
      decoration: BoxDecoration(color: c.surf, borderRadius: BorderRadius.circular(14), border: Border.all(color: c.line)),
      clipBehavior: Clip.antiAlias,
      child: IntrinsicHeight(
        child: Row(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          if (accent != null) Container(width: 3, color: accent),
          Expanded(
            child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, mainAxisSize: MainAxisSize.min, children: [
              header,
              if (padBody) Padding(padding: const EdgeInsets.fromLTRB(14, 12, 14, 14), child: child) else child,
            ]),
          ),
        ]),
      ),
    );
  }
}

enum ChipTone { normal, strong, muted, ok, warn, bad, intent }

/// `.meta-chip` (mono, pill); ok / warn / bad = `.grounding` colours. Long-press shows [tooltip].
class MetaChip extends StatelessWidget {
  const MetaChip({super.key, this.icon, required this.label, this.tone = ChipTone.normal, this.tooltip, this.onTap, this.mono = true});
  final String? icon;
  final String label;
  final ChipTone tone;
  final String? tooltip;
  final VoidCallback? onTap;
  final bool mono;

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    Color fg = c.text2, border = c.line, bg = c.surf;
    switch (tone) {
      case ChipTone.strong:
        fg = c.text;
        border = c.line2;
        bg = c.surf2;
      case ChipTone.muted:
        fg = c.text3;
      case ChipTone.ok:
        fg = c.green;
        border = tint(c.green, 38);
        bg = tint(c.green, 10);
      case ChipTone.warn:
        fg = c.amberInk;
        border = tint(c.accent, 38);
        bg = tint(c.accent, 10);
      case ChipTone.bad:
        fg = c.red;
        border = tint(c.red, 38);
        bg = tint(c.red, 10);
      case ChipTone.intent:
        fg = c.text;
        border = tint(c.accent, 35);
      case ChipTone.normal:
        break;
    }
    final grounding = tone == ChipTone.ok || tone == ChipTone.warn || tone == ChipTone.bad;
    Widget chip = Container(
      padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 4),
      decoration: BoxDecoration(
        color: bg,
        borderRadius: BorderRadius.circular(999),
        border: Border.all(color: border, style: tone == ChipTone.muted ? BorderStyle.solid : BorderStyle.solid),
      ),
      child: Row(mainAxisSize: MainAxisSize.min, children: [
        if (icon != null) ...[
          Icon(ph(icon), size: 13, color: tone == ChipTone.intent ? c.accent : fg),
          const SizedBox(width: 5),
        ],
        Flexible(
          child: Text(label,
              overflow: TextOverflow.ellipsis,
              style: (mono && !grounding)
                  ? HubFonts.mono(size: 11.5, color: fg)
                  : HubFonts.sans(size: 11.5, weight: FontWeight.w600, color: fg)),
        ),
      ]),
    );
    if (onTap != null) chip = InkWell(onTap: onTap, borderRadius: BorderRadius.circular(999), child: chip);
    return tooltip == null ? chip : Tooltip(message: tooltip!, child: chip);
  }
}

enum TagTone { neutral, teal, violet, amber }

/// `.tag` / `.pill`: small uppercase badge ("AGENTS", "INSTANT", the endpoint count).
class Tag extends StatelessWidget {
  const Tag(this.label, {super.key, this.tone = TagTone.neutral, this.icon, this.big = false});
  final String label;
  final TagTone tone;
  final String? icon;
  final bool big;

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    final color = switch (tone) { TagTone.teal => c.tealInk, TagTone.violet => c.violet, TagTone.amber => c.amberInk, _ => c.text2 };
    final base = switch (tone) { TagTone.teal => c.teal, TagTone.violet => c.violet, TagTone.amber => c.accent, _ => null };
    return Container(
      padding: EdgeInsets.symmetric(horizontal: big ? 10 : 8, vertical: big ? 4 : 2.5),
      decoration: BoxDecoration(
        color: base == null ? c.surf2 : tint(base, 12),
        borderRadius: BorderRadius.circular(999),
        border: Border.all(color: base == null ? c.line : tint(base, 35)),
      ),
      child: Row(mainAxisSize: MainAxisSize.min, children: [
        if (icon != null) ...[Icon(ph(icon), size: big ? 13 : 11, color: color), const SizedBox(width: 4)],
        Flexible(
          child: Text(label.toUpperCase(),
              overflow: TextOverflow.ellipsis,
              style: HubFonts.sans(size: big ? 10.5 : 10, weight: FontWeight.w700, color: color).copyWith(letterSpacing: 0.4)),
        ),
      ]),
    );
  }
}

/// `.source-actions button`: tinted pill (accent by default; violet for refactor, teal for "why").
class ActionBtn extends StatelessWidget {
  const ActionBtn({super.key, required this.icon, required this.label, required this.onTap, this.color, this.busy = false, this.active = false, this.tooltip});
  final String icon;
  final String label;
  final VoidCallback? onTap;
  final Color? color;
  final bool busy;
  final bool active;
  final String? tooltip;

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    final col = color ?? c.accent;
    final fg = color == null ? c.amberInk : col;
    Widget b = Opacity(
      opacity: busy || onTap == null ? 0.55 : 1,
      child: InkWell(
        onTap: busy ? null : onTap,
        borderRadius: BorderRadius.circular(999),
        child: Container(
          padding: const EdgeInsets.symmetric(horizontal: 11, vertical: 6),
          decoration: BoxDecoration(
            color: tint(col, active ? 22 : 10),
            borderRadius: BorderRadius.circular(999),
            border: Border.all(color: tint(col, active ? 65 : 30)),
          ),
          child: Row(mainAxisSize: MainAxisSize.min, children: [
            busy
                ? SizedBox(width: 12, height: 12, child: CircularProgressIndicator(strokeWidth: 1.6, color: fg))
                : Icon(ph(icon), size: 14, color: fg),
            const SizedBox(width: 5),
            Text(label, style: HubFonts.sans(size: 12, weight: FontWeight.w600, color: fg)),
          ]),
        ),
      ),
    );
    return tooltip == null ? b : Tooltip(message: tooltip!, child: b);
  }
}

/// `.icon-btn` (outlined pill) and `.source-link` (link to GitHub / Sourcegraph).
class OutlineBtn extends StatelessWidget {
  const OutlineBtn({super.key, this.icon, required this.label, required this.onTap, this.tooltip, this.color});
  final String? icon;
  final String label;
  final VoidCallback? onTap;
  final String? tooltip;
  final Color? color;

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    Widget b = InkWell(
      onTap: onTap,
      borderRadius: BorderRadius.circular(999),
      child: Container(
        padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 5),
        decoration: BoxDecoration(borderRadius: BorderRadius.circular(999), border: Border.all(color: color != null ? tint(color!, 35) : c.line)),
        child: Row(mainAxisSize: MainAxisSize.min, children: [
          if (icon != null) ...[Icon(ph(icon), size: 14, color: color ?? c.text2), if (label.isNotEmpty) const SizedBox(width: 5)],
          if (label.isNotEmpty) Text(label, style: HubFonts.sans(size: 12, weight: FontWeight.w500, color: color ?? c.text2)),
        ]),
      ),
    );
    return tooltip == null ? b : Tooltip(message: tooltip!, child: b);
  }
}

class LinkBtn extends StatelessWidget {
  const LinkBtn({super.key, required this.icon, required this.label, required this.url, this.tooltip});
  final String icon;
  final String label;
  final String url;
  final String? tooltip;

  @override
  Widget build(BuildContext context) {
    if (safeUrl(url).isEmpty) return const SizedBox.shrink();
    return OutlineBtn(icon: icon, label: label, tooltip: tooltip ?? url, onTap: () => openUrl(context, url));
  }
}

/// `.chip-btn`: outlined rounded chip (incident examples, "Learn next", scenario nav).
class ChipBtn extends StatelessWidget {
  const ChipBtn({super.key, required this.label, this.icon, this.trailingIcon, required this.onTap, this.borderColor, this.strong = false});
  final String label;
  final String? icon;
  final String? trailingIcon;
  final VoidCallback? onTap;
  final Color? borderColor;
  final bool strong;

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    return Opacity(
      opacity: onTap == null ? 0.4 : 1,
      child: InkWell(
        onTap: onTap,
        borderRadius: BorderRadius.circular(999),
        child: Container(
          padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 7),
          decoration: BoxDecoration(borderRadius: BorderRadius.circular(999), border: Border.all(color: borderColor ?? c.line)),
          child: Row(mainAxisSize: MainAxisSize.min, children: [
            if (icon != null) ...[Icon(ph(icon), size: 14, color: strong ? c.text : c.text2), const SizedBox(width: 5)],
            Flexible(child: Text(label, style: HubFonts.sans(size: 13, color: strong ? c.text : c.text2))),
            if (trailingIcon != null) ...[const SizedBox(width: 5), Icon(ph(trailingIcon), size: 14, color: strong ? c.text : c.text2)],
          ]),
        ),
      ),
    );
  }
}

/// The gradient `.send-btn`.
class SendButton extends StatelessWidget {
  const SendButton({super.key, required this.icon, required this.onTap, this.label, this.tooltip, this.busy = false});
  final String icon;
  final VoidCallback? onTap;
  final String? label;
  final String? tooltip;
  final bool busy;

  @override
  Widget build(BuildContext context) {
    final b = Opacity(
      opacity: onTap == null ? 0.6 : 1,
      child: GestureDetector(
        onTap: busy ? null : onTap,
        child: Container(
          height: 44,
          constraints: const BoxConstraints(minWidth: 44),
          padding: EdgeInsets.symmetric(horizontal: label == null ? 0 : 14),
          decoration: BoxDecoration(
            gradient: HubColors.brandGradient,
            borderRadius: BorderRadius.circular(label == null ? 13 : 12),
            boxShadow: const [BoxShadow(color: Color(0x59F59E0B), blurRadius: 18, offset: Offset(0, 6))],
          ),
          child: Row(mainAxisSize: MainAxisSize.min, mainAxisAlignment: MainAxisAlignment.center, children: [
            busy
                ? const SizedBox(width: 18, height: 18, child: CircularProgressIndicator(strokeWidth: 2, color: Color(0xFF1A1203)))
                : Icon(ph(icon), size: 21, color: const Color(0xFF1A1203)),
            if (label != null) ...[
              const SizedBox(width: 6),
              Text(label!, style: HubFonts.sans(size: 14, weight: FontWeight.w600, color: const Color(0xFF1A1203))),
            ],
          ]),
        ),
      ),
    );
    return Semantics(button: true, label: tooltip ?? label, child: tooltip == null ? b : Tooltip(message: tooltip!, child: b));
  }
}

/// `.search-box` (and `.search-box.compact`).
class HubSearchBox extends StatelessWidget {
  const HubSearchBox({
    super.key,
    required this.controller,
    required this.hint,
    this.icon = 'magnifying-glass',
    this.onSubmit,
    this.onChanged,
    this.trailing = const [],
    this.compact = false,
    this.maxLength,
    this.focusNode,
    this.wrapTrailing = false,
  });
  final TextEditingController controller;
  final String hint;
  final String icon;
  final ValueChanged<String>? onSubmit;
  final ValueChanged<String>? onChanged;
  final List<Widget> trailing;
  final bool compact;
  final int? maxLength;
  final FocusNode? focusNode;
  final bool wrapTrailing;

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    final field = TextField(
      controller: controller,
      focusNode: focusNode,
      maxLength: maxLength,
      onSubmitted: onSubmit,
      onChanged: onChanged,
      textInputAction: onSubmit != null ? TextInputAction.search : TextInputAction.done,
      style: HubFonts.sans(size: compact ? 14.5 : 16, color: c.text),
      decoration: InputDecoration(hintText: hint, counterText: '', contentPadding: const EdgeInsets.symmetric(vertical: 10)),
    );
    final row = Row(children: [
      Icon(ph(icon), size: 20, color: c.accent),
      const SizedBox(width: 9),
      Expanded(child: field),
      if (!wrapTrailing) ...[for (final t in trailing) Padding(padding: const EdgeInsets.only(left: 6), child: t)],
    ]);
    return Container(
      padding: EdgeInsets.fromLTRB(14, 4, 6, wrapTrailing ? 8 : 4),
      decoration: BoxDecoration(
        color: compact ? c.surf : c.bgElev,
        borderRadius: BorderRadius.circular(compact ? 13 : 18),
        border: Border.all(color: c.line2),
        boxShadow: compact ? null : const [BoxShadow(color: Color(0x33000000), blurRadius: 30, offset: Offset(0, 12))],
      ),
      child: wrapTrailing
          ? Column(children: [row, Row(spacing: 6, children: trailing)])
          : row,
    );
  }
}

/// `.search-box select`: a compact dropdown.
class HubSelect<T> extends StatelessWidget {
  const HubSelect({super.key, required this.value, required this.items, required this.onChanged, this.tooltip, this.expand = false});
  final T value;
  final List<(T, String)> items;
  final ValueChanged<T> onChanged;
  final String? tooltip;
  final bool expand;

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    final w = Container(
      padding: const EdgeInsets.symmetric(horizontal: 9),
      height: 36,
      decoration: BoxDecoration(color: c.surf2, borderRadius: BorderRadius.circular(9), border: Border.all(color: c.line)),
      child: DropdownButtonHideUnderline(
        child: DropdownButton<T>(
          value: items.any((i) => i.$1 == value) ? value : items.first.$1,
          isDense: true,
          isExpanded: expand,
          dropdownColor: c.bgElev,
          borderRadius: BorderRadius.circular(10),
          iconSize: 18,
          style: HubFonts.sans(size: 13, color: c.text2),
          items: [
            for (final i in items) DropdownMenuItem<T>(value: i.$1, child: Text(i.$2, overflow: TextOverflow.ellipsis)),
          ],
          onChanged: (v) {
            if (v != null) onChanged(v);
          },
        ),
      ),
    );
    return tooltip == null ? w : Tooltip(message: tooltip!, child: w);
  }
}

/// `.segmented` / `.example-tabs`.
class Segmented extends StatelessWidget {
  const Segmented({super.key, required this.options, required this.selected, required this.onChanged});
  final List<(String id, String label, String? icon)> options;
  final String selected;
  final ValueChanged<String> onChanged;

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    return Container(
      padding: const EdgeInsets.all(3),
      decoration: BoxDecoration(color: c.surf, borderRadius: BorderRadius.circular(12), border: Border.all(color: c.line)),
      child: Wrap(spacing: 3, runSpacing: 3, children: [
        for (final o in options)
          InkWell(
            onTap: () => onChanged(o.$1),
            borderRadius: BorderRadius.circular(9),
            child: Container(
              padding: const EdgeInsets.symmetric(horizontal: 11, vertical: 7),
              decoration: BoxDecoration(
                color: o.$1 == selected ? Color.alphaBlend(tint(c.accent, 16), c.bgElev) : null,
                borderRadius: BorderRadius.circular(9),
                border: o.$1 == selected ? Border.all(color: tint(c.accent, 40)) : null,
              ),
              child: Row(mainAxisSize: MainAxisSize.min, children: [
                if (o.$3 != null) ...[Icon(ph(o.$3), size: 14, color: o.$1 == selected ? c.text : c.text2), const SizedBox(width: 5)],
                Text(o.$2, style: HubFonts.sans(size: 13, color: o.$1 == selected ? c.text : c.text2)),
              ]),
            ),
          ),
      ]),
    );
  }
}

/// The `.switch` (violet when on) with its uppercase label.
class HubSwitch extends StatelessWidget {
  const HubSwitch({super.key, required this.label, required this.value, required this.onChanged, this.tooltip});
  final String label;
  final bool value;
  final ValueChanged<bool> onChanged;
  final String? tooltip;

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    final w = InkWell(
      onTap: () => onChanged(!value),
      child: Row(mainAxisSize: MainAxisSize.min, children: [
        SizedBox(
          height: 28,
          child: Switch(
            value: value,
            onChanged: onChanged,
            activeThumbColor: c.violet,
            activeTrackColor: tint(c.violet, 28),
            inactiveThumbColor: c.text3,
            inactiveTrackColor: c.surf3,
            materialTapTargetSize: MaterialTapTargetSize.shrinkWrap,
          ),
        ),
        Text(label.toUpperCase(),
            style: HubFonts.sans(size: 10.5, weight: FontWeight.w700, color: value ? c.violet : c.text3).copyWith(letterSpacing: 0.7)),
      ]),
    );
    return tooltip == null ? w : Tooltip(message: tooltip!, child: w);
  }
}

class ErrorCard extends StatelessWidget {
  const ErrorCard({super.key, required this.message, this.title = 'Something went wrong', this.action});
  final String message;
  final String title;
  final Widget? action;

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    return InfoCard(
      accent: c.red,
      icon: 'warning',
      title: title,
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        SelectableText(message, style: HubFonts.sans(size: 14, color: c.text, height: 1.5)),
        if (action != null) ...[const SizedBox(height: 10), action!],
      ]),
    );
  }
}

class WarningCard extends StatelessWidget {
  const WarningCard({super.key, required this.title, this.icon = 'warning-circle', required this.child});
  final String title;
  final String icon;
  final Widget child;

  @override
  Widget build(BuildContext context) => InfoCard(accent: context.hub.accent, icon: icon, title: title, child: child);
}

class EmptyState extends StatelessWidget {
  const EmptyState({super.key, required this.icon, required this.text});
  final String icon;
  final String text;

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    return Container(
      padding: const EdgeInsets.symmetric(vertical: 30, horizontal: 16),
      decoration: BoxDecoration(borderRadius: BorderRadius.circular(12), border: Border.all(color: c.line2)),
      child: Column(children: [
        Icon(ph(icon), size: 28, color: c.text3),
        const SizedBox(height: 8),
        Text(text, textAlign: TextAlign.center, style: HubFonts.sans(size: 14, color: c.text3, height: 1.4)),
      ]),
    );
  }
}

/// The bouncing dots of `.typing-indicator`.
class TypingDots extends StatefulWidget {
  const TypingDots({super.key});
  @override
  State<TypingDots> createState() => _TypingDotsState();
}

class _TypingDotsState extends State<TypingDots> with SingleTickerProviderStateMixin {
  late final AnimationController _c = AnimationController(vsync: this, duration: const Duration(milliseconds: 1400))..repeat();

  @override
  void dispose() {
    _c.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final color = context.hub.accent;
    return AnimatedBuilder(
      animation: _c,
      builder: (_, _) => Row(mainAxisSize: MainAxisSize.min, children: [
        for (var i = 0; i < 3; i++)
          Padding(
            padding: const EdgeInsets.symmetric(horizontal: 2),
            child: Transform.scale(
              scale: (math.sin((_c.value * 2 * math.pi) - i * 0.7) + 1) / 2,
              child: Container(width: 5, height: 5, decoration: BoxDecoration(color: color, shape: BoxShape.circle)),
            ),
          ),
      ]),
    );
  }
}

/// `.tool-result.busy`: dots + what is happening (+ optional Cancel).
class BusyLine extends StatelessWidget {
  const BusyLine(this.text, {super.key, this.onCancel});
  final String text;
  final VoidCallback? onCancel;

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    return Container(
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(color: c.surf, borderRadius: BorderRadius.circular(12), border: Border.all(color: c.line2)),
      child: Row(children: [
        const TypingDots(),
        const SizedBox(width: 10),
        Expanded(child: Text(text, style: HubFonts.sans(size: 13, color: c.text2))),
        if (onCancel != null) OutlineBtn(icon: 'x', label: 'Cancel', onTap: onCancel),
      ]),
    );
  }
}

/// `.http-method` badge.
class MethodBadge extends StatelessWidget {
  const MethodBadge(this.method, {super.key});
  final String method;

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    final color = switch (method) {
      'GET' => c.green,
      'POST' => c.accent,
      'PUT' || 'PATCH' => c.putPatch,
      'DELETE' => c.red,
      _ => c.text2,
    };
    return Container(
      constraints: const BoxConstraints(minWidth: 52),
      padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
      decoration: BoxDecoration(borderRadius: BorderRadius.circular(6), border: Border.all(color: color)),
      child: Text(method, textAlign: TextAlign.center, style: HubFonts.mono(size: 11, weight: FontWeight.w700, color: color)),
    );
  }
}

/// `.mw-chip` (auth middleware gets a lock and the accent colour).
class MiddlewareChip extends StatelessWidget {
  const MiddlewareChip(this.name, {super.key});
  final String name;

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    final auth = name.startsWith('auth');
    final tip = auth ? 'Login required (authenticated API token)' : (name.startsWith('scope:') ? 'OAuth scope the client token must have' : 'Middleware');
    return Tooltip(
      message: tip,
      child: Container(
        padding: const EdgeInsets.symmetric(horizontal: 7, vertical: 2),
        decoration: BoxDecoration(borderRadius: BorderRadius.circular(999), border: Border.all(color: auth ? c.amberInk : c.line2)),
        child: Row(mainAxisSize: MainAxisSize.min, children: [
          if (auth) ...[Icon(ph('lock-simple'), size: 11, color: c.amberInk), const SizedBox(width: 3)],
          Text(name, style: HubFonts.sans(size: 11.5, color: auth ? c.amberInk : c.text2)),
        ]),
      ),
    );
  }
}

/// Small coloured dot (`.dot`, concept colours).
class Dot extends StatelessWidget {
  const Dot(this.color, {super.key, this.size = 9});
  final Color color;
  final double size;
  @override
  Widget build(BuildContext context) => Container(width: size, height: size, decoration: BoxDecoration(color: color, shape: BoxShape.circle));
}

/// h3 of the Repository / About tabs.
class SectionTitle extends StatelessWidget {
  const SectionTitle(this.text, {super.key, this.top = 28});
  final String text;
  final double top;
  @override
  Widget build(BuildContext context) => Padding(
        padding: EdgeInsets.only(top: top, bottom: 12),
        child: Text(text, style: HubFonts.display(size: 18, weight: FontWeight.w700, color: context.hub.text)),
      );
}

/// Inline `code` look (`.glass-panel code`).
class InlineCode extends StatelessWidget {
  const InlineCode(this.text, {super.key, this.color});
  final String text;
  final Color? color;
  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 5, vertical: 1),
      decoration: BoxDecoration(color: c.surf2, borderRadius: BorderRadius.circular(5), border: Border.all(color: c.line)),
      child: Text(text, style: HubFonts.mono(size: 12, color: color ?? c.text)),
    );
  }
}

/// A small "h5" heading (uppercase, muted) used in panels.
class MiniHeading extends StatelessWidget {
  const MiniHeading(this.text, {super.key, this.color});
  final String text;
  final Color? color;
  @override
  Widget build(BuildContext context) => Padding(
        padding: const EdgeInsets.only(top: 12, bottom: 6),
        child: Text(text.toUpperCase(),
            style: HubFonts.sans(size: 11, weight: FontWeight.w700, color: color ?? context.hub.text3).copyWith(letterSpacing: 0.9)),
      );
}

/// Muted small text.
class Muted extends StatelessWidget {
  const Muted(this.text, {super.key, this.size = 13});
  final String text;
  final double size;
  @override
  Widget build(BuildContext context) => Text(text, style: HubFonts.sans(size: size, color: context.hub.text3, height: 1.45));
}
