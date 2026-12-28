#!/bin/bash
# Installs the agent sandbox (G40). Idempotent; run with sudo from ~/pipeline:  sudo bash deploy/sandbox/install.sh
set -euo pipefail
D=$(cd "$(dirname "$0")" && pwd)
command -v bwrap >/dev/null || DEBIAN_FRONTEND=noninteractive apt-get install -y -q bubblewrap
id taskbot >/dev/null 2>&1 || useradd --system --user-group --shell /usr/sbin/nologin --home-dir /nonexistent --no-create-home taskbot
install -d -o root -g root -m 0755 /srv/pipeline-sbx
install -d -o coder -g coder -m 0711 /srv/pipeline-sbx/runs
install -d -o taskbot -g taskbot -m 0700 /srv/pipeline-sbx/cache
install -o root -g root -m 0755 "$D/pipeline-sbx" /usr/local/sbin/pipeline-sbx
install -o root -g root -m 0755 "$D/pipeline-sbx-net" /usr/local/sbin/pipeline-sbx-net
if [ "$(cat /proc/sys/kernel/apparmor_restrict_unprivileged_userns 2>/dev/null)" = 1 ]; then
  install -o root -g root -m 0644 "$D/pipeline-sbx-nested" /etc/apparmor.d/pipeline-sbx-nested
  apparmor_parser -r /etc/apparmor.d/pipeline-sbx-nested
fi
TMP=$(mktemp)
cat > "$TMP" <<'EOS'
# The pipeline worker (coder) starts agent steps in the bubblewrap sandbox as taskbot through this helper only (G40).
# SETENV: the step's credential is passed with sudo --preserve-env (names listed in the run spec), never in a file.
coder ALL=(root) NOPASSWD:SETENV: /usr/local/sbin/pipeline-sbx
EOS
visudo -cf "$TMP" >/dev/null
install -o root -g root -m 0440 "$TMP" /etc/sudoers.d/pipeline-sbx
rm -f "$TMP"
install -o root -g root -m 0644 "$D/pipeline-sbx-net.service" /etc/systemd/system/pipeline-sbx-net.service
systemctl daemon-reload
systemctl enable --now pipeline-sbx-net.service
systemctl restart pipeline-sbx-net.service
echo "sandbox installed: $(bwrap --version), user $(id taskbot)"
