# DokTok NG mobile (React Native / Expo)

The mobile client (epic #769). Android first, iOS later. Same spartan dark UI as the web app.

## Prerequisites (one-time)

| Tool | Why | Install |
|---|---|---|
| pnpm | JS deps | already used by the repo |
| Android Studio | bundles the Java runtime (JBR) gradle needs | `brew install --cask android-studio` (retry on flaky downloads) |
| JDK 17 (Temurin) | the build's `compileKotlin` toolchain requires exactly Java 17 (JBR 21 does NOT satisfy it) | `brew install --cask temurin@17` |
| Android SDK (cmdline) | adb, emulator, avdmanager | see below |

The native Android app needs a Java runtime; macOS ships none. Android Studio's bundled JBR runs
gradle itself (`JAVA_HOME`), while the Kotlin compile toolchain wants JDK 17 specifically —
gradle auto-detects it under `/Library/Java/JavaVirtualMachines` once installed, and downloads it
itself only as a fallback (foojay.io, which a locked-down network may block).

### SDK command-line tools (no IDE wizard needed)

```bash
mkdir -p ~/Library/Android/sdk/cmdline-tools
cd /tmp && curl -fL --retry 3 -o cmdtools.zip \
  "https://dl.google.com/android/repository/commandlinetools-mac-13114758_latest.zip"
cd ~/Library/Android/sdk/cmdline-tools && unzip -q /tmp/cmdtools.zip && mv cmdline-tools latest
```

### Environment (put in `~/.zshrc`)

```bash
export JAVA_HOME="/Applications/Android Studio.app/Contents/jbr/Contents/Home"
export ANDROID_HOME=~/Library/Android/sdk
export PATH="$JAVA_HOME/bin:$ANDROID_HOME/platform-tools:$ANDROID_HOME/emulator:$ANDROID_HOME/cmdline-tools/latest/bin:$PATH"
```

### SDK packages + the virtual device

```bash
yes | sdkmanager --licenses
sdkmanager "platform-tools" "platforms;android-36" "emulator" "system-images;android-36;google_apis;arm64-v8a"
# (Apple Silicon: the arm64-v8a image above; Intel: use x86_64 instead)
echo "no" | avdmanager create avd -n doktok -k "system-images;android-36;google_apis;arm64-v8a" -d "pixel_7"
```

Flaky-network note: if a big package fails with a TLS/decrypt error, just rerun `sdkmanager` for
the missing piece - it resumes.

## App dependencies (standalone - intentionally NOT in the pnpm workspace)

React Native needs React 19 while `apps/ui` is on React 18; one workspace would leak React 19
types into the UI build. So:

```bash
make mobile-install        # = cd apps/mobile && pnpm install --ignore-workspace
```

## Run on the Android emulator

```bash
make mobile-emulator-start     # boot the AVD (detached; status: make mobile-emulator-status)
make mobile-run                # build + install the dev client on the EMULATOR (first time / native changes)
make mobile-start              # Metro in dev-client mode (hot-reload for everything JS)
```

The emulator reaches the backend as `http://10.0.2.2:8000` by default (the special Android
emulator alias to the host's loopback, so it also works when the backend binds `127.0.0.1`).

## Backend URL (`EXPO_PUBLIC_BACKEND_URL`) and HTTPS

`src/config.ts` resolves the backend base URL in this order:

1. `EXPO_PUBLIC_BACKEND_URL` environment variable (e.g. `EXPO_PUBLIC_BACKEND_URL=https://doktok.example.com pnpm start`).
2. `expo.extra.backendUrl` from `app.json` when it is a non-empty, non-loopback URL (no `backendUrl` is
   hardcoded in `app.json` anymore, so it cannot mask the emulator default).
3. Platform dev default: Android `http://10.0.2.2:8000`, iOS `http://127.0.0.1:8000` (or the Expo dev
   server host IP from `expoConfig.hostUri` on non-standard platforms).

For USB-tunnelled devices (`adb reverse tcp:8000 tcp:8000`, set up by `make mobile-tunnels`) the phone
itself is `127.0.0.1`, not `10.0.2.2` — start Metro with
`EXPO_PUBLIC_BACKEND_URL=http://127.0.0.1:8000 pnpm start` (or use `make mobile-start` after exporting
it). For a phone on Wi-Fi/LAN, run the backend reachable on the LAN (`DOKTOK_BIND_HOST=0.0.0.0`) and set
`EXPO_PUBLIC_BACKEND_URL` explicitly.

**HTTPS recommended, release cleartext blocked:** release builds keep
`android:usesCleartextTraffic="false"` and a scoped `network_security_config.xml` (generated on
prebuild by `plugins/withNetworkSecurityConfig.js`) with `base-config cleartextTrafficPermitted="false"`.
Plain HTTP is permitted ONLY to `127.0.0.1`, `localhost` and `10.0.2.2` (local USB tunnel / emulator
loopback); arbitrary LAN IPs such as `192.168.x.x` cannot use HTTP in release. For LAN/release use the
DokTok HTTPS endpoint and install its self-signed root CA (served at `/doktok-root-ca.crt`) on the
device — the network security config trusts user-installed CA certificates for HTTPS:

```bash
curl -fLo /tmp/doktok-root-ca.crt http://<backend-host>:8000/doktok-root-ca.crt
# Install /tmp/doktok-root-ca.crt as a trusted CA on Android/iOS, then:
EXPO_PUBLIC_BACKEND_URL=https://<backend-host>:8000 pnpm start
```

## Run on a physical phone (USB cable)

No LAN/firewall needed - everything goes through `adb reverse` tunnels:

```bash
make mobile-deploy             # build + install on the USB PHONE (auto-detects it, ensures adb reverse tcp:8000+8081)
EXPO_PUBLIC_BACKEND_URL=http://127.0.0.1:8000 make mobile-start  # or run `pnpm start` with that env
```

`mobile-deploy` is the one-command phone loop (also after native dependency changes); JS-only
changes need no redeploy - Metro hot-reloads.

Phone prep (once): Settings -> About phone -> tap Build number 7x -> Developer options -> USB
debugging; accept the RSA prompt on first connect.

## What the app does today (M1+)

- **Login** (tenant + user). Credentials are saved in the OS keystore; on emulators without a
  lock screen (where the Android keystore silently fails) it falls back to AsyncStorage - either
  way you log in once.
- **Documents**: full-width accordion tiles (collapsed: bold title + acquire/doc dates + status
  badge; tap to expand for category, tags, counts, features, open) OR a 2-column thumbnail grid
  (toggle next to search). First-page thumbnails everywhere (ingest-generated WebP).
- **Search**: title box + complex filters - token chips with AND completions (from
  `/tokens/suggest`, document counts, floating overlay), category dropdown, status, needs
  attention / unidentifiable switches, tag chips.
- **Document detail**: Content (rendered markdown, selectable for copy) / Entities / Activity
  tabs, per-page thumbnails, "view PDF" / "view searchable" inline viewer (native PDFium,
  zoom buttons +-/%), share.
- **Scan**: ML Kit camera scanning -> page review (reorder/delete, auto-persisted to
  `scan-session.json` with a Resume/Discard prompt after an interrupted session) -> streamed PDF
  assembled page-by-page on disk -> upload with progress and job-linked ingestion tracking (#775,
  #1231, #1233). Page JPEGs and the manifest are cleaned up on delete / confirmed upload / Discard.
- **Chat**: threads with streamed answers and citations that open the source document (#776).
- **Insights**: phone-adapted word cloud, categories, and cluster list (#778).
- **Activity**: the activity feed, plus a read-only DRP view for admins (#779).
- **Notes & tags**: document notes and tag badges with tap-to-filter (#777).

## Layout

- `App.tsx` — navigation container + bottom tabs (Documents / Scan / Chat / Insights / Activity),
  gated by auth
- `src/theme.ts` — design tokens mirroring `apps/ui/src/styles.css`
- `src/config.ts` — backend URL resolution (`EXPO_PUBLIC_BACKEND_URL`, `extra.backendUrl`, dev defaults)
- `src/navigation/linking.ts` — `doktok://` deep links (`documents/detail/:id`, `documents/pdf/:id`,
  `documents/list`, `chat/threads`, `chat/thread/:threadId` (`new` for a new chat), `scan`, `insights`,
  `activity`); bottom tabs use `backBehavior="history"` so Android Back returns to the previous tab.
- `src/api/` — typed API client (`client.ts`) plus per-surface modules (auth, documents,
  document-detail, chat, insights, activity, notes, drp, features)
- `src/auth/AuthContext.tsx` — token + credentials in SecureStore (AsyncStorage fallback)
- `src/components/` — DocumentTile, DocumentGridCard, SearchFilters, TokenInput, AuthImage,
  FeatureBadges, TagChip, MarkdownText
- `src/screens/` — DocumentsStack (list -> detail -> PDF viewer), LoginScreen, ScanScreen,
  PdfViewerScreen, ChatStack (threads + streaming), InsightsScreen, ActivityScreen
- `metro.config.js` — aliases Node's `punycode` to the userland package (markdown-it on RN)

## Troubleshooting

- **"Unable to locate a Java Runtime"** from gradlew: `JAVA_HOME` isn't set in that shell - export
  it (see Environment) and retry.
- **"Cannot find a Java installation matching: {languageVersion=17}"**: the Kotlin toolchain needs
  JDK 17 (JBR 21 is not accepted) - `brew install --cask temurin@17`, then rerun. If it tried to
  auto-download from foojay.io and failed, that is the network blocking the fallback; the brew
  install is the fix.
- **"SDK location not found"** from gradle: `ANDROID_HOME` isn't set in that shell. The repo keeps
  `apps/mobile/android/local.properties` (gitignored, machine-local) with
  `sdk.dir=<your SDK path>` so builds work without the env var - create it with your path if
  missing.
- **Emulator starts but the screen stays black**: it is still booting; wait for
  `adb shell getprop sys.boot_completed` = `1`.
- **App can't reach the backend on a physical device**: host firewall blocks inbound - use the
  emulator instead (everything stays on the Mac).
- **Reset the emulator**: `adb emu kill`, then start it again (or `emulator -avd doktok -wipe-data`).
