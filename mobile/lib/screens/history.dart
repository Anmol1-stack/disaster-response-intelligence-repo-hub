// History: every question and its summary, saved on this phone (the web page keeps
// the same list in the browser's localStorage), newest first, with Clear.
import 'package:flutter/material.dart';
import 'package:provider/provider.dart';

import '../core/state.dart';
import '../theme/icons.dart';
import '../theme/tokens.dart';
import '../widgets/common.dart';
import '../widgets/rich.dart';

class HistoryScreen extends StatelessWidget {
  const HistoryScreen({super.key});

  Future<void> _clear(BuildContext context, HistoryStore store) async {
    final ok = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('Delete saved history?'),
        content: const Text('Every saved question and summary on this phone is removed.'),
        actions: [
          TextButton(onPressed: () => Navigator.pop(ctx, false), child: const Text('Cancel')),
          FilledButton(onPressed: () => Navigator.pop(ctx, true), child: const Text('Clear')),
        ],
      ),
    );
    if (ok == true) {
      await store.clear();
      if (context.mounted) toast(context, 'History cleared', icon: 'trash');
    }
  }

  @override
  Widget build(BuildContext context) {
    final store = context.watch<HistoryStore>();
    final items = store.items;
    return PagePanel(
      title: 'History',
      pill: Tag('${store.count} saved', big: true),
      headTrailing: OutlineBtn(icon: 'trash', label: 'Clear', tooltip: 'Delete saved history', onTap: items.isEmpty ? null : () => _clear(context, store)),
      subtitle: 'Every question and its summary is saved on this phone and survives a restart.',
      children: [
        if (items.isEmpty) const EmptyState(icon: 'clock-counter-clockwise', text: 'No questions asked yet. Start on the Ask tab.'),
        for (final e in items) Padding(padding: const EdgeInsets.only(bottom: 10), child: _Item(entry: e)),
      ],
    );
  }
}

class _Item extends StatefulWidget {
  const _Item({required this.entry});
  final HistoryEntry entry;
  @override
  State<_Item> createState() => _ItemState();
}

class _ItemState extends State<_Item> {
  bool _open = false;

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    final time = DateTime.tryParse(widget.entry.time)?.toLocal();
    final when = time == null
        ? ''
        : '${time.year}-${time.month.toString().padLeft(2, '0')}-${time.day.toString().padLeft(2, '0')} ${time.hour.toString().padLeft(2, '0')}:${time.minute.toString().padLeft(2, '0')}';
    return Container(
      padding: const EdgeInsets.all(13),
      decoration: BoxDecoration(color: c.surf, borderRadius: BorderRadius.circular(12), border: Border.all(color: c.line)),
      child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        InkWell(
          onTap: () => setState(() => _open = !_open),
          child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Padding(padding: const EdgeInsets.only(top: 2), child: Icon(ph('user'), size: 15, color: c.accent)),
            const SizedBox(width: 8),
            Expanded(
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text(widget.entry.question, style: HubFonts.sans(size: 14.5, weight: FontWeight.w600, color: c.text)),
                const SizedBox(height: 2),
                Text(when, style: HubFonts.sans(size: 11.5, color: c.text3)),
              ]),
            ),
            Icon(ph(_open ? 'caret-down' : 'caret-right'), size: 14, color: c.text3),
          ]),
        ),
        if (_open)
          Container(
            margin: const EdgeInsets.only(top: 10),
            padding: const EdgeInsets.only(top: 10),
            decoration: BoxDecoration(border: Border(top: BorderSide(color: c.line))),
            child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Padding(padding: const EdgeInsets.only(top: 3), child: Icon(ph('robot'), size: 15, color: c.teal)),
              const SizedBox(width: 8),
              Expanded(child: HubMarkdown(widget.entry.answer, size: 14, color: c.text2)),
            ]),
          ),
      ]),
    );
  }
}
