# ReplyOps on a self-hosted Hermes in Docker

<!-- SPDX-License-Identifier: MIT -->

This guide runs ReplyOps inside a real Hermes Agent, with the real Hermes WebUI (ReplyOps
extension) and the read-only ReplyOps sidecar, all under Docker Compose. Every operator
command is `hermes replyops ...`, run inside the real Hermes. Nothing is ever sent.
Evidence from a full run: [evidence/phase-2-5-real-hermes.md](evidence/phase-2-5-real-hermes.md).

The definition lives in `workshops/090-prompt-evolution-lab/deploy/hermes-docker/`:

| File | Purpose |
|---|---|
| `compose.yaml` | Project `replyops-hermes`: services `hermes`, `webui`, `replyops-sidecar` (and a build-only `hermes-agent-base`) |
| `Dockerfile` (+ `Dockerfile.dockerignore`) | Derived image on top of the unchanged Hermes Agent image |
| `rootfs/` | Wrappers in `/opt/replyops/bin`, the `litellm-forward` s6 service, the `05-replyops-provision` boot script |
| `webui-requirements.txt` | Hash-locked WebUI dependency (`pyyaml`) |
| `config-examples/` | `accounts.json` and `operators.json` examples |
| `runtime-config/` | Your own copies (git-ignored), mounted read-only |

## Design

- **Two pinned upstream images, built locally.** `hermes-agent-base` builds
  `external/hermes-agent` unchanged (tag `replyops/hermes-agent-base:710fa8a`); the derived
  image `replyops/hermes-replyops:dev` adds ReplyOps. The only change to upstream files is a
  CRLF-to-LF pass over the s6 service files, needed because a Windows checkout gives the
  extensionless s6 files CRLF line endings and s6-rc then refuses to compile them.
- **DSPY_UNAVAILABLE is closed by a worker environment, not by changing Hermes's.** Hermes's
  sealed Python (`/opt/hermes/.venv`) stays untouched. The lab's own `uv.lock` is installed with
  `uv sync --frozen` into `/opt/replyops/venv`. The PersonaDesk plugin setting `replyops_python`
  names that interpreter. When it is set, `hermes replyops` parses its arguments in Hermes, then
  hands the command to `python -I -m replyops.worker` as one JSON object on standard input. The
  object holds the schema, profile, ReplyOps home, ledger path and arguments, and never the
  operator. The worker runs the same `cli.dispatch`, so every gate, approval and refusal code is
  unchanged. The operator is still the worker's OS account (`os_principal()`, the euid). Why this
  design:
  - Hermes's dependency set stays as upstream pinned it.
  - The learning stack stays exactly as the lab locked it.
  - No identity crosses the process boundary.
- **Operators are Linux users in the container.** The users are `alice` (10001), `bob` (10002)
  and `carol` (10003), all in group `hermes`. Each has their own Hermes home,
  `~<op>/.hermes` (the operator's Linux home) on volume `operator-homes`. Hermes keeps its install lock and config
  owner-only and refuses group-writable profile folders, so one shared Hermes home cannot serve
  several Linux users. Only two things are shared:
  - the ReplyOps home `/var/lib/replyops` (volume `replyops-home`), a set-group-ID 2770 folder
    owned by `hermes:hermes`;
  - one job ledger per profile, `/var/lib/replyops/state/<profile>.db`, chosen by the new
    `state_db` plugin setting.

  In a set-group-ID home ReplyOps writes 2770 folders and 0660 files. Everywhere else it is
  owner-only, as before. There is no identity override.
- **Network.** `webui` and `replyops-sidecar` join the `hermes` service's network namespace.
  Only the WebUI is published, on the host at `127.0.0.1:8897`. The sidecar listens on
  `127.0.0.1:8767` inside the namespace. The s6 service `litellm-forward` (socat, as user
  `hermes`) listens on `127.0.0.1:4000` and forwards to `host.docker.internal:4000`, the host's
  LiteLLM proxy. ReplyOps's loopback/http rule for `litellm_endpoint` is unchanged: the forwarder
  makes the endpoint loopback. The host proxy is never rebound or restarted.
- **Secrets.** `LITELLM_MASTER_KEY` and `HERMES_WEBUI_PASSWORD` come from your shell at `up`
  time and become compose secrets under `/run/secrets/`. They are not in the image,
  `docker inspect`, a Hermes config or a `.env` file.
  - The `hermes` wrapper exports the key for ReplyOps's own LiteLLM calls.
  - The Hermes agent's model gets it per request through `providers.litellm.key_cmd`
    (`cat /run/secrets/litellm_master_key`). `model.key_env` does not work here: an operator's
    gateway multiplexes that operator's profiles and then reads credentials only from each
    profile's `.env` scope, not from the process environment.
  - Every user in the container can read the secret file (mode 0444). The container is the
    trust boundary: all its users are operators.
- **Read-only sidecar.** It runs as `alice` with `read_only: true`. It sees the ReplyOps home
  read-only, plus only `state/` mounted writable (a volume `subpath`), because a SQLite WAL
  reader must be able to create `-shm`. It has no secrets and serves GET only, behind token-v1.

## Bring-up

Run from the repository root (Git Bash shown; PowerShell works the same with `$env:`). Use
Docker Desktop with the Linux engine.

```sh
# 1. Your authorization config (git-ignored), from the examples:
mkdir -p workshops/090-prompt-evolution-lab/deploy/hermes-docker/runtime-config
cp workshops/090-prompt-evolution-lab/deploy/hermes-docker/config-examples/*.json \
   workshops/090-prompt-evolution-lab/deploy/hermes-docker/runtime-config/
# 2. Optional: the 20-ticket helpdesk sample at workshops/090-prompt-evolution-lab/artifacts/hf-helpdesk
#    (git-ignored; see HELPDESK_TICKETS.md). It is mounted read-only at /data/hf-helpdesk.
# 3. Secrets in this shell only (never echo them):
export LITELLM_MASTER_KEY=...        # from your own secret store
export HERMES_WEBUI_PASSWORD=...
DC="docker compose -f workshops/090-prompt-evolution-lab/deploy/hermes-docker/compose.yaml"
$DC --profile build build hermes-agent-base    # once; long (Hermes's own image)
$DC up -d --build
docker logs replyops-hermes 2>&1 | grep replyops-provision   # wait for "exited 0" (~3-4 min first boot)
```

On first boot, `05-replyops-provision` creates profiles `ro-demo` and `ro-helpdesk` in each
operator's Hermes home with Hermes's own CLI. For each one it:

- links and enables the PersonaDesk plugin;
- sets human-gated memory and skills, and turns off the curator and background review;
- points the model at the forwarder, with `key_cmd`;
- sets `replyops_home`, `state_db` and `replyops_python`, then `replyops: true` last.

A marker file makes it run once per profile.

## Using it

```sh
export MSYS_NO_PATHCONV=1   # Git Bash only: keep container paths as typed
$DC exec -u alice hermes hermes -p ro-helpdesk replyops --help
$DC exec -u alice hermes hermes -p ro-helpdesk replyops import \
    /data/hf-helpdesk/tickets.csv --mapping /data/hf-helpdesk/mapping.json
$DC exec -u alice hermes hermes -p ro-helpdesk replyops draft <dataset> --thread <id> \
    --program triage_reply --lm litellm/claude-sonnet-5.5
$DC exec -u bob   hermes hermes -p ro-helpdesk replyops review <job> --draft-hash <h> --decision approve
```

Run a second operator's step with `-u bob` or `-u carol`. The fictional fixtures are under
`/opt/multi-lora/workshops/090-prompt-evolution-lab/fixtures/`. Changing `runtime-config/accounts.json`
requires `hermes replyops config-pin` (two operators for a `fictional_demo` flip).

**Agent turns.** `hermes chat` attaches to a gateway. The image's s6 gateway serves only the
`hermes` user's `/opt/data` home, so an operator who wants to chat first starts their own
gateway in their own home. Each gateway uses about 350 MB, so start one only when needed:

```sh
$DC exec -d -u alice hermes hermes gateway run --no-supervise
$DC exec -u alice hermes hermes -p ro-helpdesk chat -q "..." --format stream-json --max-turns 8
```

Without it, `chat` fails with `Gateway inaccessible: profile_mismatch`.

**WebUI.** Open `http://127.0.0.1:8897/`, sign in with `HERMES_WEBUI_PASSWORD`, grant the proxy
consent, then click ReplyOps. The panel reads the profile named by `REPLYOPS_PROFILE` (default
`ro-helpdesk`). To switch profiles, run `REPLYOPS_PROFILE=ro-demo $DC up -d replyops-sidecar`,
which recreates only the sidecar.

To script the same check with `curl`:

1. `POST /api/auth/login` to get the session cookie.
2. `POST /api/extensions/sidecar-proxy-consent` with `{"id":"replyops","approved":true}`.
3. `GET /api/extensions/replyops/sidecar/v1/<view>` with the headers `Origin`,
   `Referer: http://127.0.0.1:8897/` and `Sec-Fetch-Site: same-origin`. Without them the proxy
   answers 403 "Cross-origin mismatch".

Send the provenance headers only on the GETs. A consent POST that carries them was refused
("Session expired").

**Stop and clean up.** `$DC down` keeps the volumes. `$DC down -v` deletes every Hermes home,
the registry and ledgers, and the WebUI state.

## Known limits

- The host's Copilot-backed LiteLLM proxy **drops system messages**. A probe through the
  forwarder with a system message "reply PINEAPPLE" got a normal answer from both
  `claude-sonnet-5.5` and `claude-haiku-5.5`. Hermes agents therefore run without their system
  prompt (SOUL, tool guidance, plugin context). They still see the tool schemas and call tools.
  The ReplyOps `pre_tool_call` guard still blocks ungranted tools, because enforcement is a
  hook, not a prompt. ReplyOps's DSPy programs put their instructions in the user turn and are
  unaffected.
- With a real generator LM, converting the 20-ticket helpdesk sample ends in
  `CONVERSION_EMPTY`: the distinctiveness gate rejects every candidate. The gates are not
  weakened. Learning flows were proven on the fictional `ro-demo` fixture instead.
- The WebUI logs a `/health` request every 2 s from the Docker gateway address (Docker
  Desktop's port probe); harmless.
