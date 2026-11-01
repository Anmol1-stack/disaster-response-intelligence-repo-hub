// What index.html shows before / without the server's data: the Ushahidi sample
// cards, incident chips, Repository tab and Test Dataset. The app uses it only
// when the server is older and lacks /api/repos or /api/questions.

const fallbackAbout = <String, dynamic>{
  'short': 'Ushahidi',
  'tagline': 'Open-source crisis-mapping platform',
  'summary':
      'A platform that collects information from the ground during crises and visualizes reports on maps to help responders identify where assistance may be needed.',
  'highlights': [
    {'icon': 'ph-broadcast', 'color': '#60a5fa', 'title': 'Data sources', 'text': 'Incoming reports from SMS, email, social media and web forms.'},
    {'icon': 'ph-clipboard-text', 'color': '#fbbf24', 'title': 'Posts and surveys', 'text': 'Structures collected reports and submitted information.'},
    {'icon': 'ph-map-pin', 'color': '#4ade80', 'title': 'Geolocation and maps', 'text': 'Handles location data and crisis-map functionality.'},
    {'icon': 'ph-git-branch', 'color': '#a78bfa', 'title': 'REST API', 'text': 'Exposes platform functionality through API endpoints.'},
    {'icon': 'ph-shield-check', 'color': '#f472b6', 'title': 'Roles and permissions', 'text': 'Controls user access and permissions.'},
    {'icon': 'ph-flask', 'color': '#2dd4bf', 'title': 'Tests', 'text': 'Supporting tests for repository functionality.'},
  ],
  'flow': [
    {'icon': 'ph-chats-circle', 'color': '#60a5fa', 'title': 'Information collection', 'text': 'Reports arrive from different channels'},
    {'icon': 'ph-funnel', 'color': '#fbbf24', 'title': 'Report processing', 'text': 'Information is organized into posts and surveys'},
    {'icon': 'ph-map-pin', 'color': '#4ade80', 'title': 'Geolocation', 'text': 'Location data is associated with reports'},
    {'icon': 'ph-book-open', 'color': '#a78bfa', 'title': 'Crisis mapping', 'text': 'Reports are displayed for responders to explore'},
  ],
  'significance': [
    'Ushahidi is a large, interconnected PHP codebase. Understanding how its modules, classes, APIs and permissions work together can be challenging for developers who are new to the repository.',
    'This makes it a useful real-world codebase for exploring software architecture, dependencies and the relationships between components.',
  ],
  'sample_questions': [
    {'question': 'Where is an incoming SMS report parsed?', 'short': 'Where is an incoming SMS report parsed?', 'category': 'Data sources', 'icon': 'ph-chat-centered-text', 'color': 'amber'},
    {'question': 'Where is the map pin / post location logic?', 'short': 'Where is the map pin logic?', 'category': 'Maps', 'icon': 'ph-map-pin', 'color': 'green'},
    {'question': 'Where are the V5 API routes for posts defined?', 'short': 'Where are the V5 API routes defined?', 'category': 'REST API', 'icon': 'ph-git-branch', 'color': 'blue'},
    {'question': 'How does the LanguagesController work?', 'short': 'How does the LanguagesController work?', 'category': 'Controllers', 'icon': 'ph-translate', 'color': 'violet'},
    {'question': 'What data source plugins are supported?', 'short': 'What data source plugins are supported?', 'category': 'Integrations', 'icon': 'ph-plugs-connected', 'color': 'teal'},
    {'question': 'How does the system check whether a user has Manage Posts permission?', 'short': 'How are post permissions checked?', 'category': 'Permissions', 'icon': 'ph-shield-check', 'color': 'pink'},
  ],
  'incidents': [
    {'label': 'Empty Twilio SMS reports', 'text': 'SMS reports from Twilio are arriving with an empty message text'},
    {'label': 'Editor cannot update posts', 'text': 'A volunteer with the editor role cannot update posts, the API answers 403'},
    {'label': 'Posts lose their map location', 'text': 'Posts created through the v5 API are missing their map location'},
    {'label': 'Email reports stopped', 'text': 'Email reports are no longer being collected from the mailbox'},
  ],
  'code_map_examples': 'PostRepository, TwilioController',
  'search_examples': [
    'Where is an incoming SMS report parsed?',
    'How does the V5 posts API check permissions?',
    'What does the UpdateUsecase do?',
    'Which data source plugins exist?',
  ],
};

/// The 33-question benchmark as index.html lists it (GET /api/questions shape).
const fallbackQuestions = <String, dynamic>{
  'file': 'eval/questions.json',
  'count': 33,
  'categories': [
    {
      'name': 'Architecture & Contracts',
      'questions': [
        {'question': 'Where is the EntityExists contract defined?'},
        {'question': 'What does EntityExists::exists() define?'},
        {'question': 'Where is verifyEntityLoaded declared abstract and where is it implemented?'},
        {'question': 'What exception is thrown when an entity cannot be found?'},
        {'question': 'How does the system verify that an entity was actually loaded?'},
        {'question': 'Which repository method is used to load an entity before verification?'},
        {'question': 'Where is the actual implementation of verifyEntityLoaded?'},
        {'question': 'Which use cases call verifyEntityLoaded?'},
        {'question': 'Show me how the EntityExists interface is structured.'},
        {'question': 'What happens if the exists() method returns false?'},
      ],
    },
    {
      'name': 'Posts & Usecases',
      'questions': [
        {'question': 'What happens after an entity is loaded in UpdateUsecase?'},
        {'question': 'Where is verifyEntityLoaded implemented and which parts of the system call it?'},
        {'question': 'Show me the code for the UpdateUsecase class.'},
        {'question': 'What dependencies are injected into the UpdateUsecase?'},
        {'question': 'How does the CreateSetPost usecase work?'},
        {'question': 'Show me how a post is updated in the system.'},
        {'question': 'What methods does the PostRepository provide?'},
        {'question': 'How does the system handle fetching entities from the database?'},
        {'question': 'Which classes implement the EntityExists contract?'},
        {'question': 'Explain what the ReadUsecase does.'},
      ],
    },
    {
      'name': 'Security & Permissions',
      'questions': [
        {'question': 'How does the system prevent an unauthorized user from creating a post?'},
        {'question': "Where is the user's role checked when creating a post?"},
        {'question': 'Where is the permission to create a post checked?'},
        {'question': 'How does the system determine which roles can create posts?'},
        {'question': 'How does the system check whether a user has Manage Posts permission?'},
        {'question': 'Show me the code that validates user permissions.'},
        {'question': 'How does the API prevent unauthorized access to usecases?'},
        {'question': 'What happens when a user without permissions tries to update a post?'},
        {'question': 'Explain how roles are assigned to users in the system.'},
        {'question': 'How does the system validate input data before creating a post?'},
      ],
    },
    {
      'name': 'Crisis Onboarding',
      'questions': [
        {'question': 'Where is an incoming SMS report parsed?'},
        {'question': 'Where is the map pin / post location logic?'},
        {'question': 'Where are the V5 API routes for posts defined?'},
      ],
    },
  ],
};
