# Private OSRS agent trial router

**Internal testing only.** This is not a public trial, public API, or default endpoint to ship to users. On `fds-ibm`, the router listens only on `127.0.0.1:8793`. Put it behind an authenticated, HTTPS tailnet-only reverse proxy whose access policy permits only the named internal testers. For Tailscale, use **Serve**, never Funnel; grant access to the chosen tailnet HTTPS port only to the tester group and verify that an unauthorized tailnet identity is denied. Do not publish it through Cloudflare, public DNS, a public proxy, or a forwarded port. Do not reuse another proxy's permissive ingress or enable upstream retries on this route.

Tailscale Serve authenticates callers and strips caller-supplied identity headers before adding its own. The loopback router requires exactly one `Tailscale-User-Login` header matching an entry in `OSRS_TRIAL_TAILSCALE_LOGINS` (comma-separated, exact match). Processes on the origin host can forge this header by connecting directly to loopback; do not run the router on an untrusted shared host. The system prompt is not a security boundary. Chat text is sent to NVIDIA, so use test data only (no secrets or player-private data); keep proxy request-body and header logging off.

## Client contract

Configure the OpenAI client with base URL `https://<private-tailnet-host>:<approved-port>/v1` and model `osrs-internal`. The upstream NVIDIA key never goes in the app. The only route is `POST /v1/chat/completions` (exact path, no query). Send uncompressed UTF-8 `application/json` with a single `Content-Length` (no chunked requests, content encoding, or `Expect`). The request is an object containing exactly the required `model` and `messages` plus the optional `stream` and `max_tokens`:

```json
{
  "model": "osrs-internal",
  "messages": [{"role": "user", "content": "How do I train Agility?"}],
  "stream": false,
  "max_tokens": 512
}
```

- `model` must be exactly `osrs-internal`; `stream` must be omitted or JSON `false`; an optional `max_tokens` must be a positive JSON integer and is **ignored**. The server always uses `stream: false` and a 1,024-token generation cap.
- `messages` contains 1–24 objects. Each has exactly `role` and `content`; content is a nonblank string, not an array or other structured input. Roles are `user` and `assistant`, with a final `user` message. One optional **leading** `system` message is validated against the same caps and then dropped for compatibility with the app. The router always supplies its own OSRS system prompt. Any other roles or fields (including tools, tool results, function calls, audio, images, URL, and provider settings) and duplicate JSON keys are rejected.
- Caps: 32 KiB request body, 8 KiB UTF-8 per message, 24 KiB total UTF-8 message text. These are byte caps, not JavaScript string lengths.
- Success is `{"choices":[{"message":{"content":"…"}}]}`. The router never returns provider metadata, tool calls, or reasoning. Invalid input gets a local `4xx`; exhaustion of the local request budget gets `429`; upstream failure (including redirects and provider `429`) gets a generic `502`, or `504` on timeout. Saturated connections are dropped without a response. The app should not auto-retry failures.

## Server settings and limits

- Requires Python 3.9+ with standard-library TLS and a system CA bundle. Upstream is locked to verified HTTPS at `integrate.api.nvidia.com:443/v1/chat/completions`. No redirect following, proxy environment lookup, retry, shell, or app tool execution.
- **`NVIDIA_MODEL`** is mandatory. Set it to the exact NVIDIA Chat Completions catalog ID that the administrator has approved for this internal trial, typically `publisher/model-id`. There is no bundled upstream ID and the request cannot override it. Choose a model that can return nonempty final text within a 1,024-token generation cap and the time budget; reasoning-only replies are rejected. Validate the approved ID during private deployment, not in this checkout.
- **API key:** supply `nvidia-api-key` via systemd `LoadCredential=` (read from `$CREDENTIALS_DIRECTORY`), or `--credential-file /private/path` for an explicitly managed file. Use a protected regular file. Key *values* in the environment, command arguments, code, client settings or logs are not supported. Restart the service after changing the file or model. The router does not log requests, prompts, keys, or upstream error bodies.
- One HTTP request per connection. Four worker slots (including reading client data and writing replies), kernel listen backlog requested at eight, and one process-wide upstream-request bucket (burst four; refills one every five seconds). All validated attempts, including upstream failures, debit the bucket. It resets on restart; it is not a persistent quota or per-user limit.
- Five seconds for client headers/body and a five-second socket write timeout. The upstream socket has a 30-second connect/I/O timeout and the request/response is interrupted at the remainder of a 30-second budget once TLS is established. System DNS and multiple address attempts during connection establishment are controlled by the OS/library and can extend that wall time. The router refuses responses over 64 KiB. Configure ingress timeouts/limits accordingly; a client with a shorter deadline may give up before the router does.

## Suggested Linux unit (example only)

Install `router.py` read-only under `/opt/osrs-agent-trial/`. Give systemd a root-owned, `0600` source file for the credential and replace the example model value below. Keep the existing tailnet setup separate; this unit makes no changes to ingress or DNS. If the deployment restricts egress, allow system DNS resolution and verified TCP 443 to NVIDIA without exposing the listener.

```ini
[Unit]
Description=Private OSRS NVIDIA Chat Completions router
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
ExecStart=/usr/bin/python3 -I -B /opt/osrs-agent-trial/router.py
Environment=NVIDIA_MODEL=publisher/approved-model-id
EnvironmentFile=/etc/osrs-agent-trial/testers.env
LoadCredential=nvidia-api-key:/etc/osrs-agent-trial/nvidia-api-key
DynamicUser=yes
NoNewPrivileges=yes
CapabilityBoundingSet=
PrivateDevices=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
ProtectClock=yes
RestrictSUIDSGID=yes
RestrictNamespaces=yes
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6
LockPersonality=yes
UMask=0077
LimitCORE=0
TasksMax=24
MemoryMax=128M
Restart=on-failure
RestartSec=5s

[Install]
WantedBy=multi-user.target
```

## Local smoke and unit tests

From the repo root:

```sh
python3 -B -m unittest discover -s support/agent-trial -v
```

The suite sends real HTTP requests over a randomly assigned `127.0.0.1` port with fake upstream responses. No API key, NVIDIA traffic, deployment, or tailnet access is needed.
