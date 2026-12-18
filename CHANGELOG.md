# Changelog

## [Unreleased]

### Added
- Restored text-only OSRS chat with configurable OpenAI and Anthropic endpoints, encrypted API keys, and GitHub Copilot sign-in.
- Added an optional private NVIDIA trial route for internal test builds; public builds do not select it by default.

## [0.1.5]

### Added
- Added opt-in online presence with a private count of active app sessions and no attached character data.

### Changed
- Added Windows in-place installation for signed GitHub updates via **Restart and install**. Install this version once from the complete release ZIP if upgrading from an older app. macOS installation remains manual.
- Replaced the desktop icons with the square OSRS DB runestone artwork.

## [0.1.4]

### Changed
- Removed the Route Map introduction and Data coverage block; routing controls and status feedback are unchanged.
- Remembered the support diagnostics opt-in across restarts without sharing reports automatically.

## [0.1.3]

### Added
- Added Settings with the installed version and an on-demand signed GitHub update check.
- Added off-by-default, preview-first support reports with explicit confirmation and a write-only receiver.

## [0.1.2]

### Added
- Added a clickable profile picture that lets each linked character choose a local image; there is no remote upload.
- Automatically reads the local Gilded Spade Sync feed on both desktop platforms when installed, while retaining Character Snapshot for identity, verified map location, and fallbacks.

## [0.1.1]

### Changed
- Switched both apps to public GitHub Releases for update checks and downloads, without a Tailscale host.

## [0.1.0]

### Added
- Account-neutral Windows and macOS desktop builds, with RuneLite character discovery and local goals, route map, Wiki, and activity history.
- An isolated desktop message bridge that serves the application without a browser or listening web server.
- Automatic version checks with signed Git release manifests and verified update downloads for both apps; installation requires confirmation.
