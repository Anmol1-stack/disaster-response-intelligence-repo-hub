import 'package:flutter/material.dart';

import '../widgets/common.dart';

/// Placeholder until this screen is built in a later stage.
class AboutScreen extends StatelessWidget {
  const AboutScreen({super.key});
  @override
  Widget build(BuildContext context) => const PagePanel(title: 'About', children: [EmptyState(icon: 'info', text: 'This screen comes in the next stage of the app.')]);
}
