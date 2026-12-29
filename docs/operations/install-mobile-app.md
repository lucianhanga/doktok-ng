# Install DokTok NG as an app on Android & iPhone (#1120)

DokTok NG ships a web app manifest (`display: standalone`), icons, an iOS standalone meta setup and a
small app-shell service worker (`/sw.js`). When installed from a **secure context** and launched from
the home-screen icon, it runs **standalone** — without the browser address bar or tab bar — and respects
iPhone safe areas.

## Why a home-screen bookmark opens in the browser

A manifest alone is not enough. Home-screen icons fall back to opening a normal browser tab when:

1. **Plain HTTP (`http://192.168.x.x`) is used.** `http` on a LAN IP is not a secure context, so Chrome
   cannot install a PWA or generate an Android WebAPK. Use **HTTPS** (or `localhost` via an SSH tunnel).
2. **HTTPS uses a self-signed certificate that the phone does not fully trust.** Android Chrome only
   generates a standalone WebAPK (and shows *Install app*) when the site's certificate chains to a
   trusted CA. If the certificate warning was bypassed ("Advanced → Proceed"), Android Chrome treats
   the origin as untrusted and *Add to Home screen* creates a plain URL shortcut that opens Chrome with
   its address bar.
3. **You used a browser bookmark shortcut instead of "Install app" / "Add to Home Screen".**
   Android Chrome shows **Install app** in its menu only when PWA criteria are met; otherwise it offers
   **Add to Home screen** (shortcut mode). iPhone Safari uses the Home Screen icon and
   `apple-mobile-web-app-capable=yes` — it opens standalone only when launched from that Home Screen
   icon, never from an in-Safari bookmark.

## HTTPS / certificate options on LAN

- **Self-signed LAN certificate (current default Caddy setup):** download the public root CA from
  `http://<server>/doktok-root-ca.crt` (or `.pem`) served by Caddy. **MITM warning:** `:80` is plain
  HTTP, so a LAN attacker can substitute `rootCA.crt` on the download. Treat the download as
  untrusted transport ONLY: before installing/trusting it, compare the certificate's **SHA-256
  fingerprint** on the phone's certificate install screen with the one printed by
  `deploy/generate-selfsigned-certs.sh` (`SHA256 Fingerprint=AA:BB:...`, also saved in
  `<CERT_DIR>/rootCA.fingerprint.txt`), obtained **out of band** (SSH session/console to the server,
  or a second trusted channel — never from the same HTTP page or download response):
  ```bash
  ssh user@<server> openssl x509 -in <CERT_DIR>/rootCA.crt -noout -fingerprint -sha256
  ```
  If even one hex pair differs, do NOT install the profile.
  - **Android:** Settings → Security → Encryption & credentials → Install a certificate → **CA
    certificate**, then install `rootCA.crt`. Note: Android Chrome may still apply its own WebAPK
    rules for user-installed CAs; if *Install app* is still not offered on your Android version, use a
    publicly trusted HTTPS domain (next section) for a true WebAPK install.
  - **iPhone:** install the CA profile via Settings → Profile Downloaded, then enable full trust under
    Settings → General → About → **Certificate Trust Settings**. Safari *Add to Home Screen* respects
    `apple-mobile-web-app-capable` once served over a trusted HTTPS origin.
- **Publicly trusted certificate without exposing the service to the internet:** point a subdomain of
  a domain you own (e.g. on Cloudflare) at the LAN IP or via Cloudflare Tunnel and use ACME DNS-01
  (Caddy `tls` DNS challenge). The server stays private on your LAN while Chrome gets a publicly valid
  certificate — *Install app* then produces a real WebAPK.
- **Local CA (Milestone lab alternative):** `DOKTOK_SITE_ADDRESS` + Caddy `tls internal` — requires
  distributing and trusting Caddy's local root CA on every device.

## Installing

### Android (Chrome)
1. Open the **HTTPS** URL of your DokTok server.
2. Confirm the lock icon shows a trusted connection (no certificate warning).
3. Menu (⋮) → **Install app** (or **Add to Home screen** → confirm install).
4. Launch **DokTok** from the launcher icon. Verify the Android task manager shows it as a separate
   window (no Chrome address bar).

Long-press the installed DokTok home-screen icon on Android (Chrome PWA) to open the **Search** (`/#/search`) or **History** (`/#/history`) manifest shortcuts directly inside the standalone app window. iOS Safari does not surface PWA manifest shortcuts, so iPhone/iPad users open those views from the Overview tiles instead.

### iPhone / iPad (Safari)
1. Open the HTTPS URL in **Safari** (not an in-app webview).
2. Tap **Share** → **Add to Home Screen** (enable *Open as Web App* on newer iOS versions) → **Add**.
3. Launch **DokTok** from the Home Screen icon. The status bar overlays the top header area using
   `black-translucent` + `env(safe-area-inset-top)` so the app header never sits under the clock.

## In-app Back behavior

The app pushes internal history entries for open layers so system Back steps back **inside** the app:

| Open layer | Back closes it to… |
| --- | --- |
| Document detail (`DocumentDetail`) | The screen/tab underneath (Documents list, Favorites, KG, Overview…), keeping loaded pages and scroll state (no list refetch). |
| Full-screen document preview modal (`DocumentPreviewModal`, opened from "Expand") | The document detail view underneath. |
| Phone Conversations view (Simple full-mode list / Advanced drawer) | The chat transcript. |
| Phone chat bottom sheet (Sources / Document preview sheet) | The chat transcript (sheet and right-rail state closed cleanly). |
| Nothing open (root view) | Previous in-app section in hash history; at the root entry, the OS closes/minimizes the standalone window. |

The service worker **never** intercepts or caches `/api/*`, `/health`, `/ready`, non-`GET` requests or
cross-origin requests, so authenticated API data and live chat streams always go straight to the network.
Navigations are network-first and only fall back to the cached HTML shell when offline; hashed
`/assets/*` bundles are cached for offline startup.
