# DRIH Hub: the mobile app

A Flutter app for iPhone and Android with every feature of the hub's web page. It talks to the
existing FastAPI backend (`rag/app.py`) and needs no backend change. The screens follow the web
UI: same colours (dark and light), fonts (Manrope, Inter, JetBrains Mono), Phosphor icons, cards,
chips and tab order. [FEATURES.md](FEATURES.md) maps every web element to its app screen.

- Package: `com.anmol.drih_hub` on Android; on iOS `com.anmol.drihHub` (iOS bundle ids cannot contain `_`).
- Home-screen name: **DRIH Hub**.
- Tested with Flutter 3.47.9 (Dart 3.13).

## Evaluation day checklist (iPhone 16 Plus)

1. **Install a release build**, not a debug build. A debug build (plain `flutter run`) only works
   while it is started from the Mac; opened later from the home screen, iOS closes it at once.
   With the phone connected and unlocked:

```bash
cd mobile && flutter pub get && flutter run --release
```

2. Install it **at most 7 days before** the evaluation: a free Apple ID (Personal Team) signs
   apps for 7 days only.
3. The phone needs **internet**: the hub server, plus cdn.jsdelivr.net for the Mermaid diagrams.
4. Before you present, open the app → menu → **Settings**:
   - **Wake server**, if you entered the wake link;
   - **Test connection**: every line should be green;
   - enter the **access code** if the server asks for one.
5. Optional: ask one question on **Ask** to check that the server's AI (Groq) answers.

The first-time setup (Flutter, Xcode, signing) is described below; do it a day early.

## Steps on your MacBook

### 1. Install Flutter and Xcode

1. Install Xcode from the Mac App Store and open it once, so it can finish installing its components.
2. Install the command-line tools and accept the licence:

```bash
sudo xcode-select --switch /Applications/Xcode.app/Contents/Developer
```

```bash
sudo xcodebuild -runFirstLaunch
```

3. Install Flutter and CocoaPods with [Homebrew](https://brew.sh). The manual download from
   https://docs.flutter.dev/get-started/install/macos works too.

```bash
brew install --cask flutter
```

```bash
brew install cocoapods
```

4. Check the setup. Android lines may show red if you skip Android, and that is fine:

```bash
flutter doctor
```

**You can skip the iOS Simulator download.** The app runs on your real iPhone. If a build later
stops with *"iOS 18.x is not installed"*, *"iOS 18.x Platform Not Installed"* or *"the iOS
simulator runtime is not available"*, Xcode is missing its iOS platform files. Install them once
with the command below (or in Xcode: Settings → Components → iOS → Get), then build again:

```bash
xcodebuild -downloadPlatform iOS
```

### 2. Connect your iPhone 16 Plus

1. Connect the iPhone to the Mac with a USB-C cable and unlock it.
2. On the iPhone, tap **Trust** and enter your passcode.
3. Open Xcode → Window → Devices and Simulators once, so Xcode sees the phone. Until then the
   Developer Mode switch does not appear on the phone.
4. Turn on Developer Mode on the iPhone: Settings → Privacy & Security → Developer Mode → On.
   The iPhone restarts; after the restart, confirm with **Turn On** and your passcode.

### 3. Sign the app with your free Apple ID (Personal Team)

1. Run this once, so the iOS project files exist:

```bash
cd mobile && flutter pub get
```

2. Open the iOS project in Xcode:

```bash
open ios/Runner.xcworkspace
```

3. In Xcode: Settings → Accounts → **+** → Apple ID, and sign in with your Apple ID.
4. In the project navigator, select **Runner** → target **Runner** → **Signing & Capabilities**.
   Tick *Automatically manage signing*, then set **Team** to *"Your Name (Personal Team)"*.
5. If Xcode says the bundle identifier is not available, change it to something unique, for
   example `com.anmol.drihHub2`.
6. The first time the app starts, the iPhone may block it as an *untrusted developer*. Allow it
   in Settings → General → VPN & Device Management → your Apple ID → Trust.

**The app must be reinstalled every 7 days.** A free Personal Team signs apps for 7 days only.
After that the app stops opening; connect the phone and run `flutter run` again (step 4). Your
settings and access code are kept. A free team can have at most 3 such apps on a device.

### 4. Run it

```bash
cd mobile && flutter pub get && flutter run
```

If more than one device is connected, `flutter run` asks which one to use. You can also list the
devices and pick one:

```bash
flutter devices
```

```bash
flutter run -d <device-id>
```

To keep the app on the phone after you unplug it, install a release build. It is faster, but
still expires after 7 days with a free team:

```bash
flutter run --release
```

### 5. Android

1. Install [Android Studio](https://developer.android.com/studio). In its first-run wizard, let it
   install the Android SDK. Then accept the licences:

```bash
flutter doctor --android-licenses
```

2. On the phone, enable Developer options: Settings → About phone → tap **Build number** 7 times.
   Then turn on Settings → System → Developer options → **USB debugging**.
3. Connect the phone by USB and allow the debugging prompt on the phone.
4. Run it:

```bash
cd mobile && flutter pub get && flutter run
```

To build an installable APK instead (`build/app/outputs/flutter-apk/app-release.apk`):

```bash
flutter build apk --release
```

## First start

The app opens on **Ask** and connects to the default server, `https://13-210-119-136.sslip.io`.
Open the menu → **Settings**:

- **Server URL**: saved on the phone. Use HTTPS. Plain `http://` is accepted only for a
  local-network address (`192.168.x.x`, `10.x.x.x`, `localhost`, `*.local`) while testing. On
  Android this also needs a debug build (`flutter run`); on iOS it uses the local-network exception.
- **Access code**: kept in the iPhone Keychain or Android Keystore (`flutter_secure_storage`) and
  sent as `X-Hub-Token` on every request. If the server answers 401, the app asks for the code.
- **Wake URL** (optional): the live server stops itself when idle. *Wake server* opens this link,
  then checks `GET /healthz` every 5 s until the database is ready (about two minutes).
- **Test connection**: calls `GET /healthz` and `GET /api/stats`. It also checks which optional
  endpoints this server version has (`/api/repos`, `/api/questions`, `/api/scenarios`,
  `/api/investigate`). For Investigate it sends a GET, which a POST-only route answers with 405, so
  nothing runs.

On an older server, missing endpoints (404) are handled without crashing:
- no code-base picker: the app uses the default code base;
- Scenarios and Investigate show a short note;
- Test Dataset shows the 33 questions that the web page lists.

## How the AI calls are protected

`/api/ask`, `/api/explain`, `/api/refactor` and `/api/investigate` use the server's scarce Groq
keys. The app calls them only when you tap, as the web page does:
- Send;
- a sample card;
- a Test Dataset question;
- an incident chip;
- Explain, Suggest refactor or Investigate.

They are never called on screen load or in loops. A test (`test/stage3_test.dart`) opens every
screen and checks that no AI endpoint was called. AI calls show progress and have a **Cancel**
button. Timeouts: 120 s, or 7 min for Investigate with AI. A 429 reply shows *"Busy, try again in
N s"*, with N taken from `Retry-After`.

## Development

```bash
cd mobile
flutter analyze
flutter test
```

The tests run on an iPhone 16 Plus sized screen (430 x 932 points). To run them on the narrower
iPhone 16 (393 x 852):

```bash
flutter test --dart-define=TEST_SCREEN=iphone16
```

- The tests mock HTTP: no server, no AI call. Their JSON fixtures (`test/fixtures/`) were produced
  by running the real backend code; `test/fixtures/README.md` says how.
- `lib/core/`: API client, state, helpers ported from `script.js`, fallback texts from `index.html`.
- `lib/screens/`: one file per web tab, plus Settings.
  The AI Assistants tab (`assistants.dart`) shows how Claude Code, Cursor and Gemini CLI use the
  hub through its MCP server (`rag/hub_mcp.py` in the repository); it needs a server that has
  `GET /api/assistants` (2026-11-01 or later) and shows a note on an older one.
- `lib/widgets/`: cards and chips, evidence cards with their tools, Markdown, code, Mermaid.
- `lib/theme/`: the colour tokens from `style.css` and the icon map.

Notes:
- **Fonts** are bundled in `assets/google_fonts` (SIL OFL), so nothing is downloaded at run time.
- **Phosphor icons** come from the bundled Phosphor font files (`assets/fonts`, MIT). The
  `phosphor_flutter` package (2.1.0, the latest) no longer compiles on current Flutter, because
  `IconData` became a final class. The codepoints are copied from that package.
- **Mermaid diagrams** render in a WebView with `mermaid@11.17.2` from cdn.jsdelivr.net. It uses
  the same Subresource Integrity hash as the web page and `securityLevel: 'strict'`. The diagram
  text is passed as an escaped JSON string, never as HTML. If drawing fails or the phone is
  offline, the app shows the diagram's source.
- **Markdown** from the model is rendered as native widgets: raw HTML is stripped, and links open
  in the browser (http/https only).
