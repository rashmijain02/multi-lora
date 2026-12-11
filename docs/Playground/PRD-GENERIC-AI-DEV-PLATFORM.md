# Product Requirements Document (PRD): Enterprise AI Development & Demo Platform

## 1. Document Metadata & Executive Summary

| Field | Value |
| :--- | :--- |
| **Document Title** | Enterprise AI Development & Demo Platform (Closed-Perimeter Vibe-Coding & Demo Platform) |
| **Document ID** | `PRD-AI-DEVPLAT-001` |
| **Version** | `1.0` (Baseline — Delivered Local Closed-Perimeter Lab + Cloud Production Blueprint) |
| **Date** | `2026-12-05` |
| **Audience** | Product Management, Engineering Leadership, Platform Engineering, Security & Compliance, Executive Stakeholders |
| **Primary Entrypoint** | Single-Origin Web Workspace Shell (Web UX BFF) |
| **Core Stack** | Web UX BFF (Node.js / TypeScript) · Coder · OpenCode · code-server · Forgejo · LiteLLM · Demo Studio · PostgreSQL 16 |

### 1.1 Vision
Deliver a **browser-only, closed-perimeter AI engineering and demo innovation platform** where product builders, solutions engineers, and developers can discover existing interactive prototypes, run live demos in zero-dependency rehearsal mode, and build or extend applications with frontier AI coding agents—**without exposing source code, credentials, or unmanaged LLM endpoints outside the enterprise boundary**.

### 1.2 What the Platform Is
The **Enterprise AI Development & Demo Platform** combines three traditionally fragmented workflows into a single, governed web application:
1. **Agent-First Cloud Engineering**: A browser-native AI coding agent (OpenCode) paired side-by-side with a full web IDE (`code-server`), running inside ephemeral, non-root, air-gapped developer workspaces.
2. **Centralized Demo Catalog & Live Demo Studio**: A unified internal showcase combining curated interactive demos with automatic discovery of team repositories from the internal Git server, offering one-click live rehearsal execution and one-click AI-assisted extension.
3. **Governed Closed-Perimeter AI & DLP Gateway**: A single reverse-proxy Backend-for-Frontend (BFF) enforcing external Git data-loss prevention (DLP), paired with a centralized LiteLLM gateway that routes all AI inference exclusively to approved enterprise cloud model endpoints with zero prompt retention.

### 1.3 Why It Exists
Organizations adopting agentic AI coding ("vibe-coding") and rapid customer prototyping face a recurring tension: moving fast with public AI tools creates severe IP leakage and shadow-AI compliance risk, while locking down developer laptops stalls velocity and causes teams to repeatedly rebuild the same demos in silos. This platform resolves that tension by keeping **code, execution, Git transport, and AI inference strictly inside a closed network perimeter** while providing a zero-setup, one-click browser experience.

---

## 2. Problem Statement & Objectives

### 2.1 Core Problems Addressed
1. **Shadow AI & Unmanaged Model Risk**: Engineers pasting proprietary code into consumer AI tools or configuring personal API keys bypasses enterprise data-handling agreements, auditability, and spend controls.
2. **Demo Duplication Across Teams**: Solutions engineers and product teams routinely rebuild similar industry prototypes from scratch because there is no central, searchable catalog of live, runnable, and forkable internal demos.
3. **Slow & Fragile Environment Setup**: Onboarding a new builder to run a multi-service demo or configure an AI coding agent with IDE tooling, local databases, and external SaaS tenants takes hours or days and fails during live rehearsals.
4. **IP & Source-Code Exfiltration Risk**: Allowing unmanaged laptops direct SSH access, external `git clone`/`push`, or unrestricted outbound container internet access creates avoidable lateral-movement and source-code exfiltration paths.
5. **Unbounded AI Token Spend**: Agentic coding loops can rapidly consume inference budgets without centralized per-user visibility and hard monthly budget caps.

### 2.2 Strategic Objectives
- **O1 — Zero-Setup Browser Onboarding**: Enable any authorized builder to open a single URL and reach a ready-to-code AI agent, web IDE, and runnable Demo Studio with zero local CLI tools, SSH keys, or API keys.
- **O2 — Closed-Perimeter Source & Egress Control**: Terminate all user traffic at one Web UX BFF, block external Git Smart-HTTP transport from developer laptops, and isolate workspace containers/pods on internal-only networks with zero direct internet egress.
- **O3 — Governed Multi-Model AI Routing**: Route 100% of agentic coding calls through a central LiteLLM gateway using logical capability tiers backed exclusively by approved enterprise cloud AI endpoints, with prompt/completion logging disabled.
- **O4 — Discover, Rehearse, and Extend Demos in One Click**: Eliminate redundant demo engineering by surfacing curated and auto-discovered repositories in a unified Demo Catalog with isolated local rehearsal mode and instant project-scoped AI agent sessions.
- **O5 — Local-to-Cloud Architectural Parity**: Validate the full closed-perimeter topology locally via Docker Compose on developer/lab hosts (Linux and Windows) while maintaining clean portability to managed Kubernetes (e.g., Private AKS) and enterprise SSO/OIDC in production.

---

## 3. Target Personas & Core User Journeys

### 3.1 Personas

| Persona | Primary Goals | Key Constraints |
| :--- | :--- | :--- |
| **Product Builder / Solutions Engineer** | Discover existing demos, rehearse live scenarios reliably, and rapidly customize or vibe-code new prototypes with an AI agent. | Needs zero local setup, no external SaaS tenant fragility, and seamless handoff from Demo Catalog to coding agent/IDE. |
| **Platform Administrator** | Operate workspaces, Git, Demo Studio, and the AI gateway reproducibly; manage model tiers, templates, and budgets. | Must enforce network isolation, secret hygiene, and repeatable verification gates across local lab and cloud environments. |
| **Security & Compliance Reviewer** | Verify closed-perimeter isolation, external Git DLP enforcement, zero browser secret storage, zero prompt retention, and safe diagnostics. | Requires testable, deterministic policy controls and honest separation between locally verified controls and planned cloud controls. |
| **Executive Stakeholder / Sponsor** | Evaluate live product concepts in a realistic interactive environment and understand platform adoption and AI spend posture. | Needs reliable, zero-setup live demos with clearly labeled simulated data and transparent FinOps governance. |

### 3.2 Core User Journeys

1. **Discover & Rehearse a Live Demo**
   - Builder opens the single-origin Web Workspace Shell and switches to **Demo Catalog**.
   - Searches by keyword, domain, or tag, or filters by status (`All`, `Live Demos`, `Starter`, `Planned`).
   - Clicks **Launch Live Demo** to open the scenario in **Demo Studio** running in isolated local rehearsal mode (built-in SQLite, mocked enterprise connectors, zero external tenant dependency).
2. **Extend an Existing Demo with the AI Coding Agent**
   - From any Demo Catalog card, builder clicks **Extend with Agent**.
   - The shell automatically switches to the **OpenCode Agent** workspace, provisions a new project-scoped agent session targeted at that demo's workspace repository directory, and displays a dismissible starter-prompt banner with one-click copy.
   - Builder toggles **Agent + Code Split** to inspect generated diffs and edit files side-by-side in **VS Code (`code-server`)**, then commits and pushes to the internal **Forgejo** repository over the internal network.
3. **Create a Net-New Prototype from Starter Template**
   - Builder selects the **Starter Web App Template** card in Demo Catalog, launches an agent session or VS Code pane, scaffolds a new prototype, and pushes a new repository to the internal Git organization—where it is automatically discovered and surfaced in the Demo Catalog for other teams.
4. **Review AI Spend & Security Posture**
   - Builder or lead navigates to `/spend` to inspect personal AI spend utilization against the configured monthly cap, proxied server-side from LiteLLM with zero API keys exposed to the browser.

---

## 4. Functional Requirements (Delivered to Date)

> **Scope Note:** All capabilities in Section 4 are **implemented and verified in the local closed-perimeter Docker Compose lab and automated BFF test suite**. Cloud-specific production controls (managed Kubernetes, enterprise SSO/OIDC, Private Endpoints) are explicitly separated in Section 8.

### 4.1 Agent-First Web Workspace Shell (BFF)
- **FR-01 (Single-Origin Browser Entrypoint)**: Serve all platform capabilities behind a single Node.js 22 / TypeScript Web UX BFF (`services/web-ux-bff`), terminating HTTP, SSE, and WebSocket traffic on one host-facing port (default `127.0.0.1:8080` locally).
- **FR-02 (Multi-Mode Workspace Layout)**: Provide an agent-first workspace shell with collapsible sidebar navigation and three top-bar layout modes:
  - **Agent Focus** (default): Full-stage view of the active pane (OpenCode Agent by default).
  - **Agent + Code Split**: Resizable side-by-side split pane with OpenCode Agent on the left and lazy-loaded VS Code (`code-server`) on the right, including a keyboard-accessible vertical splitter.
  - **Demo Catalog**: Full-stage searchable, filterable showcase of curated demos and auto-discovered internal Git repositories.
- **FR-03 (Unified Navigation & Session Controls)**: Provide one-click navigation between **OpenCode Agent**, **Demo Catalog**, **VS Code**, **Forgejo Git**, **Coder Workspaces**, and **AI Spend** (`/spend`), plus an **Open in new tab** escape hatch, environment badge (`Local Docker Lab` / `Azure`), and a workspace sign-in overlay when a Coder session is required.
- **FR-04 (Accessible Dual Light/Dark Theme)**:
  - Ship a full semantic design-token palette supporting **Dark** (default) and **Light** modes across both `/` and `/spend`.
  - Guarantee **WCAG AA contrast (`>= 4.5:1`)** across all foreground/surface and semantic status pairs in both themes, enforced by automated unit tests.
  - Persist theme preference exclusively in **`sessionStorage`** with **zero `localStorage` usage** and zero tokens/secrets in browser storage.
  - Include skip-to-content links, ARIA landmarks, `aria-pressed` / `aria-current` states, `focus-visible` indicators, and `prefers-reduced-motion` support.

### 4.2 Embedded AI Coding Agent & IDE Experience
- **FR-05 (Browser-Native AI Coding Agent — OpenCode)**: Run `opencode web` inside each developer workspace container, exposed as a path-based Coder app (`/@<user>/<workspace>/apps/opencode/`) with no wildcard DNS required. The agent provides a full local-equivalent developer toolset (`bash`, `read`, `edit`, `write`, `apply_patch`, `glob`, `grep`, `task`, `skill`, etc.) operating strictly inside the isolated workspace container.
- **FR-06 (Side-by-Side Web IDE — `code-server`)**: Run `code-server` inside each workspace container, exposed as a path-based Coder app (`/@<user>/<workspace>/apps/code-server/?folder=<repo-path>`), enabling full file browsing, editing, and integrated terminal access in the browser.
- **FR-07 (Seamless SPA Reverse-Proxying & CSP-Safe Bootstrap)**:
  - Proxy root-relative OpenCode SPA assets, API requests, and WebSocket upgrades cleanly behind the single BFF origin using Referer-aware routing and a validated `opencode_base` cookie fallback after client-side `history.pushState` navigation.
  - Inject a minimal, deterministic bootstrap script on the OpenCode app root HTML response and dynamically append its exact **SHA-256 hash** to the upstream `Content-Security-Policy` `script-src` directive so strict CSP remains intact without weakening security.
  - Rewrite upstream `X-Frame-Options: DENY` and `frame-ancestors 'none'` to `frame-ancestors 'self'` solely for embeddable Coder workspace apps (`opencode` and `code-server`) so they render reliably inside the same-origin shell iframes.
- **FR-08 (Long-Lived SSE Streaming Reliability)**: Detect Server-Sent Events requests (`Accept: text/event-stream` or `/event` endpoints) in the reverse proxy adapter and disable socket/request timeouts (`timeout: 0`) so live AI token streaming and workspace event streams never drop prematurely.

### 4.3 Centralized Demo Catalog & Live Demo Studio
- **FR-09 (Hybrid Curated + Auto-Discovered Demo Catalog)**:
  - Expose `/api/demos` combining a curated list of showcase scenarios with live repository discovery from the internal Forgejo organization API (`/api/v1/orgs/<org>/repos`), deduplicating by repository name, excluding archived repositories, and computing live catalog KPIs (`Live Demos`, `Teams Contributing`, `Forgejo Repos`).
  - Support real-time client-side search (title, domain, team, repository, tags, highlights) and status filtering (`All`, `Live Demos`, `Starter`, `Planned`).
- **FR-10 (One-Click Live Demo Studio in Isolated Rehearsal Mode)**:
  - Host **Demo Studio** as an internal service on `edge_net` (zero direct host port exposure), reverse-proxied by the BFF under `/demo-studio/*` with Referer-aware asset/API routing.
  - Run Demo Studio in self-contained **local rehearsal mode** (`AUTH_MODE=rehearsal`, `DB_PROVIDER=sqlite`) with built-in SQLite storage and clearly labeled simulated/mocked enterprise connectors—eliminating external SaaS tenant, identity, or network dependencies during rehearsals.
- **FR-11 (Illustrative Demo Catalog Examples)**:
  > *The following four entries are generic, illustrative examples representing the categories of scenarios supported by the Demo Catalog and Demo Studio:*
  1. **Customer Support Triage Assistant** *(Illustrative Example — Live Demo)*: Multi-step escalation workflow with simulated ticket routing, reference playbooks, draft customer communications, and human-in-the-loop approval gates.
  2. **Retail Operations & Inventory Monitor** *(Illustrative Example — Live Demo)*: Event-driven exception dashboard simulating supply/inventory alerts, recovery decision options, and enterprise notification drafts with approval controls.
  3. **Enterprise Knowledge & Analytics Hub** *(Illustrative Example — Live Demo)*: Simulated multi-source AI reasoning across workplace communications, structured analytics, policy knowledge base citations, and web intelligence with approval gates.
  4. **Starter Web App Template** *(Illustrative Example — Starter)*: Minimal TypeScript boilerplate repository pre-cloned in the developer workspace for net-new vibe-coded prototypes.
- **FR-12 (One-Click "Extend with Agent" Handoff)**:
  - Clicking **Extend with Agent** on any catalog card calls the OpenCode session API (`POST /session?directory=<workspacePath>`) to create a project-scoped agent session bound to that demo's workspace directory, navigates the embedded OpenCode pane directly to the new session, and opens a starter-prompt banner tailored to the selected demo.
  - Each card also offers **Open in VS Code** (opening the demo folder directly in the split/IDE pane) and **Repo in Forgejo** (opening the internal Git repository UI).

### 4.4 Governed Multi-Model AI Gateway
- **FR-13 (Centralized LiteLLM Inference Proxy)**: Route all workspace AI traffic through a single internal **LiteLLM** gateway (`http://litellm:4000/v1`)—the **only** container attached to the outbound AI egress network (`ai_egress_net`).
- **FR-14 (Logical Capability Tiers)**: Abstract underlying cloud model deployments behind five stable logical model aliases configured in `litellm_config.yaml` and `opencode.json`:
  - `coding-daily` — Primary everyday coding model (200K context / 32K output, default agent model).
  - `coding-fast` — Low-latency, lower-cost subagent model (128K context / 16K output, default small model).
  - `coding-mini` — Fast next-generation coding model (200K context / 32K output).
  - `coding-reasoning` — Deep architecture and complex debugging reasoning model (200K context / 32K output).
  - `coding-frontier` — Highest-capability frontier coding model (200K context / 32K output).
- **FR-15 (Locked-Down Agent Provider Allowlist)**: Configure `/etc/opencode/opencode.json` with an explicit `enabled_providers` allowlist containing only the internal enterprise gateway provider (`@ai-sdk/openai-compatible` pointing to `http://litellm:4000/v1`), preventing the agent from invoking public consumer AI endpoints directly.
- **FR-16 (Zero Prompt Retention & FinOps Visibility)**:
  - Enforce `turn_off_message_logging: true` in LiteLLM so raw prompts, code snippets, and model completions are never persisted to database logs.
  - Mint 12-hour workspace-scoped ephemeral LiteLLM keys at workspace startup via Coder (bound to the developer's identity with a configurable 30-day hard budget cap, default `$75.00/mo`) so developers never handle static API keys.
  - Expose server-side personal spend telemetry at `/spend` and `/api/spend` (with graceful `ok`, `unconfigured`, and `degraded` fallback states).

### 4.5 Ephemeral Cloud Workspaces & Internal Git
- **FR-17 (Coder-Managed Non-Root Workspaces)**: Provision reproducible developer workspaces via Coder using Terraform templates (`templates/workspace-opencode/docker/main.tf` locally; `templates/workspace-opencode/aks/main.tf` draft for Kubernetes). Workspaces run strictly as non-root (`UID/GID 1000`), `privileged: false`, `no-new-privileges: true`, with `ALL` Linux capabilities dropped and persistent per-workspace home volumes (`/home/coder`).
- **FR-18 (Restricted Container Orchestration Proxy)**: In the local Docker lab, isolate Docker daemon access behind `docker-socket-proxy` on `core_net` (disabling `AUTH`, `SECRETS`, `SWARM`, and `SYSTEM` APIs) so Coder never mounts `/var/run/docker.sock` directly; workspace containers have zero access to the socket proxy or PostgreSQL.
- **FR-19 (Self-Hosted Internal Git — Forgejo)**: Run Forgejo backed by PostgreSQL 16 with registration disabled (`DISABLE_REGISTRATION: true`), mounted under `/git/` via the BFF for browser code review and issue browsing, and reachable over `workspaces_net` for internal `git clone`/`push` from developer workspaces.
- **FR-20 (Pre-Seeded Workspace Repositories)**: Support pre-cloned starter and demo repositories inside `/home/coder` so new workspaces open immediately ready for agent-driven iteration.

### 4.6 Closed-Perimeter Security & DLP Controls
- **FR-21 (4-Network Isolation Topology)**: Enforce strict network segmentation across four Docker networks mirroring the target cloud VNet/Cilium topology:
  - `edge_net` (bridge): Sole host-facing ingress through `web-ux-bff`; connects BFF to `coder`, `forgejo`, `litellm`, and `demo-studio`.
  - `core_net` (`internal: true`): Control plane and backing stores (`postgres`, `coder`, `forgejo`, `litellm`, `docker-socket-proxy`); zero internet egress.
  - `workspaces_net` (`internal: true`): Air-gapped developer workspace containers; can reach `coder`, `forgejo`, and `litellm` only—zero internet egress, zero access to `postgres` or `docker-socket-proxy`.
  - `ai_egress_net` (bridge): Attached **exclusively** to `litellm` for outbound enterprise cloud AI API calls.
- **FR-22 (BFF-Enforced External Git Smart-HTTP DLP)**: Implement a pure, side-effect-free route classifier (`route-policy.ts`) that iteratively URL-decodes and normalizes paths (failing closed on malformed percent-encoding under `/git`) and blocks all external Git Smart-HTTP transport routes (`/*.git/info/refs`, `/*.git/git-upload-pack`, `/*.git/git-receive-pack`, `?service=git-upload-pack|git-receive-pack`, and `/git/<org>/<repo>.git/...`) with **`403 Forbidden`**, while permitting Forgejo browser UI navigation under `/git/*`.
- **FR-23 (Same-Origin CSRF Normalization for Demo Studio)**: When proxying browser requests to Demo Studio, verify that an incoming `Origin` header matches the BFF's own `Host` before normalizing it to Demo Studio's internal origin (`http://localhost:3000`), while leaving mismatched or malformed `Origin` headers untouched so cross-site requests are rejected by upstream CSRF checks.
- **FR-24 (Untrusted Header Stripping & Sanitized Diagnostics)**:
  - Strip untrusted client-supplied identity headers before forwarding and inject BFF-verified identity headers.
  - Apply base security headers (`X-Content-Type-Options: nosniff`, `Referrer-Policy: strict-origin-when-cross-origin`, `X-Frame-Options: SAMEORIGIN`, `Cache-Control: no-store`, and restrictive `Content-Security-Policy`) on BFF responses.
  - Redact secrets, tokens, cookies, and authorization headers from `/healthz`, `/readyz`, error payloads, and logs via dedicated pure redaction utilities (`redaction.ts`).

---

## 5. System Architecture Overview

### 5.1 Architecture Diagram (Mermaid)

```mermaid
flowchart TB
    subgraph Client["User Device (Browser Only — Zero SSH, Zero External Git, Zero API Keys)"]
        Browser["Web Browser<br/>HTTPS / WSS / SSE"]
    end

    subgraph Edge["edge_net (Single Host-Facing Entrypoint)"]
        BFF["Web UX BFF (Node 22 / TypeScript)<br/>• Agent Focus / Split / Demo Catalog Shell<br/>• External Git Smart-HTTP DLP (403)<br/>• OpenCode SPA + SSE + CSP-Safe Proxy<br/>• Demo Studio CSRF Normalization<br/>• /spend, /api/demos, /healthz, /readyz"]
        DemoStudio["Demo Studio (Rehearsal Mode)<br/>• SQLite + Mocked Connectors<br/>• Proxied at /demo-studio/*"]
    end

    subgraph Core["core_net (internal: true — Zero Internet Egress)"]
        Coder["Coder Control Plane<br/>(Workspace Orchestrator)"]
        Forgejo["Forgejo Internal Git<br/>(Web UI via /git/*)"]
        LiteLLM["LiteLLM AI Gateway<br/>(Logical Tiers · No Prompt Logging)"]
        PG[("PostgreSQL 16<br/>DBs: coder | forgejo | litellm")]
        SockProxy["Docker Socket Proxy<br/>(Local Lab Only — K8s API in Cloud)"]
    end

    subgraph Workspaces["workspaces_net (internal: true — Air-Gapped)"]
        WS["Ephemeral Non-Root Workspace<br/>(UID 1000 · Drop ALL Caps)<br/>• OpenCode Web Agent (:4096)<br/>• VS Code code-server (:13337)<br/>• Pre-Seeded Repos (/home/coder)"]
    end

    subgraph Egress["ai_egress_net (Exclusive Outbound AI Hop)"]
        CloudAI["Approved Enterprise Cloud AI Endpoints<br/>(e.g., Managed Cloud AI Foundry)"]
    end

    Browser ==>|"Single Origin"| BFF
    BFF -->|"/demo-studio/*"| DemoStudio
    BFF -->|"/git/* (UI Only; Git HTTP 403)"| Forgejo
    BFF -->|"/@user/ws/apps/* & /workspaces"| Coder
    BFF -->|"/spend (Read-Only Telemetry)"| LiteLLM
    Coder -.->|"Provision (Restricted API)"| SockProxy
    Coder ==>|"Agent Relay (WSS / HTTP / SSE)"| WS
    Coder & Forgejo & LiteLLM --> PG
    WS -->|"Internal Git HTTP"| Forgejo
    WS -->|"Ephemeral Budgeted Token"| LiteLLM
    LiteLLM ==>|"Sole Outbound AI Route"| CloudAI
```

### 5.2 ASCII Topology Summary

```text
[Browser: HTTPS / WSS / SSE Only]
        │
        ▼
[Web UX BFF :8080] ──(edge_net)──► [Demo Studio :3000 (Rehearsal SQLite)]
   │    │    │
   │    │    └── /spend ─────────► [LiteLLM :4000] ──(ai_egress_net)──► [Enterprise Cloud AI]
   │    │                               ▲    │
   │    └── /git/* (DLP 403) ────► [Forgejo :3000]    │
   │                                    ▲    │        ▼
   └── /* & /@user/ws/apps/* ────► [Coder :7080] ──► [PostgreSQL 16 (core_net)]
                                        │
                                  (workspaces_net: internal, air-gapped)
                                        ▼
                            [Non-Root Workspace Container]
                            ├── OpenCode Web Agent (:4096) ──► LiteLLM :4000
                            ├── VS Code code-server (:13337)
                            └── Internal Git HTTP ───────────► Forgejo :3000
```

### 5.3 Component Responsibilities

| Component | Network Attachment(s) | Core Responsibility |
| :--- | :--- | :--- |
| **Web UX BFF** (`services/web-ux-bff`) | `edge_net` | Sole browser boundary; serves Workspace Shell, Demo Catalog, and `/spend`; enforces Git Smart-HTTP DLP, identity/session boundaries, CSP-safe OpenCode SPA proxying, SSE streaming, and Demo Studio CSRF normalization. |
| **Coder** | `edge_net`, `core_net`, `workspaces_net` | Orchestrates ephemeral non-root developer workspaces, mints workspace-scoped ephemeral LiteLLM keys, and relays path-based workspace apps (`opencode`, `code-server`). |
| **OpenCode + `code-server`** (Workspace) | `workspaces_net` | Runs inside air-gapped non-root workspace containers; delivers browser-native AI coding agent and web IDE with internal Git and LiteLLM access only. |
| **Forgejo** | `edge_net`, `core_net`, `workspaces_net` | Internal Git hosting, PR review UI (`/git/*`), and organization repository discovery API (`/api/v1/orgs/<org>/repos`) feeding the Demo Catalog. |
| **Demo Studio** | `edge_net` | Self-contained interactive demo runtime operating in local rehearsal mode (SQLite, mocked enterprise connectors) behind `/demo-studio/*`. |
| **LiteLLM** | `edge_net`, `core_net`, `workspaces_net`, `ai_egress_net` | Sole AI inference egress gateway; maps logical capability tiers to approved enterprise cloud models, enforces per-user budgets, and disables prompt/completion logging. |
| **PostgreSQL 16** | `core_net` | Isolated relational datastore hosting separate `coder`, `forgejo`, and `litellm` databases; unreachable from `edge_net` and `workspaces_net`. |
| **Docker Socket Proxy** *(Local Lab)* | `core_net` | Restricts Docker API surface for local Coder provisioning (`AUTH=0`, `SECRETS=0`, `SWARM=0`, `SYSTEM=0`). Replaced by Kubernetes-native Pod provisioning in cloud deployments. |

---

## 6. Non-Functional Requirements

### 6.1 Security & Privacy
- **NFR-01 (Strict Port / Core / Adapter Architecture)**: Keep DLP classification, route policy, auth header validation, demo catalog merging, and redaction in pure TypeScript modules with zero I/O so security invariants are deterministically unit-tested.
- **NFR-02 (Zero Secrets in Git or Browser Storage)**: Never commit `.env` files, API keys, or tokens to version control (enforced by automated secret-hygiene verification). Never store access tokens, API keys, or session secrets in `localStorage` or `sessionStorage`; use `HttpOnly; SameSite=Lax` (and `Secure` in HTTPS/cloud) server-managed cookies.
- **NFR-03 (Zero Prompt Retention)**: Preserve `turn_off_message_logging: true` in LiteLLM configuration at all times so proprietary source code and prompts are never written to telemetry databases.
- **NFR-04 (Sanitized Diagnostics)**: Ensure `/healthz`, `/readyz`, error responses, and structured logs redact bearer tokens, API keys, cookies, prompts, and raw LLM payloads.
- **NFR-05 (Least-Privilege Workspace Runtime)**: Run all workspace containers/pods as non-root (`UID 1000`), `allowPrivilegeEscalation: false`, `capabilities: drop ALL`, with no direct internet egress and no direct access to backing databases.

### 6.2 Accessibility
- **NFR-06 (WCAG 2.1 AA Contrast)**: Maintain `>= 4.5:1` contrast ratio across all foreground/surface and semantic badge/error token pairs in both Light and Dark themes, verified automatically in unit tests.
- **NFR-07 (Keyboard & Assistive Tech Support)**: Provide skip links, semantic landmarks, `aria-live` status banners, keyboard-navigable split-pane controls, and `prefers-reduced-motion` compliance.

### 6.3 Performance & Streaming Reliability
- **NFR-08 (Streaming & WebSocket Stability)**: Support uninterrupted long-lived SSE streams (zero proxy timeout on event streams) and bidirectional WebSockets for `code-server`, web terminals, and OpenCode sessions through the single BFF origin.
- **NFR-09 (Fast Catalog & Health Probes)**: Bound Forgejo catalog discovery fetches (`2.5 s` timeout) and upstream readiness probes (`2.0 s` timeout) with graceful fallback to curated catalog entries and degraded health states so an individual upstream outage never blocks the shell.

### 6.4 Portability & Operations
- **NFR-10 (Cross-Platform Local Reproducibility)**: Run the full closed-perimeter stack on Windows (PowerShell 5.1 / 7+ + Docker Desktop) and Linux (Docker Engine + Compose v2) from a single declarative `docker-compose.yml` and `.env.example`.
- **NFR-11 (Cloud-Native Upgrade Path)**: Maintain 1:1 structural parity between local internal Docker networks and target cloud Kubernetes `NetworkPolicy` / Private Endpoint boundaries so application code and BFF policies require no rewrite when moving to production.

---

## 7. Deployment & Verification Model

### 7.1 Local / Lab Docker Compose Bootstrap (Delivered)
- **Prerequisites**: Node.js 22+, Docker Engine / Docker Desktop with Compose v2, and PowerShell (Windows or Linux).
- **Bootstrap Flow**:
  1. Copy `.env.example` to `.env` and populate approved enterprise AI endpoint credentials and local service passwords (never committed).
  2. Validate compose configuration and BFF build/tests via the unified verification gate (`scripts/verify.ps1`).
  3. Launch the 7-service closed-perimeter stack (`docker compose -f infra/local/docker-compose.yml --env-file .env up -d --build`).
  4. Verify liveness (`/healthz`) and upstream readiness (`/readyz`) on `http://localhost:8080`.

### 7.2 Cloud / Kubernetes IaC Readiness (Draft Blueprint)
- Draft Infrastructure-as-Code templates (`infra/azure/bicep/main.bicep`) and a Kubernetes-native Coder workspace template (`templates/workspace-opencode/aks/main.tf`) capture the target production architecture:
  - Single managed HTTPS web entrypoint (App Service Web UX BFF) with Regional VNet Integration.
  - Private Kubernetes cluster (AKS with Cilium `CiliumNetworkPolicy`, `PodSecurity: restricted`, non-root UID `1000`, zero `docker.sock`).
  - Keyless Workload Identity (OIDC) authentication from LiteLLM, Coder, and Forgejo to Private-Endpoint cloud AI services, PostgreSQL, Container Registry, and Key Vault (`publicNetworkAccess: Disabled`).
- *Honesty Note*: Cloud IaC templates are structural blueprints and have **not yet been deployed or verified in a live cloud subscription**.

### 7.3 Automated Verification Gates (Delivered)
The unified verification gate (`scripts/verify.ps1`) and BFF test suite (`npm run typecheck`, `npm run build`, `npm test`) enforce:
1. **TypeScript Typecheck & Build**: Strict compilation of `services/web-ux-bff`.
2. **Unit & Policy Tests**:
   - `route-policy.test.ts` — Exhaustive external Git Smart-HTTP DLP blocking (including percent-encoding and traversal evasion checks), OpenCode subpath/cookie routing, and Demo Studio proxying.
   - `demo-catalog.test.ts` — Curated + Forgejo repository merging, deduplication, archived-repo filtering, and KPI computation.
   - `theme.test.ts` — Automated WCAG AA (`>= 4.5:1`) contrast validation for all Dark and Light token pairs, `sessionStorage`-only persistence, and zero `localStorage` usage.
   - `redaction.test.ts` — Secret/token/cookie scrubbing across diagnostics and error payloads.
   - `server.test.ts` — End-to-end HTTP integration tests for BFF routes, security headers, CSRF normalization, SSE handling, and `/healthz` / `/readyz` / `/spend` / `/api/demos`.
3. **Docker Compose Config Validation**: `docker compose ... config -q` syntax and topology validation without requiring live secrets.
4. **Secret Hygiene & Skill Parity**: Automated checks ensuring no `.env` secret files are tracked in Git and mirrored repository configuration stays in sync.

---

## 8. Current Status Matrix (Delivered vs. Roadmap)

| Capability Area | Current Status | Evidence / Notes |
| :--- | :---: | :--- |
| **Agent-First Web Workspace Shell (BFF)** (`Agent Focus`, `Agent + Code Split`, `Demo Catalog`) | **Delivered (Verified Locally)** | Implemented in `services/web-ux-bff`; verified via unit, server, and local Docker Compose runtime tests. |
| **Accessible Dual Light/Dark Theme (WCAG AA >= 4.5:1, `sessionStorage`-only)** | **Delivered (Verified Locally)** | Automated contrast ratio and `sessionStorage` tests pass in `tests/theme.test.ts`. |
| **Embedded OpenCode AI Agent & `code-server` IDE (SPA Proxy, SSE, CSP-Safe Bootstrap)** | **Delivered (Verified Locally)** | Path-based Coder apps with SHA-256 CSP bootstrap injection, Referer/cookie routing, and zero-timeout SSE streaming. |
| **Centralized Demo Catalog & One-Click Live Demo Studio (Rehearsal Mode)** | **Delivered (Verified Locally)** | Hybrid curated + Forgejo org auto-discovery (`/api/demos`), internal SQLite rehearsal runtime (`/demo-studio/*`), and one-click **Extend with Agent**. |
| **Governed Multi-Model LiteLLM Gateway (5 Logical Tiers, Zero Prompt Logging)** | **Delivered (Verified Locally)** | `coding-daily`, `coding-fast`, `coding-mini`, `coding-reasoning`, `coding-frontier`; locked OpenCode provider allowlist; `turn_off_message_logging: true`; `/spend` FinOps proxy. |
| **4-Network Closed-Perimeter Isolation & External Git Smart-HTTP DLP** | **Delivered (Verified Locally)** | `edge_net`, `core_net`, `workspaces_net`, `ai_egress_net`; BFF returns `403 Forbidden` on external Git Smart-HTTP; Demo Studio CSRF normalization & redacted diagnostics. |
| **Automated Local Verification Gate (`scripts/verify.ps1`)** | **Delivered (Verified Locally)** | Runs typecheck, build, unit/integration tests, Compose validation, and secret hygiene checks. |
| **Enterprise SSO / OIDC & RBAC Enforcement (e.g., Entra ID + Conditional Access)** | **Roadmap (Planned)** | BFF auth policy scaffolding exists (`local-dev` active); live enterprise IdP OIDC, group-based access control, and mTLS/MI token exchange pending cloud deployment. |
| **Managed Kubernetes Production Rollout (Private AKS + Cilium + Keyless Workload Identity)** | **Roadmap (Draft IaC)** | Draft Bicep (`infra/azure/bicep/main.bicep`) and AKS Coder template (`templates/workspace-opencode/aks/main.tf`) authored; not yet deployed or live-verified. |
| **Internal Package Registry Mirror (npm / PyPI / NuGet)** | **Roadmap (Planned)** | Enables air-gapped dependency installation inside `workspaces_net` without requiring outbound internet firewall rules. |
| **Allowlisted Read-Only Documentation & Search MCP** | **Roadmap (Planned)** | Controlled, read-only MCP gateway for vetted technical documentation search without opening direct workspace internet egress. |
| **Multi-Team Demo Publishing Workflow & Analytics** | **Roadmap (Planned)** | Self-service metadata manifests in Git repositories, preview origin isolation, and team-level demo adoption/FinOps dashboards. |

---

## 9. Success Metrics & Acceptance Criteria

### 9.1 Key Success Metrics (KPIs)

| Metric | Target Threshold | Measurement Method |
| :--- | :--- | :--- |
| **Time to First Agent Session** | `<= 3 minutes` from first visit to active OpenCode + VS Code session (0 local tools/keys) | End-to-end onboarding timing in local lab and target cloud pilot |
| **External Git Exfiltration Block Rate** | `100%` of external Git Smart-HTTP requests rejected with `403 Forbidden` | Automated DLP test suite (`route-policy.test.ts`) + live `curl`/`git clone` verification |
| **Direct Workspace Internet Egress** | `0` outbound internet routes from `workspaces_net` / workspace pods | Docker `internal: true` network inspection; Cilium policy tests in cloud |
| **Accessibility Compliance** | `100%` of Light/Dark foreground-surface token pairs `>= 4.5:1` (WCAG AA) | Automated contrast test suite (`theme.test.ts`) |
| **AI Spend Attribution & Privacy** | `100%` of workspace inference routed via LiteLLM; `0` raw prompts persisted | LiteLLM config audit (`turn_off_message_logging: true`) + `/spend` verification |
| **Demo Reuse & Time-to-Extend** | `< 30 seconds` from Demo Catalog discovery to project-scoped agent session | Click-to-session verification on **Extend with Agent** |

### 9.2 Release Acceptance Criteria

#### Local Closed-Perimeter Lab (Current Baseline — Verified)
- [x] **AC-L1**: `scripts/verify.ps1` exits `0` (BFF typecheck, build, unit/integration tests, Compose config validation, secret hygiene).
- [x] **AC-L2**: Single-origin Web Workspace Shell loads cleanly with `Agent Focus`, `Agent + Code Split`, and `Demo Catalog` modes and WCAG AA Light/Dark theme switching (`sessionStorage`-only).
- [x] **AC-L3**: External Git Smart-HTTP requests (`info/refs`, `git-upload-pack`, `git-receive-pack`, `*.git`) return `403 Forbidden` at the BFF while `/git/*` browser UI remains accessible.
- [x] **AC-L4**: Demo Catalog displays curated scenarios merged with live Forgejo organization repositories; **Launch Live Demo** opens Demo Studio in local rehearsal mode; **Extend with Agent** opens a project-scoped OpenCode session.
- [x] **AC-L5**: Workspace containers run non-root (`UID 1000`, dropped capabilities) on `workspaces_net` (`internal: true`) and route all OpenCode model requests exclusively through LiteLLM with `turn_off_message_logging: true`.

#### Production Cloud Rollout (Next-Phase Exit Criteria — Pending Deployment)
- [ ] **AC-C1**: Zero public backend endpoints (`publicNetworkAccess: Disabled` on Kubernetes API, PostgreSQL, Container Registry, Key Vault, and Cloud AI endpoints).
- [ ] **AC-C2**: Unauthenticated browser requests redirect to enterprise SSO/OIDC with MFA and group-based authorization before reaching any backend service.
- [ ] **AC-C3**: Keyless Workload Identity authenticates LiteLLM, Coder, and Forgejo to cloud AI endpoints and PostgreSQL with zero static API keys or database passwords.
- [ ] **AC-C4**: Cilium `NetworkPolicy` drops workspace egress to cloud IMDS (`169.254.169.254`), Private Endpoint subnets, and the public internet while allowing internal Forgejo and LiteLLM traffic.
- [ ] **AC-C5**: Idle workspaces automatically scale down pods while preserving persistent developer home volumes.
