#!/usr/bin/env bash
# Initial install on the dedicated support origin, after staging as an operator.
set -euo pipefail
umask 077
if [[ $(id -u) != 0 || $# != 1 ]]; then
  printf '%s\n' 'Run as root with the private staging directory.' >&2
  exit 2
fi
stage=$1
source_file="$stage/receiver.py"
presence_file="$stage/presence_receiver.py"
unit_file="$stage/osrs-support-ingest.service"
secret_file="$stage/ingest-secret"
for path in "$source_file" "$presence_file" "$unit_file" "$secret_file"; do
  [[ -f "$path" && ! -L "$path" ]] || { printf '%s\n' 'Missing or invalid staged file.' >&2; exit 2; }
done
dest=/etc/osrs-support-ingest/ingest-secret
unit=/etc/systemd/system/osrs-support-ingest.service
if [[ -e "$dest" || -e "$unit" || -e /opt/osrs-support-ingest/receiver.py || -e /opt/osrs-support-ingest/presence_receiver.py ]]; then
  printf '%s\n' 'An installation already exists; stop and review the upgrade separately.' >&2
  exit 2
fi
python3 -c 'from pathlib import Path; import re,sys; v=Path(sys.argv[1]).read_bytes(); assert re.fullmatch(rb"[A-Za-z0-9_-]{32,256}\n?",v),"The staged credential does not match the expected format"' "$secret_file"
install -d -o root -g root -m 0755 /opt/osrs-support-ingest
install -d -o root -g root -m 0700 /etc/osrs-support-ingest
install -o root -g root -m 0644 "$presence_file" /opt/osrs-support-ingest/presence_receiver.py
install -o root -g root -m 0644 "$source_file" /opt/osrs-support-ingest/receiver.py
install -o root -g root -m 0600 "$secret_file" "$dest"
systemd-analyze verify "$unit_file"
install -o root -g root -m 0644 "$unit_file" "$unit"
systemctl daemon-reload
systemctl enable --now osrs-support-ingest.service
curl -fsS --max-time 5 http://127.0.0.1:8791/healthz
