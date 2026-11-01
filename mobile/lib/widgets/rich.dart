// Model Markdown, highlighted code and Mermaid diagrams.
//  * Markdown: rendered as widgets; raw HTML is stripped (the web page runs DOMPurify), links open
//    in the browser (http/https only), "(SOURCE n)" becomes a tappable citation chip.
//  * Code: re_highlight with the page's highlight.js token colours (style.css ".hljs-*").
//  * Mermaid: a WebView loading mermaid@11.17.2 from jsdelivr with the same SRI hash as index.html;
//    the diagram text is passed as an escaped JSON string, never as HTML; on failure the source is shown.
import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_markdown_plus/flutter_markdown_plus.dart';
import 'package:markdown/markdown.dart' as md;
import 'package:re_highlight/languages/bash.dart';
import 'package:re_highlight/languages/diff.dart';
import 'package:re_highlight/languages/javascript.dart';
import 'package:re_highlight/languages/json.dart';
import 'package:re_highlight/languages/markdown.dart';
import 'package:re_highlight/languages/php.dart';
import 'package:re_highlight/languages/plaintext.dart';
import 'package:re_highlight/languages/python.dart';
import 'package:re_highlight/languages/yaml.dart';
import 'package:re_highlight/re_highlight.dart';
import 'package:webview_flutter/webview_flutter.dart';

import '../core/util.dart';
import '../theme/icons.dart';
import '../theme/tokens.dart';
import 'common.dart';

// ---------------------------------------------------------------- Markdown

final _htmlTag = RegExp(r'<\/?[a-zA-Z][a-zA-Z0-9-]*(\s[^<>]*)?\/?>');
final _scriptBlock = RegExp(r'<(script|style|iframe|object)[^>]*>[\s\S]*?<\/\1\s*>', caseSensitive: false);

/// Removes raw HTML outside code spans / fences (DOMPurify's job on the web) and marks citations.
String prepareMarkdown(String text, {bool citations = false}) {
  final out = StringBuffer();
  final parts = text.split(RegExp(r'(```[\s\S]*?```|`[^`\n]*`)'));
  final codes = RegExp(r'(```[\s\S]*?```|`[^`\n]*`)').allMatches(text).map((m) => m.group(0)!).toList();
  for (var i = 0; i < parts.length; i++) {
    var p = parts[i].replaceAll(_scriptBlock, '').replaceAll(_htmlTag, '');
    if (citations) p = p.replaceAllMapped(citationPattern, (m) => '[${m.group(0)}](cite:${m.group(1)})');
    out.write(p);
    if (i < codes.length) out.write(codes[i]);
  }
  return out.toString();
}

class HubMarkdown extends StatelessWidget {
  const HubMarkdown(this.text, {super.key, this.onCite, this.size = 15, this.color});
  final String text;

  /// Tapping "(SOURCE n)" opens evidence card n; null = citations stay plain text.
  final ValueChanged<int>? onCite;
  final double size;
  final Color? color;

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    final body = HubFonts.sans(size: size, color: color ?? c.text, height: 1.6);
    return MarkdownBody(
      data: prepareMarkdown(text, citations: onCite != null),
      selectable: false,
      softLineBreak: true,
      extensionSet: md.ExtensionSet.gitHubFlavored,
      syntaxHighlighter: _MdHighlighter(c),
      onTapLink: (label, href, title) {
        final link = href ?? '';
        if (link.startsWith('cite:')) {
          onCite?.call(int.tryParse(link.substring(5)) ?? 0);
        } else {
          openUrl(context, link);
        }
      },
      styleSheet: MarkdownStyleSheet(
        p: body,
        listBullet: body.copyWith(color: c.text3),
        a: body.copyWith(color: c.blue, decoration: TextDecoration.underline, decorationColor: c.blue),
        strong: body.copyWith(fontWeight: FontWeight.w700, color: c.text),
        em: body.copyWith(fontStyle: FontStyle.italic),
        h1: HubFonts.display(size: size + 2, weight: FontWeight.w700, color: c.text),
        h2: HubFonts.display(size: size + 1, weight: FontWeight.w700, color: c.text),
        h3: HubFonts.display(size: size + 1, weight: FontWeight.w700, color: c.text),
        h4: HubFonts.display(size: size, weight: FontWeight.w700, color: c.text),
        code: HubFonts.mono(size: size * 0.84, color: c.orange).copyWith(backgroundColor: c.surf2),
        codeblockDecoration: BoxDecoration(color: c.codeBg, borderRadius: BorderRadius.circular(10), border: Border.all(color: c.line)),
        codeblockPadding: const EdgeInsets.all(12),
        blockquoteDecoration: BoxDecoration(border: Border(left: BorderSide(color: c.line2, width: 3))),
        blockquote: body.copyWith(color: c.text2),
        tableBody: body.copyWith(fontSize: size - 1),
        tableHead: body.copyWith(fontSize: size - 1, fontWeight: FontWeight.w600),
        tableBorder: TableBorder.all(color: c.line),
        horizontalRuleDecoration: BoxDecoration(border: Border(top: BorderSide(color: c.line))),
        pPadding: const EdgeInsets.only(bottom: 6),
        blockSpacing: 10,
      ),
    );
  }
}

class _MdHighlighter extends SyntaxHighlighter {
  _MdHighlighter(this.c);
  final HubColors c;
  @override
  TextSpan format(String source) => highlightSpan(source, null, c);
}

// ---------------------------------------------------------------- code

final Highlight _hl = Highlight()
  ..registerLanguages({
    'php': langPhp,
    'python': langPython,
    'json': langJson,
    'bash': langBash,
    'diff': langDiff,
    'javascript': langJavascript,
    'yaml': langYaml,
    'markdown': langMarkdown,
    'plaintext': langPlaintext,
  });

Map<String, TextStyle> _hlTheme(HubColors c) => {
      'root': TextStyle(color: c.codeText),
      'comment': const TextStyle(color: Color(0xFF7B8699), fontStyle: FontStyle.italic),
      'quote': const TextStyle(color: Color(0xFF7B8699), fontStyle: FontStyle.italic),
      'keyword': const TextStyle(color: Color(0xFFC792EA)),
      'selector-tag': const TextStyle(color: Color(0xFFC792EA)),
      'literal': const TextStyle(color: Color(0xFFC792EA)),
      'section': const TextStyle(color: Color(0xFFC792EA)),
      'link': const TextStyle(color: Color(0xFFC792EA)),
      'string': const TextStyle(color: Color(0xFFC3E88D)),
      'addition': TextStyle(color: const Color(0xFFC3E88D), backgroundColor: c.green.withValues(alpha: 0.14)),
      'attribute': const TextStyle(color: Color(0xFFC3E88D)),
      'regexp': const TextStyle(color: Color(0xFFC3E88D)),
      'number': const TextStyle(color: Color(0xFFF78C6C)),
      'deletion': TextStyle(color: const Color(0xFFF78C6C), backgroundColor: c.red.withValues(alpha: 0.14)),
      'variable': const TextStyle(color: Color(0xFFF07178)),
      'template-variable': const TextStyle(color: Color(0xFFF07178)),
      'title': const TextStyle(color: Color(0xFF82AAFF)),
      'title.function_': const TextStyle(color: Color(0xFF82AAFF)),
      'name': const TextStyle(color: Color(0xFF82AAFF)),
      'title.class_': const TextStyle(color: Color(0xFFFFCB6B)),
      'type': const TextStyle(color: Color(0xFFFFCB6B)),
      'built_in': const TextStyle(color: Color(0xFFFFCB6B)),
      'meta': const TextStyle(color: Color(0xFF89DDFF)),
      'doctag': const TextStyle(color: Color(0xFF89DDFF)),
      'symbol': const TextStyle(color: Color(0xFF89DDFF)),
      'bullet': const TextStyle(color: Color(0xFF89DDFF)),
      'emphasis': const TextStyle(fontStyle: FontStyle.italic),
      'strong': const TextStyle(fontWeight: FontWeight.w700),
    };

/// Highlighted text; [language] null = guess among the registered languages.
TextSpan highlightSpan(String code, String? language, HubColors c, {double size = 12}) {
  final base = HubFonts.mono(size: size, color: c.codeText, height: 1.55);
  try {
    final result = language == null
        ? _hl.highlightAuto(code, const ['php', 'python', 'json', 'bash', 'diff', 'javascript', 'yaml'])
        : _hl.highlight(code: code, language: language);
    final renderer = TextSpanRenderer(base, _hlTheme(c));
    result.render(renderer);
    return renderer.span ?? TextSpan(text: code, style: base);
  } catch (_) {
    return TextSpan(text: code, style: base);
  }
}

/// `.source-code`: dark, monospaced, scrolls both ways, at most [maxHeight] tall.
class CodeBlock extends StatelessWidget {
  const CodeBlock(this.code, {super.key, this.language = 'php', this.maxHeight = 360});
  final String code;
  final String? language;
  final double maxHeight;

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    return Container(
      constraints: BoxConstraints(maxHeight: maxHeight),
      width: double.infinity,
      decoration: BoxDecoration(color: c.codeBg, borderRadius: BorderRadius.circular(10), border: Border.all(color: c.line)),
      child: Scrollbar(
        child: SingleChildScrollView(
          padding: const EdgeInsets.all(12),
          child: SingleChildScrollView(
            scrollDirection: Axis.horizontal,
            child: SelectableText.rich(highlightSpan(code, language, c)),
          ),
        ),
      ),
    );
  }
}

// ---------------------------------------------------------------- Mermaid

const mermaidUrl = 'https://cdn.jsdelivr.net/npm/mermaid@11.17.2/dist/mermaid.min.js';
const mermaidIntegrity = 'sha384-EOXBFmc3gx5mb+vn0vPvvGqACToJD24hhacX5Yx+8NUUQrHIle/Qi5Bg9o3zKwW2';

/// A JSON value that is safe inside a <script> element: no "<", ">", "&" or line separators survive as such.
String scriptSafeJson(Object? value) => jsonEncode(value)
    .replaceAll('<', r'\' 'u003c')
    .replaceAll('>', r'\' 'u003e')
    .replaceAll('&', r'\' 'u0026')
    .replaceAll('\u2028', r'\' 'u2028')
    .replaceAll('\u2029', r'\' 'u2029');

/// The page the WebView loads: the LLM diagram first, the backup built from retrieved code if it fails.
String mermaidPage(List<String?> candidates, {required bool dark, bool zoom = false}) => '''<!doctype html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1${zoom ? '' : ', maximum-scale=1'}">
<style>html,body{margin:0;padding:0;background:transparent}#d{display:flex;justify-content:center;padding:4px}#d svg{max-width:100%;height:auto}</style>
<script src="$mermaidUrl" integrity="$mermaidIntegrity" crossorigin="anonymous"></script>
</head><body><div id="d"></div><script>
(async function () {
  var candidates = ${scriptSafeJson(candidates)};
  function report(ok, i) { Report.postMessage(JSON.stringify({ ok: ok, index: i, height: document.body.scrollHeight })); }
  if (!window.mermaid) { report(false, -1); return; }
  mermaid.initialize({ startOnLoad: false, theme: ${dark ? "'dark'" : "'neutral'"}, securityLevel: 'strict' });
  for (var i = 0; i < candidates.length; i++) {
    if (!candidates[i]) continue;
    var code = String(candidates[i]).replace(/^\\s*```(?:mermaid)?\\s*/i, '').replace(/\\s*```\\s*\$/, '').trim();
    try {
      var out = await mermaid.render('m' + i, code);
      document.getElementById('d').innerHTML = out.svg;
      report(true, i);
      return;
    } catch (e) {
      var a = document.getElementById('m' + i); if (a) a.remove();
      var b = document.getElementById('dm' + i); if (b) b.remove();
    }
  }
  report(false, -1);
})();
</script></body></html>''';

/// Swappable in widget tests (no WebView there).
typedef DiagramBuilder = Widget Function(BuildContext context, List<String?> candidates, bool zoom, ValueChanged<bool> onResult);

DiagramBuilder diagramBuilder = (context, candidates, zoom, onResult) => _MermaidWebView(candidates: candidates, zoom: zoom, onResult: onResult);

/// The answer's "Architecture Visualization" card.
class DiagramCard extends StatefulWidget {
  const DiagramCard({super.key, required this.candidates});
  final List<String?> candidates;

  @override
  State<DiagramCard> createState() => _DiagramCardState();
}

class _DiagramCardState extends State<DiagramCard> {
  bool? _ok;

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    final source = widget.candidates.firstWhere((x) => (x ?? '').trim().isNotEmpty, orElse: () => '') ?? '';
    return InfoCard(
      accent: c.teal,
      icon: 'tree-structure',
      title: 'Architecture Visualization',
      trailing: [
        if (_ok != false)
          OutlineBtn(
            icon: 'arrows-out',
            label: 'Expand',
            color: c.teal,
            onTap: () => Navigator.of(context).push(MaterialPageRoute(builder: (_) => DiagramPage(candidates: widget.candidates))),
          ),
      ],
      child: _ok == false
          ? Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              const Muted('The diagram could not be drawn here, so this is its Mermaid source:'),
              const SizedBox(height: 8),
              CodeBlock(source, language: null, maxHeight: 260),
            ])
          : diagramBuilder(context, widget.candidates, false, (ok) {
              if (mounted) setState(() => _ok = ok);
            }),
    );
  }
}

class DiagramPage extends StatelessWidget {
  const DiagramPage({super.key, required this.candidates});
  final List<String?> candidates;

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(title: const Text('Diagram')),
        body: Padding(padding: const EdgeInsets.all(8), child: diagramBuilder(context, candidates, true, (_) {})),
      );
}

class _MermaidWebView extends StatefulWidget {
  const _MermaidWebView({required this.candidates, required this.zoom, required this.onResult});
  final List<String?> candidates;
  final bool zoom;
  final ValueChanged<bool> onResult;

  @override
  State<_MermaidWebView> createState() => _MermaidWebViewState();
}

class _MermaidWebViewState extends State<_MermaidWebView> {
  WebViewController? _controller;
  double _height = 160;
  bool _done = false;
  Timer? _timeout;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_controller != null) return;
    final dark = context.hub.dark;
    _controller = WebViewController()
      ..setJavaScriptMode(JavaScriptMode.unrestricted)
      ..setBackgroundColor(Colors.transparent)
      ..setNavigationDelegate(NavigationDelegate(
        // only the page itself: no link inside a diagram may navigate the view
        onNavigationRequest: (r) => r.url.startsWith('about:') || r.url.startsWith('data:') ? NavigationDecision.navigate : NavigationDecision.prevent,
      ))
      ..addJavaScriptChannel('Report', onMessageReceived: (m) {
        final data = mp(jsonDecode(m.message));
        _finish(boolOf(data['ok']), dbl(data['height']));
      })
      ..loadHtmlString(mermaidPage(widget.candidates, dark: dark, zoom: widget.zoom));
    _timeout = Timer(const Duration(seconds: 20), () => _finish(false, null));
  }

  void _finish(bool ok, double? height) {
    if (_done || !mounted) return;
    _done = true;
    _timeout?.cancel();
    setState(() => _height = ((height ?? 160) + 8).clamp(80, 640).toDouble());
    widget.onResult(ok);
  }

  @override
  void dispose() {
    _timeout?.cancel();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final view = WebViewWidget(controller: _controller!);
    if (widget.zoom) return view;
    return SizedBox(
      height: _height,
      child: Stack(children: [
        Positioned.fill(child: view),
        if (!_done) const Center(child: TypingDots()),
      ]),
    );
  }
}

/// `.source-summary`: the index-time one-line description.
class SummaryLine extends StatelessWidget {
  const SummaryLine(this.summary, {super.key});
  final String summary;

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    final text = cleanSummary(summary);
    if (text.isEmpty) return const SizedBox.shrink();
    return Tooltip(
      message: 'Written when the code was indexed by an open code model (Qwen2.5-Coder-3B) and embedded with it to improve search; not reviewed by a person',
      child: Padding(
        padding: const EdgeInsets.only(top: 5),
        child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Padding(padding: const EdgeInsets.only(top: 2), child: Icon(ph('sparkle'), size: 13, color: c.accent)),
          const SizedBox(width: 5),
          Expanded(child: Text(text, style: HubFonts.sans(size: 13, color: c.text2, height: 1.45))),
        ]),
      ),
    );
  }
}
