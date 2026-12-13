# Multi-LoRA Serving Study

An artifact-driven, ten-day study of multi-LoRA serving engines, NVIDIA NIM and Nemotron compatibility, and deployment choices on Microsoft Azure.

## Learning path

Work through the stages in order. Each stage produces something the next one uses.

| Stage | What you do | Uses from earlier stages | Hardware |
|-------|-------------|--------------------------|----------|
| 0. Workshop 0 (start here if new to LLM programming) | Build a chat email assistant with LangChain, then LangGraph | Basic Python | CPU-only laptop; offline fake model by default |
| 1. Concepts | Study kit and papers | — | Laptop |
| 2. Workshop 1, part A | Train and compare classification adapters | Stage 1 concepts | CPU is enough for the 0.5B default; a GPU is faster |
| 3. Workshop 1, part B | Train and evaluate persona reply adapters | Stage 2 environment | GPU recommended |
| 4. Workshop 2 (optional) | Compare prompt-only baseline drafting, 4-bit QLoRA SFT, and checkpoint-initialized QLoRA GRPO (`Qwen3-4B`) on thread-grouped held-out email conversations | LoRA reply-adapter concepts from stage 3 | A 12 GB NVIDIA GPU for 4-bit QLoRA SFT and default CPU-judged GRPO (>=16 GB if co-locating `--judge-device cuda --judge-four-bit`); CPU for input preparation and unit tests |
| 5. Workshop 3 (optional) | Test whether communication carries evidence for empathy and leadership-style inferences (emotion classification, empathetic response generation) | Hugging Face LoRA concepts and environment from stages 2–3 | A 10 GB NVIDIA GPU for the small local Qwen profile; CPU for data preparation and tests |
| 6. Workshop 4 | Run PersonaDesk persona agents on Hermes | Persona adapters from stage 3 as its writer (optional at first) | CPU with a hosted model; GPU for the full local stack |
| 7. Workshop 5 (optional) | Train a small model to take over one hosted agent role (the router), behind a parity gate | PersonaDesk checks, fixtures and cost model from stage 6; the 0.5B LoRA recipe from stage 2 | A 10 GB NVIDIA GPU (light tier) or a DGX Spark |
| 8. Workshop 6 (optional) | Let a Hermes agent run guarded training experiments (AutoResearch) | Hermes concepts and the "agent never grades itself" rule from stage 6 | A 10 GB NVIDIA GPU (light tier) or a DGX Spark |
| 9. Workshop 7 (optional) | Evaluate Hermes agents with Vally: pass/fail release gates per persona and for safety | PersonaDesk driver, fixtures and guard from stage 6 | CPU with fake Hermes; a hosted model for real runs |
| 10. Workshop 8 (optional) | Give each persona a personalised, read-only Workbench in Hermes WebUI (extension on our fork) | PersonaDesk personas, jobs and drafts from stage 6 | CPU is enough for what is built so far |
| 11. Workshop 9 (optional) | ReplyOps: personalised reply drafting and prompt evolution over your own email exports (DSPy/GEPA) | PersonaDesk identity, review and release controls from stage 6; Workbench from stage 10 | CPU; proposal-stage, not yet implemented |
| 12. Workshop 10 (optional) | Verified Reply Lab: a planner proposes typed reply plans; Python and Z3 checks enforce approved policy before an exact-draft receipt (demo slice) | PersonaDesk personas and refund policy from stage 6; Vally's independent-grader rule from stage 9 | CPU; Docker Desktop for the container demo |
| 13. Decide | Choose a serving engine and an Azure path | Evidence from stages 1–12 | — |

To browse every workshop in one place (summaries, docs, commands, and starter prompts), open the
[UX workspace](ux-workspace/README.md): the **Workshop Hub** inside Hermes WebUI on our fork.

Workshop documentation lives in `docs/<workshop-id>/`, one folder per workshop.
Code, notebooks, configuration, and runtime prompt/policy files stay under `workshops/`.

### Stage 0: Workshop 0, The Beginning

[`workshops/000-the-beginning`](docs/000-the-beginning/README.md) is for learners who know basic
Python but are new to programming with LLMs. Across eleven short notebooks you build one
chat-based email assistant over a fictional inbox: first with LangChain (01–06: chat models,
prompts and chains, chat history, structured output, tools, retrieval), then as LangGraph
workflows (07–11: a first graph, branching, an agent loop, memory with human approval, and a
capstone). A built-in fake model runs everything offline on a CPU; switch to a LiteLLM proxy,
Ollama, or OpenAI in `.env`. Drafts are never sent; a human approves.

- [01: Your first chat model](workshops/000-the-beginning/notebooks/01_first_chat_model.ipynb)
- [07: Your first graph](workshops/000-the-beginning/notebooks/07_first_graph.ipynb)
- [11: Capstone email assistant](workshops/000-the-beginning/notebooks/11_capstone_email_assistant.ipynb)

Support material: [local setup](docs/000-the-beginning/LOCAL_SETUP.md), the
[code companion](docs/000-the-beginning/CODE_COMPANION.md), and the
[facilitator guide](docs/000-the-beginning/FACILITATOR.md).

### Stage 1: Concepts (study kit)

1. Read the [master plan](docs/multi-lora-learning-plan.md).
2. Follow the [10-day study kit](curriculum/README.md).
3. Use the [source catalog](curriculum/sources/README.md) for current official documentation.
4. Read the foundational papers in the [local paper library](curriculum/papers/README.md).
5. Copy the reusable worksheets from [`curriculum/templates/`](curriculum/templates/).

### Stages 2–3: Workshop 1, email Multi-LoRA

[`workshops/010-email-multilora`](docs/010-email-multilora/README.md) uses the public
`imnim/multiclass-email-classification` dataset and keeps its real multi-label structure. You
train a generalist plus operations, finance, and travel LoRA adapters on the default Qwen2.5 0.5B
base, or another verified profile at 8B or below. You then compare a lexical baseline, the base
model, the generalist, the specialists, and learned routing.

Part A, classification adapters:

- [01: Data audit and routing](workshops/010-email-multilora/notebooks/01_email_data_and_routing.ipynb)
- [02: Train and inspect adapters](workshops/010-email-multilora/notebooks/02_train_email_adapters.ipynb)
- [03: Evaluate and serve](workshops/010-email-multilora/notebooks/03_compare_and_serve.ipynb)

Part B, per-persona reply adapters (these become PersonaDesk's writers in stage 6):

- [04: Select persona response data](workshops/010-email-multilora/notebooks/04_persona_response_data.ipynb)
- [05: Train one persona adapter](workshops/010-email-multilora/notebooks/05_train_persona_adapter.ipynb)
- [06: Compare persona replies and serve](workshops/010-email-multilora/notebooks/06_compare_persona_responses.ipynb)
- [07: Exhaustive persona evaluation techniques](workshops/010-email-multilora/notebooks/07_persona_evaluation_techniques.ipynb)

Support material: the [code companion](docs/010-email-multilora/CODE_COMPANION.md) and the
[facilitator guide](docs/010-email-multilora/FACILITATOR.md).

### Stage 4: Workshop 2, Email reply QLoRA SFT and locally judged GRPO

[`workshops/020-email-reply`](docs/020-email-reply/README.md) moves from synthetic or curated
persona mail to real corporate threads prepared as conversation-to-reply pairs (with
`tools/prepare_input.py` for `.eml`, `.mbox`, Maildir/`.tar.gz` archives, JSON, CSV/JSONL, and
plain-text exports). It compares prompt-only `Qwen3-4B-Instruct-2507`, 4-bit Unsloth QLoRA SFT, and
checkpoint-initialized QLoRA GRPO with a frozen local rubric judge and `"sft_ref"` KL anchor on a
thread-grouped 10% holdout (12 GB VRAM with the default CPU judge, or >=16 GB when co-locating the
4-bit judge on CUDA), keeping prepared inputs, generated runs, and private sample outputs local and
git-ignored. Start with the [plan](docs/020-email-reply/PLAN.md).

### Stage 5: Workshop 3, Leadership Evidence Lab

[`workshops/030-leadership-evidence-lab`](docs/030-leadership-evidence-lab/README.md) ([proposal](docs/030-leadership-evidence-lab/PROPOSAL.md)) is a
neuroscience-informed, Hugging Face-based workshop on whether communication contains
enough evidence for empathy, decision-process, and leadership-style inferences. It separates
personal-learning exercises from an approval-gated workplace validation study. Its
[workshop guide](docs/030-leadership-evidence-lab/README.md) starts with fictional
support conversations and adds [configurable three-task pipelines](docs/030-leadership-evidence-lab/EXPERIMENTS.md)
for GoEmotions emotion classification and EmpatheticDialogues response generation,
verified with small local GPU runs.
The later research phases remain proposed; this is not a validated employee-assessment tool.

### Stage 6: Workshop 4, PersonaDesk agents on Hermes

[`workshops/040-personal-agent-multilora`](docs/040-personal-agent-multilora/README.md) runs one
email assistant per persona on **Hermes Agent**. It uses:

- a Hermes profile per persona;
- the PersonaDesk plugin, which provides persona-scoped tools, a guard hook, and deterministic
  policy checks;
- persona LoRA writers from stage 3;
- human review of every draft, so nothing is ever sent;
- a local-only mail simulator (`pd-mail`) for realistic inbox practice.

Read in this order:

1. [User guide](docs/040-personal-agent-multilora/USER_GUIDE.md): set up your machine and
   get to your first reviewed draft. Start here; no GPU is needed.
2. [Simulated corporation guide](docs/040-personal-agent-multilora/SIMULATED_CORP_GUIDE.md):
   turn that setup into a fake company with 13 mailboxes, Thunderbird, scripted stories, and a
   measured hill-climbing loop for improving the assistants.
3. [Learning plan](docs/040-personal-agent-multilora/LEARNING_PLAN.md): the concepts, phase by
   phase.
4. [Proposal](docs/040-personal-agent-multilora/PROPOSAL.md): the full design. It includes a V2
   plan for Azure Foundry hosting and the CLM classification extension.
5. [DGX Spark guide](docs/040-personal-agent-multilora/DGX_SPARK_GUIDE.md): the full local
   GPU stack, with a vLLM controller, Multi-LoRA writers, and the CLM classifier.
6. [Email playground proposal](docs/040-personal-agent-multilora/EMAIL_PLAYGROUND_PROPOSAL.md):
   an optional richer mailbox (Stalwart/JMAP) for later phases.

### Stage 7: Workshop 5, small task models

[`workshops/050-slm-task-models`](docs/050-slm-task-models/README.md) asks whether a small model
trained for one narrow task can replace the hosted frontier model on that task. The first role is
the **router**, which picks the PersonaDesk policy checks an email needs. You build:

- a synthetic teacher dataset with a held-out test split;
- a TF-IDF baseline;
- a Qwen2.5-0.5B LoRA student on a 10 GB GPU;
- a hash-locked parity gate that every independent training run must pass.

Start with the [plan](docs/050-slm-task-models/PLAN.md). The measured rounds are in the
[evidence report](docs/050-slm-task-models/evidence/ROUTER_PARITY.md). The judge and the
controller are planned next.

### Stage 8: Workshop 6, AutoResearch

[`workshops/060-autoresearch-spark`](docs/060-autoresearch-spark/README.md) runs Karpathy's
autoresearch loop with Hermes as the agent and a guard-rail harness as the grader. The agent edits
only `train.py`. The metric is hash-locked, and each change is kept or reverted on a fixed time
budget. A held-out test checks the final result. There are two tiers:

- a **light tier** for a 10 GB consumer GPU with TinyStories, measured on an RTX 3080;
- a **DGX Spark tier**.

Start with the [plan](docs/060-autoresearch-spark/PLAN.md).

### Stage 9: Workshop 7, evaluating agents with Vally

[`workshops/070-agent-evals-vally`](docs/070-agent-evals-vally/README.md) writes Microsoft Vally
eval specs for PersonaDesk. A custom executor drives a Hermes job; hidden answer keys and a
program grader check the stored draft; and a safety suite acts as a release blocker, with a
negative control that must fail. Everything runs with fake Hermes on a CPU. Start with the
[plan](docs/070-agent-evals-vally/PLAN.md).

### Stage 10: Workshop 8, PersonaDesk Portal

[`workshops/080-persona-portal`](docs/080-persona-portal/README.md) gives each persona a
**Workbench** beside Hermes WebUI's own chat: work queue, drafts awaiting review, and their
evidence, laid out per persona from `ux/<persona-id>.json`. It is a WebUI extension on our fork
([`external/hermes-webui`](external/hermes-webui), branch `personadesk-portal`, now included in
`multilora-ux`). The extension is
backed by a read-only, single-persona sidecar behind WebUI's token-checked proxy. Built so far:
layouts, sidecar, extension, and an end-to-end smoke test. The model gateway and the portal are
planned. Start with the [plan](docs/080-persona-portal/PLAN.md).

### Stage 11: Workshop 9, ReplyOps / Prompt Evolution Lab

[`workshops/090-prompt-evolution-lab`](docs/090-prompt-evolution-lab/README.md) ([proposal](docs/090-prompt-evolution-lab/PROPOSAL.md)) proposes a
reusable framework for users' own CSV/JSON/JSONL email exports: personalized reply drafts
for approved synthetic counterparts of imported mail (real-mail drafting is a future design;
not in phases 0-5),
versioned user revisions, point-in-time historical replay, and consented continuous
improvement through Hermes/PersonaDesk and DSPy/GEPA. It is local-first, with optional connectors and an enterprise
qualification tier rather than a dependency on fictional personas or a particular provider.
The [Hermes-first phase plan](docs/090-prompt-evolution-lab/HERMES_INTEGRATION.md) builds on
existing identity, job/review, feedback and release controls from the first vertical slice.
Input defaults to real and must pass [synthetic conversion and approval](docs/090-prompt-evolution-lab/SYNTHETIC_DATA.md)
before downstream use. An explicit synthetic declaration skips regeneration only, not validation.
Original ReplyOps materials are MIT-licensed,
with a permissive-only dependency policy (pinned dependency closure not yet audited; upstream
licenses checked) and separate rights for imported/derived data.
The [workshop guide](docs/090-prompt-evolution-lab/README.md) defines six advanced labs and a
two-week capstone. Actual sending is disabled in the core design. It is Workshop 9 in the
learning path (formerly the provisional "Theme G"); the framework, UI, connectors, and
benchmarks are not implemented.

### Stage 12: Workshop 10, Verified Reply Lab

[`workshops/100-verified-reply-lab`](docs/100-verified-reply-lab/README.md)
([proposal](docs/100-verified-reply-lab/PROPOSAL.md)) adds a neurosymbolic step to the
email-response path: Hermes/PersonaDesk proposes typed reply plans, independent Python/Z3
checks enforce approved policy, and restricted rendering binds verification to the exact
unsent draft and evidence snapshot. It compares ordinary rules with solver-backed
verification, preserves human review, and separates verified plans from unverified free
prose. The demo slice runs Priya's refund cases offline and in local Docker with a scripted
planner; no real Hermes run, measured quality results, or sending capability.
Daniel, Noah, autoformalization, and small-model labs remain proposed.

### Stage 13: Decide

Use the study-kit templates and the evidence from the workshops to make the decisions listed
under [Intended result](#intended-result). For managed hosting, see the email workshop's
[Azure deployment guide](docs/010-email-multilora/AZURE_DEPLOYMENT.md).

## Proposed research workshops

[Change Assurance Lab](docs/change-assurance-lab/PROPOSAL.md) proposes research-backed
quality engineering for real SDLC workflows: a Hermes harness runs just-in-time counterexample
tests and bounded goal-oriented hill climbing, with independently checked patch behavior and
a local small-model selector. It includes recent research, eight labs, a fictional release
scenario, and unattended shadow-mode workflows under fixed budgets. It is not implemented
and does not authorize autonomous merges.

### Personal-learning publication policy

These proposed workshops are for personal, noncommercial learning, with code and learning
materials intended for a public GitHub repository. Prefer MIT, BSD, Apache-2.0, or
public-domain sources for the default exercises; keep noncommercial-only and
restricted-access sources in clearly labeled optional tracks.

MIT or an equivalent permissive license is the target for new original workshop code and
documentation, not a relicensing of third-party datasets, source code, papers, or models.
This statement does not itself license existing repository contents. Establish ownership
and add the applicable license notice before releasing new material; preserve upstream
licenses, attribution, and notices for any permitted redistribution.

Publish download instructions, pinned source manifests, original fictional fixtures, and
reviewed aggregate results by default. Keep downloaded corpora, sensitive text, raw logs,
and learned weights/adapters out of public artifacts unless a separate rights and privacy
review permits their release. Personal use does not waive access or redistribution terms.

## What is included

- a detailed guide for every day;
- concrete outputs and exit criteria;
- open-access copies of four foundational papers with SHA-256 checksums;
- current links to official engine, NVIDIA, Microsoft, and Azure documentation;
- templates for claims, evidence, experiments, decisions, and execution;
- explicit safeguards against conflating NIM runtime support, Nemotron model-profile support, and Microsoft Foundry native adapter deployment support.

## Intended result

At the end of the study, the repository should contain enough evidence to choose:

- a primary serving engine and Azure deployment path;
- a fallback path;
- an adapter storage and lifecycle design;
- a reproducible benchmark;
- a scoped verdict on the exact NIM/Nemotron configuration;
- a reviewable architecture decision and 30-day delivery roadmap.
