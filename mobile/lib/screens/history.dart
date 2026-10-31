import 'package:flutter/material.dart';

import '../widgets/common.dart';

/// Placeholder until this screen is built in a later stage.
class HistoryScreen extends StatelessWidget {
  const HistoryScreen({super.key});
  @override
  Widget build(BuildContext context) => const PagePanel(title: 'History', children: [EmptyState(icon: 'info', text: 'This screen comes in the next stage of the app.')]);
}
