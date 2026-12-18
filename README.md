# OSRS Dashboard Desktop

An unofficial, account-neutral desktop dashboard for Old School RuneScape. The app opens its own window. It does not launch a browser or listen on a web port: the window and local dashboard backend communicate over a private process pipe.

## RuneLite setup

Install [Character Snapshot](https://runelite.net/plugin-hub/show/character-snapshot) from RuneLite’s Plugin Hub. Leave its save folder at the default. Log into the character you want to link and open the bank once to capture it. The dashboard reads the character name from the snapshot; it never asks for an OSRS password. The first valid, newest snapshot links the app to that character. Switching RuneLite accounts does not mix their goals, snapshots, or history into the linked profile.

Install [Gilded Spade Sync](https://runelite.net/plugin-hub/show/gilded-spade-sync) too if you want its faster updates. Both desktop apps detect it automatically and read the matching character on the same machine; the Gilded Spade website isn't required. Character Snapshot still provides account linking, verified map location, and fallback data. Open the full bank to capture bank contents. [RuneLite's Plugin Hub warns](https://raw.githubusercontent.com/runelite/plugin-hub/master/plugins/gilded-spade-sync) that Gilded Spade Sync itself sends your IP address to a third party.

Click the picture next to your character name to select a PNG, JPEG, or WebP. The new profile picture stays on this device.

**Settings** shows the installed version and can check for GitHub updates manually. Support reports start off and remember your choice on this device. The setting does not send anything by itself: review the exact report and confirm each send separately. This report contains selected structured character progress, items and app diagnostic counters—not passwords, account IDs, raw RuneLite logs, your avatar or saved history. Reports are sent through Cloudflare to Forsyth Development only after explicit confirmation. See [the receiver documentation](support/origin/README.md) for storage and retention.

Goals, profile, and activity history live in `%LOCALAPPDATA%\OSRS Dashboard` on Windows and `~/Library/Application Support/OSRS Dashboard` on macOS. To relink, close the app and back up the entire app data directory before launching it with a fresh export from a different character. The desktop edition starts with separate local settings from the previous Mac app. It does not include that app’s private chat service.

## Development

Run `python3 -B -m unittest discover -s tests -v`. The bridge tests use isolated, synthetic snapshots and do not open a TCP port. Public terrain tiles and GE pricing use their public endpoints; account snapshots and history are processed locally. The working tree must never contain a release-signing private key or tracked account data.

Use `scripts/stage_payload.py` to prepare a platform-specific payload for the desktop packager. Provide a public-data-only OSRS Wiki SQLite mirror (`--wiki`) and a platform-specific relocatable Python 3.14 runtime (`--runtime`). The Wiki mirror and runtime are release inputs, not checked into Git. The Windows input is the pinned `python-3.14.11-embed-amd64.zip` from python.org; the stage script checks its SHA-256. For Apple Silicon, use an arm64 relocatable Python (for example one installed by `uv python install 3.14.11`) and pass its runtime root, the parent of `bin`.

```sh
python3 scripts/stage_payload.py --target win32 --runtime /path/to/python-3.14.11-embed-amd64.zip --wiki /path/to/wiki.db --output /path/to/new-windows-payload
python3 scripts/stage_payload.py --target darwin --runtime /path/to/relocatable-python --wiki /path/to/wiki.db --output /path/to/new-macos-payload
```

See [native build instructions](native/README.md), [release and update instructions](updates/README.md), and `NOTICE.txt` for data and asset credits. Install v0.1.5 once from the complete Windows ZIP to upgrade from older versions. On Windows, **Restart and install** applies the verified GitHub update and reopens the app. Mac builds still download updates for manual installation. No GitHub login or separate host is needed.

## Agent chat

Use **Settings → Agent provider** to select OpenAI, Anthropic, or GitHub Copilot. For OpenAI and Anthropic, choose the API base URL and model, and enter your provider key. A key is encrypted on this device and must be re-entered when moving to a different endpoint. Loopback HTTP is supported for a local OpenAI-compatible provider without a key. For GitHub Copilot, sign in with the official Copilot CLI and use an available Copilot model; the app does not contact an arbitrary Copilot URL or accept a Copilot token in Settings.

Only the text you send and the conversation history go to the selected provider. The agent does not attach RuneLite exports, account data, profile information, or local files, and it cannot run tools or commands.
