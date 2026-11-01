// About tab: the project, as index.html describes it.
import 'package:flutter/material.dart';

import '../theme/icons.dart';
import '../theme/tokens.dart';
import '../widgets/common.dart';
import 'repository.dart';

const _features = [
  {'icon': 'ph-chat-circle-dots', 'color': '#60a5fa', 'title': 'AI Code Chat', 'text': 'Ask repository-related questions using natural language.'},
  {'icon': 'ph-magnifying-glass', 'color': '#a78bfa', 'title': 'Semantic Search', 'text': 'Find relevant code by meaning, even without knowing exact names.'},
  {'icon': 'ph-file-code', 'color': '#fbbf24', 'title': 'Source References', 'text': 'Connect explanations to relevant repository files and code.'},
  {'icon': 'ph-git-merge', 'color': '#4ade80', 'title': 'Visual Explanations', 'text': 'Present supported code relationships, workflows and diagrams.'},
  {'icon': 'ph-database', 'color': '#38bdf8', 'title': 'Repository Knowledge Base', 'text': 'Search indexed code chunks stored in ChromaDB.'},
  {'icon': 'ph-check-circle', 'color': '#f472b6', 'title': 'Testing and Evaluation', 'text': 'Use automated tests and evaluation scripts to assess system behavior.'},
];

const _pipeline = [
  {'icon': 'ph-folder-open', 'color': '#60a5fa', 'title': 'Code ingestion', 'text': 'Collect PHP source files and markdown documentation from the Ushahidi repository.'},
  {'icon': 'ph-scissors', 'color': '#a78bfa', 'title': 'Chunking and extraction', 'text': 'Extract code structure and split source files into searchable chunks.'},
  {'icon': 'ph-code', 'color': '#fbbf24', 'title': 'Embedding generation', 'text': 'Sentence Transformers convert code chunks into vector representations.'},
  {'icon': 'ph-database', 'color': '#38bdf8', 'title': 'Vector storage', 'text': 'Store embeddings and metadata in ChromaDB.'},
  {'icon': 'ph-funnel', 'color': '#f472b6', 'title': 'Retrieval and ranking', 'text': 'Retrieve relevant code chunks and rank them according to the question.'},
  {'icon': 'ph-brain', 'color': '#4ade80', 'title': 'Answer generation', 'text': 'The LLM generates a grounded explanation using the selected context.'},
  {'icon': 'ph-layout', 'color': '#fb923c', 'title': 'Visual response', 'text': 'Display the answer, source references and supported visualizations in the UI.'},
];

class AboutScreen extends StatelessWidget {
  const AboutScreen({super.key});

  @override
  Widget build(BuildContext context) {
    final c = context.hub;
    final body = HubFonts.sans(size: 14.5, color: c.text, height: 1.6);
    Widget step(String icon, Color color, String title, String text, {bool last = false}) => Container(
          padding: const EdgeInsets.only(bottom: 16, top: 2),
          margin: EdgeInsets.only(bottom: last ? 0 : 16),
          decoration: BoxDecoration(border: last ? null : Border(bottom: BorderSide(color: c.line))),
          child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Icon(ph(icon), size: 22, color: color),
            const SizedBox(width: 14),
            Expanded(
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text(title, style: HubFonts.sans(size: 15, weight: FontWeight.w600, color: c.text)),
                const SizedBox(height: 4),
                Text(text, style: HubFonts.sans(size: 13.5, color: c.text2, height: 1.45)),
              ]),
            ),
          ]),
        );
    return ListView(padding: const EdgeInsets.fromLTRB(12, 8, 12, 32), children: [
      Container(
        padding: const EdgeInsets.fromLTRB(18, 24, 18, 24),
        decoration: BoxDecoration(color: c.panel, borderRadius: BorderRadius.circular(16), border: Border.all(color: c.line)),
        child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          Text('ABOUT OUR PROJECT', textAlign: TextAlign.center, style: HubFonts.sans(size: 12, weight: FontWeight.w700, color: c.text2).copyWith(letterSpacing: 2)),
          const SizedBox(height: 16),
          Icon(ph('cpu'), size: 46, color: const Color(0xFFFBBF24)),
          const SizedBox(height: 12),
          Text('Disaster Response Intelligence Repo Hub', textAlign: TextAlign.center, style: HubFonts.display(size: 27, weight: FontWeight.w800, color: c.text, height: 1.2)),
          const SizedBox(height: 12),
          Text('An AI-powered repository onboarding assistant that helps developers explore, understand and navigate complex codebases using natural language.',
              textAlign: TextAlign.center, style: HubFonts.sans(size: 15, color: c.text2, height: 1.6).copyWith(fontStyle: FontStyle.italic)),
          const SizedBox(height: 18),
          const Wrap(alignment: WrapAlignment.center, spacing: 8, runSpacing: 8, children: [
            Tag('Retrieval-Augmented Generation', big: true),
            Tag('Code Intelligence', big: true),
            Tag('AI Developer Assistant', big: true),
          ]),
          Divider(color: c.line, height: 40),
          const SectionTitle('What is this project?', top: 0),
          Text('Disaster Response Intelligence Repo Hub is an AI-powered chatbot designed to help developers understand large and unfamiliar codebases. It uses Retrieval-Augmented Generation (RAG) to search repository code, retrieve relevant information and generate context-based explanations with source references.', style: body),
          const SizedBox(height: 12),
          Text('Instead of manually searching through thousands of lines of PHP code, developers can ask questions in plain English and receive understandable explanations about classes, methods, dependencies and workflows.', style: body),
          const SizedBox(height: 20),
          Container(
            padding: const EdgeInsets.all(18),
            decoration: BoxDecoration(color: c.surf, borderRadius: BorderRadius.circular(14), border: Border.all(color: const Color(0x663B82F6))),
            child: Column(children: [
              step('chat-text', const Color(0xFF60A5FA), 'Ask in natural language', 'For example: "Where is an incoming SMS report parsed?"'),
              step('magnifying-glass', const Color(0xFF4ADE80), 'Retrieve relevant code', 'The system searches the indexed Ushahidi repository to find relevant source chunks.'),
              step('lightbulb', const Color(0xFFFBBF24), 'Understand the answer', 'The AI generates an explanation grounded in the retrieved context, with source references.', last: true),
            ]),
          ),
          const SectionTitle('Key Features & How it Works', top: 36),
          for (final f in _features) GridCard(item: f),
          const SizedBox(height: 18),
          Muted('The Retrieval-Augmented Generation (RAG) pipeline workflow', size: 14.5),
          const SizedBox(height: 14),
          const FlowCards(items: _pipeline, steps: true),
        ]),
      ),
    ]);
  }
}
