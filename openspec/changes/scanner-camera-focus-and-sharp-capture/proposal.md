# Proposal: Scanner camera focus control and sharp still capture

GitHub: #1395

## Why

The PWA live phone scanner (`PhoneScanner`) currently opens the environment camera with resolution ideals only and captures every page by drawing the live `<video>` preview onto a canvas. Without autofocus control, point-of-interest refocus, or manual focus-distance access, close-up text pages often stay soft, and auto-capture triggers on corner stability alone while focus is still hunting. Relying on the low-resolution preview frame also throws away the sensor's higher-resolution still-photo capability on browsers that support it.

## What Changes

- Request continuous autofocus when the live viewfinder camera opens on tracks that report focus-mode support, and let tapping the viewfinder image request focus at the tapped point (point-of-interest focus when supported, otherwise single-shot or re-armed autofocus fallback). Reflect focus state in the existing viewfinder footer status without adding vertical height and never block manual shutter while focusing or on unsupported devices.
- Add a compact `AF`/`MF` toggle beside `Auto` in the viewfinder footer plus an inline manual focus-distance slider shown only when the active track reports manual focus and a valid focus-distance range. Derive slider bounds/steps from device capability min/max/step, apply changes to the running track without restarting the stream, release focus lock back to continuous AF on toggle-off/retake/close, and hide cleanly on unsupported browsers such as iOS WebKit.
- Capture stills with the browser's camera still-photo capture capability when available and supported by the track, falling back automatically to the current video-canvas frame on absence or error without interrupting the scan session.
- Gate auto-capture on text-edge sharpness convergence inside the detected page quad after corner stability within a bounded settle window (pure, unit-testable convergence reducer; never auto-shoot a blurry page on corners alone). Manual shutter is never blocked by low sharpness; low-sharpness manual captures show a non-blocking review hint wired into the existing `Retake` and `Keep & next page` actions.
- Preserve the existing perspective-crop 1800 px PDF long-edge cap, rotation and Original/Enhanced/B&W filters, WASM matrix `delete`-in-`finally` hygiene, 40 MB upload guard, and the native `<input capture="environment">` camera-app fallback when the live viewfinder is unavailable (e.g. non-HTTPS context or camera failure).

## Capabilities

### New Capabilities
- None

### Modified Capabilities
- `mcp-and-scanner-integrations`: Adds live-viewfinder autofocus/tap-refocus, capability-gated manual focus control, still-photo capture with preview fallback, and sharpness-aware auto-capture with a non-blocking manual review hint alongside the existing scanner detection, filters and upload guard.

## Impact

- UI only (`apps/ui`): `PhoneScanner.tsx` (viewfinder footer controls, tap-to-focus target on `.scan-viewfinder` with `object-fit: contain` coordinate mapping, capture routing and review-screen blur hint), pure camera focus/capture helpers in a focused module (e.g. `apps/ui/src/cameraFocus.ts`), sharpness scoring + pure sharpness-convergence state in `apps/ui/src/documentScan.ts`, and compact footer/slider styling in `apps/ui/src/styles.css` using existing tokens.
- Browser capability surface only: uses track focus constraints (`focusMode`, `focusDistance`, `pointsOfInterest` via capability probing and runtime constraint application) and still-photo capture when exposed by the browser/track. No new npm dependencies, no backend/API/SQL migrations, no worker or background job changes, no egress change.
- Device/browser coverage: Android Chrome typically exposes continuous/manual focus and sometimes still-photo capture; iOS Safari/WebKit generally exposes neither focus-mode nor manual distance constraints, so `AF`/`MF` and distance controls hide automatically while sharpness-gated auto-capture, still-capture fallback and preview fallback continue to work. Live in-app viewfinder still requires HTTPS secure context on both platforms.
- Tests: unit tests for focus capability reading, constraint mapping, letterboxed tap mapping and still-capture fallback; unit tests for sharpness scoring (Mat cleanup verified) and the pure sharpness-convergence reducer; component tests in `PhoneScanner.test.tsx` with mocked `MediaStreamTrack` capabilities and still-photo capture. Manual verification on an Android phone (Chrome over HTTPS) and an iPhone (Safari on iOS 18.4+ recommended).

## Out of scope

- Native Expo mobile app (`apps/mobile`) scanner changes — this change targets the PWA `PhoneScanner` overlay only.
- Optical zoom controls, exposure/white-balance controls, flash/torch control, or changes to the existing 1800 px crop cap, filters, PDF writer or 40 MB upload guard.
- Server-side focus/blur rejection during ingestion, backend camera APIs, or removing the native camera-app fallback.

## Production rollout (user executes, never agent)

User-only production rollout after PR merge (UI is served via the caddy build):
`cd /opt/doktok && git pull --ff-only origin main && docker compose -f docker-compose.prod.yml up -d --no-deps --build caddy`

Manual verification requires HTTPS secure context for the live viewfinder on both Android Chrome and iOS Safari (iOS 18.4+ recommended). On iOS WebKit, manual focus controls auto-hide because the browser exposes no focus-distance capability, while sharpness-gated auto-capture and capture fallback apply.
