# Desktop updates

## Electron integration

The main process calls `startUpdates({ app, dialog, install })`, using `updates/updater.cjs` and the adjacent config. A packaged app checks once on launch; Settings can request another check. Development and isolated test profiles don't reach the update service. The renderer cannot select an archive, URL, or installation path.

On Windows, the updater automatically downloads a matching ZIP into private staging and checks its size and SHA-256 against the pinned Ed25519 manifest. **Restart and install** runs the bundled installer and relaunches the app; **Later** leaves the current installation unchanged. The installer verifies the extracted archive bytes, waits for the old process to exit before replacement, and retains the previous installation. The Start Menu shortcut **OSRS Dashboard - Repair and Launch** can recover an interrupted swap. Character data remains outside the installation. On macOS, releases are Developer ID–signed and notarized, but the app still downloads updates for manual installation.

Versions through 0.1.4 can only download/open an update. On Windows, install the complete ZIP from the latest public release once to get the replacement helper, and keep the app and its adjacent files in the extracted `OSRS Dashboard` folder. On macOS, use `OSRS Dashboard.app` from a writable location. Platform code signing is distinct from the update manifest signature; the updater does not disable OS trust prompts or require privilege elevation.

## Build configuration

The checked-in configuration enables public GitHub Releases. No Tailscale/local host or GitHub credentials are required for released apps. For a separate, private deployment, put the **public** key in a separate build-input JSON file and set `OSRS_UPDATE_CONFIG` to its absolute path when packaging; never package the private key. No runtime fallback is attempted if the selected source is unavailable.

Private GitHub repo, via Tailscale (example IP; substitute the actual mirror):

```json
{
  "enabled": true,
  "source": "tailscale",
  "mirrorBase": "http://100.64.10.20:8080/osrs-dashboard-desktop/",
  "publicKeySpkiBase64": "<canonical base64 of the DER Ed25519 SPKI public key>"
}
```

The base must be a canonical URL with a literal IPv4 address in `100.64.0.0/10`, optional non-default port, and trailing slash; no names, credentials, query, fragments, dot segments, or redirect hops. HTTP is allowed only in this mode. HTTPS is supported at a literal IP if the ordinary Node trust chain and IP certificate validation pass. The range check alone does not establish that the peer is on your tailnet. Bind the mirror to the intended Tailscale interface or otherwise restrict it with Tailscale ACLs/firewall rules; don't expose it publicly or proxy it away from the tailnet. The signing key authenticates update content, regardless of network route. The client cannot detect a server withholding releases or replaying an older signed release that is still newer than the running app. Use a new version for every different payload; never re-sign modified artifacts under an existing version. Key rotation requires distributing a build with the new pin; plan a manual migration if a key is lost or compromised.

Public GitHub repo only:

```json
{
  "enabled": true,
  "source": "github",
  "mirrorBase": null,
  "publicKeySpkiBase64": "<canonical base64 of the DER Ed25519 SPKI public key>"
}
```

The client checks `https://api.github.com/repos/Matt-Forsyth/osrs-dashboard-desktop/releases/latest` without a token. The API request does not follow redirects. Asset requests start at that repository's canonical HTTPS download URLs and allow at most three HTTPS redirects to `release-assets.githubusercontent.com` or `objects.githubusercontent.com` only. A GitHub-private release cannot be fetched through this mode.

## Release inputs (both sources)

1. Set the packaged app version to stable `MAJOR.MINOR.PATCH`, with decimal components of at most nine digits and no leading zeros. Create the corresponding `vMAJOR.MINOR.PATCH` tag, e.g. `v1.2.3`, in `Matt-Forsyth/osrs-dashboard-desktop`. Do not publish this update channel as a draft or prerelease.
2. Produce final signed platform artifacts **before** calculating sizes and digests. Windows: `.exe`, `.msi`, or a portable `.zip`; macOS: `.dmg` or `.zip` containing the application. Use one asset per supported platform/architecture: `win32` and `darwin` with `x64` or `arm64`; `darwin` may also use `universal` as a fallback. Exact architecture wins over universal. Use simple ASCII filenames, preferably letters/digits/hyphens/periods, unique case-insensitively and no path segments. Each final binary must be between 1 byte and 1 GiB inclusive. Use actual uploaded filenames, not GitHub auto-generated source archives.
3. Create `update-manifest.json` as UTF-8 without a BOM (up to 32 KiB). All and only the fields shown below are allowed. Add an entry like the example for every artifact. Set `size` to the actual byte count (integer), `sha256` to the lowercase 64-digit SHA-256 hex of the exact final artifact, and `url` to the exact canonical GitHub URL with `encodeURIComponent(name)` at the end. Use that canonical URL even for a private repo served by the Tailnet mirror; the mirror downloads are mapped separately by the client.

```json
{
  "schema": 1,
  "repo": "Matt-Forsyth/osrs-dashboard-desktop",
  "version": "1.2.3",
  "assets": [
    {
      "platform": "win32",
      "arch": "x64",
      "name": "OSRS-Dashboard-Setup-1.2.3.exe",
      "url": "https://github.com/Matt-Forsyth/osrs-dashboard-desktop/releases/download/v1.2.3/OSRS-Dashboard-Setup-1.2.3.exe",
      "size": 12345678,
      "sha256": "<replace with actual SHA-256>"
    }
  ]
}
```

4. With a trusted Ed25519 signing key kept outside the checkout and artifact bundle, derive the public pin and produce the **raw binary 64-byte detached signature** `update-manifest.sig` over the exact manifest bytes. For a PEM private key at the supplied path, these Node commands print the pin and sign locally (Bash syntax). Do not reformat the manifest, change its line endings, or encode the signature after signing.

```sh
node -e 'const c=require("node:crypto"), f=require("node:fs"); const key=c.createPrivateKey(f.readFileSync(process.argv[1])); if(key.asymmetricKeyType!=="ed25519") throw new Error("Ed25519 key required"); console.log(c.createPublicKey(key).export({format:"der",type:"spki"}).toString("base64"))' /path/outside/repo/signing-key.pem
node -e 'const c=require("node:crypto"), f=require("node:fs"); const [keyPath, manifest, signature]=process.argv.slice(1); const key=c.createPrivateKey(f.readFileSync(keyPath)); if(key.asymmetricKeyType!=="ed25519") throw new Error("Ed25519 key required"); f.writeFileSync(signature,c.sign(null,f.readFileSync(manifest),key),{flag:"wx"})' /path/outside/repo/signing-key.pem update-manifest.json update-manifest.sig
```

5. Attach the platform artifacts, `update-manifest.json`, and `update-manifest.sig` to the same GitHub release. Public mode requires that release to be GitHub's latest stable release. For private mode, deploy the **same unmodified GitHub release assets** to the static Tailscale server through trusted CI/ops, not the client. Copy artifacts into the versioned directory before switching the metadata pair at the root:

```text
<mirrorBase>/update-manifest.json       Exact bytes attached to the GitHub release
<mirrorBase>/update-manifest.sig        Exact raw detached signature
<mirrorBase>/v1.2.3/<artifact-name>     Exact released file, for each target
```

Here `<mirrorBase>` denotes the configured directory (including its single trailing slash). Serve 200 responses with the file bytes and no redirects, login web pages, or transforms. Keep published versioned artifacts immutable; disable stale caching for the two root metadata files. Deploy in a way that minimizes mismatched manifest/signature reads during cutover; if requests straddle a cutover, the client fails closed and retries on a later launch. A private-repo token, if needed to populate the mirror, belongs only to CI/ops.

## Verification

From the repo root: `node --test updates/updater.test.cjs`. Tests generate an ephemeral Ed25519 key, serve mock responses for the GitHub and mirror paths, and stage inert files. The OS provenance test for the host platform checks real file metadata. Before enabling for users, test a packaged build on both platforms against the deployed distribution endpoint, including opening the signed/notarized installer or archive on a real Downloads filesystem.
