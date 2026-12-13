# Workshop 0: The Beginning

Documentation: `docs/000-the-beginning/`. Code, notebooks, and workshop-relative commands:
`workshops/000-the-beginning/`.

Your first steps in LLM programming. Across eleven short Jupyter notebooks you build **one
chat-based email assistant**, adding one new idea at a time. Notebooks 01–06 use
**LangChain** to talk to a model, write prompts, keep chat history, get structured answers,
call tools, and look things up in a small inbox. Notebooks 07–11 rebuild the assistant as
**LangGraph** workflows, from a two-step graph to a capstone with memory and human approval.

Everything runs on a laptop CPU. By default the notebooks use a small **fake model** that
lives inside the workshop package, so you need no account, no API key, no GPU, and no internet
after installation. When you are ready, switch to a real model with one setting.

## Who this is for

- You know basic Python: variables, functions, lists, dictionaries, and `import`.
- You are **new to programming with large language models (LLMs)**. No machine learning
  background is needed.
- You can open a terminal and run a command. [Local setup](LOCAL_SETUP.md) walks through
  every step on Windows, macOS, and Linux.

If you have already built LangChain or LangGraph apps, skim the learning path and go to
[Workshop 1](../010-email-multilora/README.md).

## What you build

A small assistant for a fictional inbox of 14 emails and a 10-person contact book
(`data/emails.json` and `data/contacts.json`, addresses on `@mailbox.personadesk.test`). In the
workshop story, "today" is Monday 9 March 2026. By the end it can:

1. answer a question about an email in plain language;
2. summarize and **triage** an email into `operations`, `finance`, `travel`, or `other`
   (the same labels Workshop 1 trains adapters for), with urgency and "needs a reply";
3. remember the conversation so far;
4. use tools to search the inbox, open an email, look up a contact, and check a calendar;
5. find the right emails for a question (retrieval, also called RAG);
6. route each email down a different path, loop through tool calls, and **pause for a human
   to approve** a draft reply before anything is final.

The assistant only ever **drafts**. Nothing is sent, ever. That is the same rule PersonaDesk
follows in Workshop 4.

## Learning path

Open the notebooks in order. Each one ends with a recap, a "Try it yourself" exercise, and a
link to the next notebook. Times are for a first pass in fake mode, including the exercise.

| # | Notebook | New concepts | Time |
|---|----------|--------------|------|
| 01 | [Your first chat model](../../workshops/000-the-beginning/notebooks/01_first_chat_model.ipynb) | Chat models, messages (system, human, AI), `invoke`, `stream`, `batch`; the fake vs live switch | 20 min |
| 02 | [Prompts and chains](../../workshops/000-the-beginning/notebooks/02_prompts_and_chains.ipynb) | Prompt templates, variables, the pipe operator (LCEL), output parsers, your first chain | 25 min |
| 03 | [Chat history](../../workshops/000-the-beginning/notebooks/03_chat_history.ipynb) | Multi-turn conversations, message lists, `MessagesPlaceholder`, a scripted chat loop | 25 min |
| 04 | [Structured output](../../workshops/000-the-beginning/notebooks/04_structured_output.ipynb) | Pydantic models, `with_structured_output`, triaging an email into a typed result | 30 min |
| 05 | [Tools](../../workshops/000-the-beginning/notebooks/05_tools.ipynb) | The `@tool` decorator, `bind_tools`, tool calls, running a tool, `ToolMessage` | 30 min |
| 06 | [Retrieval (RAG)](../../workshops/000-the-beginning/notebooks/06_retrieval_rag.ipynb) | Embeddings, an in-memory vector store, retrievers, answering from retrieved emails | 35 min |
| 07 | [Your first graph](../../workshops/000-the-beginning/notebooks/07_first_graph.ipynb) | LangGraph `StateGraph`, state, nodes, edges, `START` and `END`, Mermaid diagrams | 25 min |
| 08 | [A branching workflow](../../workshops/000-the-beginning/notebooks/08_branching_workflow.ipynb) | Conditional edges, routing by triage category, reducers | 30 min |
| 09 | [The agent loop](../../workshops/000-the-beginning/notebooks/09_agent_loop.ipynb) | `MessagesState`, `ToolNode`, `tools_condition`, the model → tool → model loop; the prebuilt `create_agent` | 30 min |
| 10 | [Memory and human approval](../../workshops/000-the-beginning/notebooks/10_memory_and_human_approval.ipynb) | Checkpointers (`InMemorySaver`), `thread_id`, `interrupt`, resuming with `Command` | 35 min |
| 11 | [Capstone: your email assistant](../../workshops/000-the-beginning/notebooks/11_capstone_email_assistant.ipynb) | Putting it together: triage, retrieval, tools, memory, and approval in one graph | 45 min |

Total: about 5½ hours, usually split into two sessions (01–06 and 07–11). The
[facilitator guide](FACILITATOR.md) has a suggested schedule.

New words are explained the first time they appear in a notebook. For a single list of all of
them, see the glossary in the [code companion](CODE_COMPANION.md#concept-glossary).

## Choose your model

The workshop reads its settings from `workshops/000-the-beginning/.env` (copied from
`.env.example`, which already lists all three live setups as commented lines). Values already
set in your shell override the file. You can change backend
at any time; restart the notebook kernel afterwards.

| Backend | When to use it | `BEGINNING_LLM_MODE` | `BEGINNING_MODEL` | `OPENAI_BASE_URL` | `OPENAI_API_KEY` |
|---------|----------------|----------------------|-------------------|-------------------|------------------|
| **Fake (default)** | First pass, offline, classrooms, tests | `fake` (or unset) | — | — | — |
| LiteLLM proxy | A local proxy in front of hosted models | `live` | a model your proxy serves, e.g. `claude-haiku-5.5` or `claude-sonnet-5.5` | `http://127.0.0.1:4000/v1` | your proxy master key |
| Ollama | A free local model on your own machine | `live` | e.g. `qwen2.5:7b` | `http://127.0.0.1:11434/v1` | `ollama` |
| OpenAI | The hosted OpenAI API | `live` | e.g. `gpt-4o-mini` | `https://api.openai.com/v1` | your OpenAI key |

All live backends are reached through the same OpenAI-compatible client, so the notebooks do
not change. Pick a model that supports **tool calling** for notebooks 04, 05, and 08–11.
Step-by-step instructions for each backend are in
[local setup](LOCAL_SETUP.md#3-choose-a-model-backend).

The fake model is deterministic and keyword-based. It is good for learning the *plumbing*,
not for judging answer quality. Its limits are listed in the
[code companion](CODE_COMPANION.md#how-fake-mode-works).

## Quick start

Install [uv](https://docs.astral.sh/uv/) first (see [local setup](LOCAL_SETUP.md#1-install-uv)).
Start at the repository root.

Windows PowerShell:

```powershell
Set-Location workshops\000-the-beginning
uv sync --extra dev
Copy-Item .env.example .env
uv run python scripts/check_local.py
uv run jupyter lab notebooks
```

macOS or Linux:

```bash
cd workshops/000-the-beginning
uv sync --extra dev
cp .env.example .env
uv run python scripts/check_local.py
uv run jupyter lab notebooks
```

`check_local.py` prints your Python and package versions, the mode and model, the number of
sample emails, and the reply to one small model call, then `PASS` (or `FAIL` with the reason). Prefer VS Code? Open
`workshops/000-the-beginning/the-beginning.code-workspace` and choose the `.venv` kernel.

To run the checks (the tests also execute every notebook top-to-bottom in fake mode), from
`workshops/000-the-beginning`:

```powershell
uv run pytest -q
uv run ruff check .
```

## Safety rules

- **Fictional data only.** Every email, person, and contact is invented. Addresses use the
  reserved `@mailbox.personadesk.test` domain. Do not paste real mail into the notebooks.
- **Nothing is sent.** The assistant writes drafts. No tool sends email or changes anything
  outside the notebook; the tools only read fixed sample data.
- **A human approves.** Notebooks 10 and 11 stop and wait for you before a draft is
  accepted. That pause is the point, not a limitation.
- **Keep secrets out of Git.** API keys go only in your local `.env`, which is ignored.
  `.env.example` holds placeholders. The workshop never prints your key.
- **Clear outputs before committing.** Saved notebook outputs can expose local paths or model
  responses. See [local setup](LOCAL_SETUP.md#clear-notebook-outputs).
- **Loopback only.** The local servers in the examples (LiteLLM, Ollama, Jupyter) listen on
  `127.0.0.1`.

## What's next

You now know the building blocks the later workshops use: messages, prompts, structured
output, tools, retrieval, state graphs, checkpoints, and human approval.

- [Workshop 1: Email Multi-LoRA](../010-email-multilora/README.md) trains small LoRA adapters
  that triage the same kind of email (operations, finance, travel) and write persona replies.
- Workshops [2](../020-email-reply/README.md) and [3](../030-leadership-evidence-lab/README.md)
  (optional) go deeper on model training: reply fine-tuning with SFT and GRPO, and evidence-based
  modeling experiments.
- [Workshop 4: PersonaDesk](../040-personal-agent-multilora/README.md) turns an email assistant
  into a real agent with tools, a guard, and human-reviewed drafts.

Support material: [local setup](LOCAL_SETUP.md), [code companion](CODE_COMPANION.md), and
the [facilitator guide](FACILITATOR.md).
