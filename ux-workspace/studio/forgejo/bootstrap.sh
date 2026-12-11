#!/bin/bash
# AetherWorks Studio: first-start bootstrap for the internal Forgejo (research R10, contracts
# section 10). Runs as the container ENTRYPOINT of the pinned rootless image
# (codeberg.org/forgejo/forgejo:15.0.12-rootless):
#
#   entrypoint: ["/usr/bin/dumb-init", "--", "/bin/bash", "/opt/studio/forgejo/bootstrap.sh"]
#
# It replaces the image's docker-setup.sh (which would write a default app.ini first). It is
# non-interactive and offline. Compose mounts this file and app.ini read-only under
# /opt/studio/forgejo/ and the forge-secret volume at $STUDIO_FORGE_SECRET_DIR.
#
#   1. Render app.ini once from the template (generated SECRET_KEY / INTERNAL_TOKEN).
#   2. Migrate the SQLite database.
#   3. First start only (marker absent): start Forgejo on its internal port, then, as a
#      temporary site-admin account whose password exists only in this shell's memory (sent to
#      the local API through curl's stdin config; no site-admin token is ever created):
#        - create the non-admin service user "studio-projects" and the learner account
#          (restricted, max_repo_creation 0, cannot create organizations; generated password);
#        - create orgs "starters" and "learners" owned by the service user (private), each with
#          a read-only team "readers" that contains the learner;
#        - generate the service user's scoped token (repository + organization write, user read);
#        - lock the site-admin account: inactive, login prohibited, password rotated to a value
#          that is discarded. Forgejo refuses to delete its last admin (recorded deviation, M3).
#      The starter repository is seeded by the projects service at its start (T-B13).
#   4. exec forgejo web.
#
# Secrets written (mode 0400, owned by this container's UID 1000): forge-secret/projects-token,
# forge-secret/learner-password, plus the non-secret names service-user and learner-user.
# Nothing secret is printed. Re-running after an interrupted bootstrap is safe: each step checks
# before it creates.
set -euo pipefail
umask 077

APP_INI="${GITEA_APP_INI:-/var/lib/gitea/custom/conf/app.ini}"
TEMPLATE="${STUDIO_FORGEJO_TEMPLATE:-/opt/studio/forgejo/app.ini}"
SECRET_DIR="${STUDIO_FORGE_SECRET_DIR:-/run/studio/forge-secret}"
ROOT_URL="${STUDIO_FORGE_ROOT_URL:-http://127.0.0.1:8788/}"
MARKER="/var/lib/gitea/data/.studio-bootstrap-v1"
GITEA_BIN="/app/gitea/gitea"
SERVICE_USER="studio-projects"
LEARNER_USER="learner"
ADMIN_USER="studio-bootstrap"
SERVICE_SCOPES="write:repository,write:organization,read:user"
API="http://127.0.0.1:3000/api/v1"
ADMIN_PASSWORD=""
SERVER_PID=""
BOOT_INI=""

log() { echo "[forge-bootstrap] $*" >&2; }

# During the bootstrap the CLI and the temporary server use $BOOT_INI (see bootstrap()).
forgejo_cli() { "$GITEA_BIN" -c "${BOOT_INI:-$APP_INI}" "$@"; }

random_secret() { head -c 48 /dev/urandom | base64 | tr -d '=+/\n' | head -c "${1:-32}"; }

prepare_dirs() {  # what the image's docker-setup.sh does, minus its default app.ini
  local custom="${GITEA_CUSTOM:-/var/lib/gitea/custom}" temp="${GITEA_TEMP:-/tmp/gitea}"
  mkdir -p "$HOME" "$custom" "$temp" /var/lib/gitea/data
  chmod 0700 "$HOME" "$custom" "$temp"
}

render_config() {
  if [ -f "$APP_INI" ]; then
    return
  fi
  log "rendering app.ini"
  mkdir -p "$(dirname "$APP_INI")"
  local secret_key internal_token tmp
  secret_key="$("$GITEA_BIN" generate secret SECRET_KEY)"
  internal_token="$("$GITEA_BIN" generate secret INTERNAL_TOKEN)"
  tmp="$APP_INI.tmp"
  sed -e "s|@SECRET_KEY@|${secret_key}|" \
      -e "s|@INTERNAL_TOKEN@|${internal_token}|" \
      -e "s|@ROOT_URL@|${ROOT_URL}|" "$TEMPLATE" > "$tmp"
  if grep -q '@[A-Z_]*@' "$tmp"; then
    log "unrendered placeholder in app.ini"
    exit 1
  fi
  chmod 0600 "$tmp"
  mv "$tmp" "$APP_INI"
}

# curl reads the credentials from stdin (-K -), so they never appear in a process listing.
admin_auth() { printf 'user = "%s:%s"\n' "$ADMIN_USER" "$ADMIN_PASSWORD"; }

# api METHOD PATH [JSON] -> prints the body; fails on HTTP >= 400.
api() {
  local method="$1" path="$2" body="${3:-}" out status
  out="$(mktemp)"
  if [ -n "$body" ]; then
    status="$(admin_auth | curl -sS -K - -o "$out" -w '%{http_code}' -X "$method" \
      -H 'Content-Type: application/json' --data "$body" "${API}${path}")"
  else
    status="$(admin_auth | curl -sS -K - -o "$out" -w '%{http_code}' -X "$method" \
      "${API}${path}")"
  fi
  if [ "$status" -ge 400 ]; then
    log "API $method $path -> HTTP $status: $(head -c 300 "$out" | tr -d '\r\n')"
    rm -f "$out"
    return 1
  fi
  cat "$out"
  rm -f "$out"
}

api_status() {  # api_status PATH -> HTTP status of a GET
  admin_auth | curl -sS -K - -o /dev/null -w '%{http_code}' "${API}$1"
}

user_exists() {
  forgejo_cli admin user list 2>/dev/null | awk 'NR>1 {print $2}' | grep -qx "$1" || return 1
}

write_secret() {  # write_secret NAME VALUE (0400; replaced atomically)
  mkdir -p "$SECRET_DIR"
  local tmp="$SECRET_DIR/.$1.tmp"
  rm -f "$tmp"
  printf '%s' "$2" > "$tmp"
  chmod 0400 "$tmp"
  rm -f "$SECRET_DIR/$1"
  mv "$tmp" "$SECRET_DIR/$1"
}

start_server() {
  "$GITEA_BIN" -c "$BOOT_INI" web >"${GITEA_TEMP:-/tmp/gitea}/bootstrap-web.log" 2>&1 &
  SERVER_PID=$!
  for _ in $(seq 1 240); do
    if curl -fsS -o /dev/null "http://127.0.0.1:3000/api/healthz" 2>/dev/null; then
      return
    fi
    sleep 0.25
  done
  log "forgejo did not become healthy during bootstrap"
  exit 1
}

stop_server() {
  if [ -n "$SERVER_PID" ]; then
    kill "$SERVER_PID" 2>/dev/null || true
    wait "$SERVER_PID" 2>/dev/null || true
    SERVER_PID=""
  fi
}

ensure_org() {  # ensure_org ORG TEAM: private org owned by the service user + read-only team
  local org="$1" team="$2" team_json team_id
  if [ "$(api_status "/orgs/$org")" != "200" ]; then
    api POST "/admin/users/$SERVICE_USER/orgs" \
      "{\"username\":\"$org\",\"visibility\":\"private\",\"repo_admin_change_team_access\":false}" \
      >/dev/null
  fi
  team_json="$(api GET "/orgs/$org/teams/search?q=$team")"
  team_id="$(printf '%s' "$team_json" | tr '{' '\n' | grep "\"name\":\"$team\"" \
    | sed -n 's/.*"id":\([0-9][0-9]*\).*/\1/p' | head -n 1 || true)"
  if [ -z "$team_id" ]; then
    team_json="$(api POST "/orgs/$org/teams" \
      "{\"name\":\"$team\",\"permission\":\"read\",\"includes_all_repositories\":true,\"can_create_org_repo\":false,\"units\":[\"repo.code\"]}")"
    team_id="$(printf '%s' "$team_json" | sed -n 's/^{"id":\([0-9][0-9]*\).*/\1/p')"
  fi
  if [ -z "$team_id" ]; then
    log "could not resolve team $org/$team"
    exit 1
  fi
  api PUT "/teams/$team_id/members/$LEARNER_USER" >/dev/null
}

bootstrap() {
  log "first-start bootstrap"
  # The final config disables HTTP basic auth (so the learner cannot mint API tokens with a
  # password). The temporary bootstrap server needs it for the in-memory admin password, so it
  # runs from a private copy with that one key flipped; the copy is removed afterwards.
  BOOT_INI="${GITEA_TEMP:-/tmp/gitea}/bootstrap-app.ini"
  sed -e 's/^ENABLE_BASIC_AUTHENTICATION = false$/ENABLE_BASIC_AUTHENTICATION = true/' \
    "$APP_INI" > "$BOOT_INI"
  chmod 0600 "$BOOT_INI"
  start_server
  trap stop_server EXIT

  ADMIN_PASSWORD="$(random_secret 32)"
  if ! user_exists "$ADMIN_USER"; then
    forgejo_cli admin user create --username "$ADMIN_USER" --email "$ADMIN_USER@forge.invalid" \
      --admin --password "$ADMIN_PASSWORD" --must-change-password=false >/dev/null
  else  # an interrupted earlier bootstrap: take the account over with a fresh password
    forgejo_cli admin user change-password --username "$ADMIN_USER" \
      --password "$ADMIN_PASSWORD" --must-change-password=false >/dev/null
  fi

  if ! user_exists "$SERVICE_USER"; then
    forgejo_cli admin user create --username "$SERVICE_USER" \
      --email "$SERVICE_USER@forge.invalid" --password "$(random_secret 32)" \
      --must-change-password=false >/dev/null
  fi
  # Temporarily allowed to own new orgs; revoked again below.
  api PATCH "/admin/users/$SERVICE_USER" \
    "{\"source_id\":0,\"login_name\":\"$SERVICE_USER\",\"allow_create_organization\":true,\"max_repo_creation\":-1}" \
    >/dev/null

  local learner_password=""
  if ! user_exists "$LEARNER_USER"; then
    learner_password="$(random_secret 24)"
    forgejo_cli admin user create --username "$LEARNER_USER" \
      --email "$LEARNER_USER@forge.invalid" --password "$learner_password" \
      --must-change-password=false --restricted >/dev/null
  elif [ ! -s "$SECRET_DIR/learner-password" ]; then
    learner_password="$(random_secret 24)"
    forgejo_cli admin user change-password --username "$LEARNER_USER" \
      --password "$learner_password" --must-change-password=false >/dev/null
  fi
  if [ -n "$learner_password" ]; then
    write_secret learner-password "$learner_password"
  fi
  api PATCH "/admin/users/$LEARNER_USER" \
    "{\"source_id\":0,\"login_name\":\"$LEARNER_USER\",\"admin\":false,\"restricted\":true,\"allow_create_organization\":false,\"max_repo_creation\":0}" \
    >/dev/null

  ensure_org starters readers
  ensure_org learners readers
  api PATCH "/admin/users/$SERVICE_USER" \
    "{\"source_id\":0,\"login_name\":\"$SERVICE_USER\",\"allow_create_organization\":false}" \
    >/dev/null

  if [ ! -s "$SECRET_DIR/projects-token" ]; then
    write_secret projects-token "$(forgejo_cli admin user generate-access-token \
      --username "$SERVICE_USER" --token-name "projects-$(date +%s)" \
      --scopes "$SERVICE_SCOPES" --raw | tail -n 1)"
  fi
  write_secret service-user "$SERVICE_USER"
  write_secret learner-user "$LEARNER_USER"

  # M3: no site-admin credential outlives the bootstrap.
  api PATCH "/admin/users/$ADMIN_USER" \
    "{\"source_id\":0,\"login_name\":\"$ADMIN_USER\",\"active\":false,\"prohibit_login\":true}" \
    >/dev/null
  stop_server
  trap - EXIT
  forgejo_cli admin user change-password --username "$ADMIN_USER" \
    --password "$(random_secret 32)" --must-change-password=false >/dev/null
  ADMIN_PASSWORD=""
  rm -f "$BOOT_INI"
  BOOT_INI=""
  date -u +%Y-%m-%dT%H:%M:%SZ > "$MARKER"
  log "bootstrap complete"
}

main() {
  prepare_dirs
  render_config
  forgejo_cli migrate >/dev/null
  if [ ! -f "$MARKER" ]; then
    bootstrap
  fi
  exec "$GITEA_BIN" -c "$APP_INI" web
}

if [ "${1:-}" = "--render-only" ]; then
  prepare_dirs
  render_config
  exit 0
fi
main
