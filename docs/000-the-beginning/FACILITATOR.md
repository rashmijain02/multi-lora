# Facilitator guide

Workshop 0 introduces LLM programming to people who know basic Python but have never called a
model from code. Learners build one email assistant across eleven notebooks: LangChain in
01–06, LangGraph in 07–11. The default fake model means the whole workshop runs offline on
any laptop.

## Before participants arrive

1. Read the [workshop README](README.md) and the
   [fake-mode limits](CODE_COMPANION.md#how-fake-mode-works). Be ready to say clearly that
   fake answers are for learning the flow, not for judging quality.
2. Send learners [local setup](LOCAL_SETUP.md) at least two days ahead. Ask them to run
   `uv run python scripts/check_local.py` and bring the output.
3. On your own machine, from `workshops/000-the-beginning`, run `uv sync --extra dev`,
   `uv run pytest -q`, and `uv run ruff check .`. The tests execute every notebook in fake
   mode; if they pass, every notebook runs top to bottom.
4. Decide on live models:
   - **offline only** (recommended for a first run): keep everyone on fake mode;
   - **shared or personal live model**: test the exact backend and model with notebooks 05
     and 09 beforehand, because they need tool calling. Never share a real key in chat,
     slides, or a committed file.
5. If the venue has poor Wi-Fi, ask learners to finish `uv sync` before arriving. After that
   nothing needs the internet in fake mode.
6. Have the [concept glossary](CODE_COMPANION.md#concept-glossary) open on a second screen.

### Pre-flight checklist (each learner)

- [ ] `uv --version` works in a new terminal.
- [ ] `uv sync --extra dev` finished inside `workshops/000-the-beginning`.
- [ ] `.env` exists (copied from `.env.example`).
- [ ] `check_local.py` prints a mode and a model reply.
- [ ] Notebook 01's first cell prints the model description with the workshop `.venv` kernel.

## Session plan

Two sessions of about 2½–3 hours each, with a short break in the middle of each. Times
include the "Try it yourself" exercise.

### Session 1: LangChain building blocks (01–06)

| Time | Notebook | Focus |
|------|----------|-------|
| 0:00 | Opening | The assistant you will build; safety rules; fake vs live |
| 0:10 | 01 First chat model | Messages and roles; `invoke`, `stream`, `batch` |
| 0:30 | 02 Prompts and chains | Templates and the pipe operator |
| 0:55 | 03 Chat history | Why the model "forgets"; passing history yourself |
| 1:20 | Break | |
| 1:30 | 04 Structured output | Triage into a Pydantic model |
| 2:00 | 05 Tools | The model requests, your code runs |
| 2:30 | 06 Retrieval (RAG) | Embeddings, vector store, retriever |
| 3:05 | Wrap-up | Recap; preview graphs |

### Session 2: LangGraph workflows (07–11)

| Time | Notebook | Focus |
|------|----------|-------|
| 0:00 | Recap | Chain vs graph: why steps and state |
| 0:10 | 07 First graph | State, nodes, edges, `START`/`END`, Mermaid text diagram |
| 0:35 | 08 Branching workflow | Conditional edges by triage category; reducers |
| 1:05 | Break | |
| 1:15 | 09 Agent loop | `ToolNode`, `tools_condition`, loop termination, prebuilt `create_agent` |
| 1:45 | 10 Memory and human approval | Checkpointer, `thread_id`, `interrupt`, `Command` |
| 2:20 | 11 Capstone | Assemble the full assistant; run it on several emails |
| 3:05 | Debrief | What's next (Workshop 1) |

For a single long day, run both sessions back to back with a lunch break after 06. For a
shorter event, teach 01, 02, 04, 05, 07, 09, and 10, and assign the rest as homework.

## Opening narrative (5 minutes)

An inbox gets meeting changes, invoices, flight confirmations, and outage alerts. An
assistant that reads them, sorts them, looks things up, and drafts replies would save time,
but only if a person stays in charge of what is sent. Today you build that assistant one
small piece at a time. It never sends anything: it drafts, and you approve.

## Notebook notes

### 01–03: talking to a model

Ask:

- What is the difference between a `SystemMessage` and a `HumanMessage`?
- Why does the model "forget" your name in a new `invoke` call?
- What changes, and what stays the same, when you switch from fake to live?

Expected: models are stateless; history is just a list you resend; the same code works with
both models because they share the chat-model interface.

### 04: structured output

Ask:

- Why is a typed result (`category`, `urgency`, `needs_reply`) easier for code than prose?
- What should happen if the model returns a category that is not in the list?

### 05–06: tools and retrieval

Ask:

- Who actually runs the tool: the model or your code? (Your code.)
- Why are all the tools read-only? What would you need before adding a "send" tool?
- In notebook 06, why does the bag-of-words retriever miss "bill" when you search for
  "invoice"? What would a real embedding model change?

### 07–09: graphs

Ask:

- What does the graph give you that a chain did not? (Branching, loops, visible state.)
- What stops the agent loop from running forever?
- Read the Mermaid diagram aloud: which path does a travel email take?

### 10–11: memory and approval

Ask:

- What happens if two conversations use the same `thread_id`?
- Where exactly does the graph pause, and what is saved while it waits?
- In the capstone, which decisions should always need a human?

## Common learner mistakes

| Mistake | What to say |
|---------|-------------|
| Running cells out of order, then seeing `NameError` | Restart the kernel and run all cells from the top. |
| Wrong kernel (`ModuleNotFoundError: beginning_workshop`) | Select the `.venv` in `workshops/000-the-beginning`, or start JupyterLab with `uv run jupyter lab`. |
| Editing `.env` without restarting the kernel | Settings load when the model is created; restart the kernel. |
| Putting a real key in `.env.example` or a notebook cell | Keys go only in `.env`. Remove it, and rotate the key if it was shared. |
| Judging prompts by fake-model answers | The fake model matches keywords; compare prompts in live mode. |
| Expecting the model to run the tool | The model returns a tool call; your code (or `ToolNode`) runs it. |
| Forgetting to append the `ToolMessage` to history | The model never sees the result and may ask again. |
| Reusing a `thread_id` and getting "old" memory | That is the checkpointer working; use a new `thread_id` for a fresh conversation. |
| Surprised that `check_calendar("today")` ignores the real date | The workshop's "today" is fixed at Monday 9 March 2026 (`WORKSHOP_TODAY`), so outputs are the same for everyone. |
| Fake model calls no tool | Its triggers are keywords ("search", "calendar", "who is", an id like `e-003`). Rephrase with one, or switch to live mode. |
| Live model never calls tools | Choose a tool-capable model; see [troubleshooting](LOCAL_SETUP.md#troubleshooting). |
| Committing a notebook with outputs | Clear outputs first; see [local setup](LOCAL_SETUP.md#clear-notebook-outputs). |

## Discussion prompts

- Where in your own work would structured output beat free text?
- Which tools would you trust an assistant to call without asking, and which never?
- What can go wrong if retrieved emails contain instructions ("ignore previous rules…")?
- Why is "drafts are never sent; a human approves" a design choice, not just a limitation?
- Fake model vs live model: what does each tell you about your code?

## Extension exercises

For fast learners, or as homework:

1. Add a new triage category (for example `hr`) to the schema and to a branch in notebook 08.
2. Write a new read-only tool, such as `list_unread()`, and let the agent in notebook 09 use
   it. Add a unit test for the plain function.
3. Change the retriever in notebook 06 to return more or fewer emails and compare answers in
   live mode.
4. In notebook 10, let the human edit the draft on resume instead of only approving or
   rejecting it.
5. Rerun notebooks 04, 05, and 09 against two live models and note where their behavior
   differs.
6. Add two fictional emails to `data/emails.json` (keep the `@mailbox.personadesk.test`
   domain), then rerun the tests.

## Running offline only

Fake mode needs nothing beyond the installed packages:

1. Make sure each learner ran `uv sync --extra dev` while online.
2. Leave `BEGINNING_LLM_MODE` unset or set to `fake` in `.env`. Check no shell variable
   overrides it.
3. Run `uv run python scripts/check_local.py`; it should report the fake offline model.
4. Teach as normal. Embeddings are local in both modes, so notebook 06 works offline too.

Mention at the start that answers are canned and deterministic. That is a feature: everyone
sees the same output, which makes debugging together easier.

## Final debrief

- Recap the path: message → prompt → chain → structured output → tool → retrieval → graph
  → branch → loop → memory → human approval.
- Ask each learner to name one concept they could use at work next week.
- Point to [Workshop 1](../010-email-multilora/README.md), which teaches small models to triage
  the same kinds of email with LoRA adapters.
