# AetherWorks Studio browser IDE (research R13; contracts §9 networks; constitution VI v1.1.0).
# code-server 4.146.0 (image created 2026-11-20, more than two weeks before the 2026-12-05
# verification, so the R13 fallback 4.145.2 is not needed), pinned by tag and digest.
#
# Contained IDE: workspace = the learner-projects volume only (/workspace); user data,
# extensions dir, generated password and config in its own ide-state volume; no credentials,
# no tokens, no Docker socket; no egress (internal network shared only with the ingress).
# Hardening on top of upstream: setuid/setgid bits stripped and the passwordless sudoers entry
# removed (the integrated terminal cannot escalate); the upstream fixuid entrypoint is not used;
# product.json gets an empty extensionsGallery (an UNSET EXTENSIONS_GALLERY would fall back to
# Open VSX), telemetry off, no link-protection trusted domains.
# Flags (R13): --auth password, --disable-telemetry, --disable-update-check,
# --disable-file-downloads, --disable-proxy. Workspace trust stays ON
# (--disable-workspace-trust is never passed).
#
# Build context: ux-workspace/studio (nothing is copied; see images/ide.Dockerfile.dockerignore).
#   docker build -f images/ide.Dockerfile -t aetherworks-studio/ide:slice-b .
FROM codercom/code-server:4.146.0@sha256:fc708b18f6c613b5a9d00f1d1801e58376d3df9c5b5de77f5c02d67b711f99c9

USER root
RUN set -eu; \
    rm -f /etc/sudoers.d/nopasswd; \
    find / -xdev -type f -perm /6000 -exec chmod a-s {} +; \
    /usr/lib/code-server/lib/node -e ' \
      const fs = require("fs"); \
      const f = "/usr/lib/code-server/lib/vscode/product.json"; \
      const p = JSON.parse(fs.readFileSync(f, "utf8")); \
      p.extensionsGallery = {}; \
      p.enableTelemetry = false; \
      p.linkProtectionTrustedDomains = []; \
      fs.writeFileSync(f, JSON.stringify(p, null, 2));'; \
    mkdir -p /workspace /var/lib/studio/ide-state /opt/aetherworks/ide; \
    chown 1000:1000 /workspace /var/lib/studio/ide-state; \
    chmod 0700 /var/lib/studio/ide-state

# Machine settings are rewritten at every start; user settings are seeded once.
COPY --chmod=0444 <<'EOF' /opt/aetherworks/ide/settings.json
{
  "telemetry.telemetryLevel": "off",
  "update.mode": "none",
  "extensions.autoCheckUpdates": false,
  "extensions.ignoreRecommendations": true,
  "workbench.enableExperiments": false,
  "workbench.settings.enableNaturalLanguageSearch": false,
  "workbench.startupEditor": "none",
  "security.workspace.trust.enabled": true,
  "chat.disableAIFeatures": true,
  "npm.fetchOnlinePackageInfo": false,
  "json.schemaDownload.enable": false,
  "typescript.disableAutomaticTypeAcquisition": true,
  "git.autofetch": false,
  "git.terminalAuthentication": false
}
EOF

COPY --chmod=0555 <<'EOF' /opt/aetherworks/ide/start.sh
#!/bin/sh
set -eu
umask 077
STATE=/var/lib/studio/ide-state
export HOME=/tmp/home
unset PASSWORD HASHED_PASSWORD GITHUB_TOKEN EXTENSIONS_GALLERY
mkdir -p "$HOME" "$STATE/user-data/User" "$STATE/user-data/Machine" "$STATE/extensions"
if [ ! -s "$STATE/password" ]; then
  tmp="$STATE/.password.$$"
  head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n' > "$tmp"
  chmod 0400 "$tmp"
  mv -f "$tmp" "$STATE/password"
fi
tmp="$STATE/.config.$$"
printf 'password: "%s"\n' "$(cat "$STATE/password")" > "$tmp"
chmod 0600 "$tmp"
mv -f "$tmp" "$STATE/config.yaml"
install -m 0600 /opt/aetherworks/ide/settings.json "$STATE/user-data/Machine/settings.json"
[ -e "$STATE/user-data/User/settings.json" ] || \
  install -m 0600 /opt/aetherworks/ide/settings.json "$STATE/user-data/User/settings.json"
# The hardening flags arrive as this script's arguments (ENTRYPOINT below), so they are visible
# in the container's command line (docker inspect; acceptance B22). Any other argument list,
# e.g. an extra Compose "command", is refused rather than passed to code-server.
REQUIRED="--auth password --disable-telemetry --disable-update-check --disable-file-downloads --disable-proxy --disable-getting-started-override"
if [ "$*" != "$REQUIRED" ]; then
  echo "ide: refusing to start: code-server flags must be exactly: $REQUIRED" >&2
  exit 2
fi
exec dumb-init /usr/bin/code-server \
  --config "$STATE/config.yaml" \
  --bind-addr 0.0.0.0:8080 \
  --user-data-dir "$STATE/user-data" \
  --extensions-dir "$STATE/extensions" \
  "$@" \
  /workspace
EOF

USER 1000:1000
WORKDIR /workspace
EXPOSE 8080
ENTRYPOINT ["/opt/aetherworks/ide/start.sh", "--auth", "password", "--disable-telemetry", \
            "--disable-update-check", "--disable-file-downloads", "--disable-proxy", \
            "--disable-getting-started-override"]
