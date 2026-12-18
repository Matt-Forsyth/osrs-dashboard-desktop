# Native desktop shell

Electron owns the window and serves the existing dashboard at `osrs://dashboard/`. Its main process spawns Python with `-B -X utf8` and sends one JSON frame per stdio line. There is no local HTTP service, server launcher, or browser dependency. The renderer is sandboxed and has no Node bridge. It can fetch the dashboard’s known same-origin routes and the pinned public RSMap terrain images. Wiki article links open in the system browser; other popups and navigations are blocked.

## Build locally

From `native/` with Node.js 22.12 or newer:

```sh
npm ci
npm test
npm run package:mac -- arm64 /absolute/path/to/macos-payload
npm run package:win -- /absolute/path/to/windows-payload
```

Prepare these platform-specific payloads with `../scripts/stage_payload.py` using Python 3.11 or newer. The input directory is copied verbatim to Electron’s `resources/payload` (macOS: `.app/Contents/Resources/payload`). It must contain `osrs-dashboard/desktop_bridge.py` and the target’s public resources. Windows requires the x64 embeddable `runtime/python.exe`; macOS uses the staged relocatable `runtime/bin/python3` when present, otherwise `/usr/bin/python3`. Use a matching architecture if you build macOS `x64` instead of `arm64`.

Artifacts appear under `dist/`. On macOS, move **OSRS Dashboard.app** out of the extracted archive and open it. This local build is ad-hoc signed, not Developer ID signed or notarized. On Windows, extract the **entire** ZIP, then double-click **OSRS Dashboard.exe**. It is an unsigned portable build, not a standalone executable or installer; the adjacent resources must stay beside it. Windows x64 can be cross-packaged from macOS, but runtime testing requires Windows.

## Isolated verification

```sh
npm run test:gui                                       # macOS, synthetic bridge
npm run test:gui -- /absolute/path/to/macos-payload      # macOS, real dashboard
node test/packaged-mac.cjs '/path/to/OSRS Dashboard.app'  # macOS, extract ZIP first
```

The GUI smoke tests run a real native window, verify a secure origin, denied permissions and popups, one instance per profile, and no TCP listeners. They also verify that a public map tile loads and remains readable on a canvas. The real-payload test uses an empty RuneLite snapshot directory and checks the rendered map, a local Wiki query, and rejection of an unlinked write. Screenshots are saved under `dist/gui-smoke-*/`.

For an isolated manual launch, pass `--isolated-profile=/absolute/path/to/fresh-directory` to the app executable (or `npm start --`). This redirects Electron storage, Python application data, and RuneLite snapshot lookup into that directory, and disables updates. Start in development with `OSRS_DESKTOP_PAYLOAD=/absolute/path/to/payload npm start -- --isolated-profile=/absolute/path/to/fresh-directory` to choose a staged payload; packaged apps always use their own resources.
