# Workshop 0 code companion

This guide is for the moment you wonder "what is that helper actually doing?". It tours the
small `beginning_workshop` package the notebooks import, explains how the offline fake model
works and where it falls short, and ends with a glossary of every concept the workshop
introduces.

Paths below are relative to `workshops/000-the-beginning/` unless they start with `docs/`.

## 1. What the workshop builds

One chat-based email assistant over a fictional inbox, grown in two halves:

| Notebooks | Library | The assistant can… |
|-----------|---------|--------------------|
| 01–03 | LangChain | chat, follow a prompt template, remember the conversation |
| 04 | LangChain | triage an email into a typed result (category, urgency, needs reply, summary) |
| 05 | LangChain | ask for a tool call, and you run the tool |
| 06 | LangChain | retrieve relevant emails and answer from them (RAG) |
| 07–08 | LangGraph | run as a graph of steps, then branch by triage category |
| 09 | LangGraph | loop model → tools → model on its own until it has an answer |
| 10 | LangGraph | remember across turns per conversation and pause for human approval |
| 11 | LangGraph | all of the above in one capstone graph |

The helpers keep plumbing out of the notebooks so each notebook can focus on one idea. They
do not hide the LangChain or LangGraph APIs: every chain, tool binding, and graph is written
in the notebook itself.

## 2. Repository map

```text
workshops/000-the-beginning/
  .env.example                  placeholder settings; copy to .env (ignored by Git)
  pyproject.toml, uv.lock       dependencies, pinned by the lockfile
  the-beginning.code-workspace  VS Code workspace
  beginning_workshop/           the helper package (section 3)
  data/emails.json              fictional inbox
  data/contacts.json            fictional contact book
  notebooks/01_…ipynb–11_…ipynb the learning path
  scripts/check_local.py        environment and model smoke check
  tests/                        unit tests plus a runner that executes every notebook
docs/000-the-beginning/             this guide, README, local setup, facilitator guide
```

## 3. The `beginning_workshop` package

Every notebook starts the same way: import from `beginning_workshop` and print
`describe_model()`, so you always know which model you are talking to. Notebooks never build
file paths; the package finds its data relative to its own source files, so it works from
any working directory.

### 3.1 `config.py`: settings

`load_settings()` returns a frozen `Settings` object with:

- `mode`: `"fake"` or `"live"` (from `BEGINNING_LLM_MODE`; `fake` when unset);
- `model`: from `BEGINNING_MODEL`;
- `base_url`: from `OPENAI_BASE_URL`;
- `has_api_key`: `True` or `False`. The key itself is never stored on the object, so
  printing settings cannot leak it.

Values come from the process environment first, then from `workshops/000-the-beginning/.env`
via `python-dotenv`. A shell variable therefore always wins over the file. A mode other than
`fake` or `live` raises a `ValueError`. The module also exports `WORKSHOP_ROOT`, `DATA_DIR`,
and `ENV_FILE`, so code never has to build paths by hand.

### 3.2 `llm.py`: getting a chat model

- `get_chat_model(temperature=0.0)` returns a LangChain `BaseChatModel`:
  - in **live** mode, `langchain_openai.ChatOpenAI` pointed at your `BEGINNING_MODEL`,
    `OPENAI_BASE_URL`, and `OPENAI_API_KEY`. LiteLLM, Ollama, and OpenAI all speak this
    OpenAI-compatible protocol, which is why one client covers them all;
  - in **fake** mode, a `FakeEmailChatModel`.
  If live mode is missing `BEGINNING_MODEL` or `OPENAI_BASE_URL`, it raises a `ValueError`
  that names the missing setting instead of failing later with a confusing network error. If
  `OPENAI_API_KEY` is empty it sends the placeholder `not-needed`, which is fine for Ollama.
- `describe_model()` returns one line, either
  `fake offline model (BEGINNING_LLM_MODE=fake): deterministic, no network` or, for example,
  `live: qwen2.5:7b at http://127.0.0.1:11434/v1`. It never includes the key.

Because both branches return the same type, every notebook cell works unchanged in either
mode. That is the main design idea of the workshop.

### 3.3 `fake_model.py`: the offline model

`FakeEmailChatModel` is a real LangChain chat model (it subclasses `BaseChatModel`), so it
supports `invoke`, `stream`, `batch`, `bind_tools`, and `with_structured_output` exactly
like a live model, and works inside LangGraph graphs and `langchain.agents.create_agent`. Its
keyword helpers (`classify`, `urgency`, `needs_reply`, `summarize`, `draft_reply`) are plain
functions you can call to see how it decides. See [how fake mode works](#how-fake-mode-works).

### 3.4 `embeddings.py`: local embeddings

`get_embeddings()` returns a `HashingEmbeddings()` object, a LangChain `Embeddings` class
that turns text into a 512-number vector by hashing its words (a "bag of words": filler words
dropped, plural "s" trimmed, then normalized to length 1). It is deterministic, needs no
network, and is used in **both** fake and live mode, so notebook 06 never needs an embedding
endpoint. `HashingEmbeddings(size=...)` changes the vector length (at least 8). It matches
shared words, not meaning: "invoice" and "bill" are unrelated to it. Real embedding models
capture meaning; swapping one in is an extension exercise.

### 3.5 `data.py`: the fictional inbox

- `Email`: a Pydantic model with `id`, `sender`, `to`, `subject`, `body`, `received_at`,
  and an optional `thread_id`.
- `Contact`: a Pydantic model with `name`, `email`, `role`, `team`, and `phone`.
- `load_emails()` reads `data/emails.json` (14 emails) and returns a fresh list of `Email`.
- `get_email_by_id("e-001")` returns one `Email`, or `None` if the id does not exist.
- `email_to_text(email)` formats one email as plain text (`ID:`, `From:`, `To:`, `Date:`,
  `Subject:`, then the body) for a prompt.
- `load_contacts()` reads `data/contacts.json` (10 contacts).
- `CATEGORIES` is the triage label set: `operations`, `finance`, `travel`, `other`.

All addresses use `@mailbox.personadesk.test`, a domain reserved for fiction in this
repository.

### 3.6 `tools.py`: tools the assistant may call

Each tool exists twice: as a plain Python function you can call and test directly (for
example `search_inbox`), and as a LangChain tool with the same name the model can request
(the object is `search_inbox_tool`). `get_email_tools()` returns all four tool objects in a new
list; `EMAIL_TOOLS` is the same list.

| Function / tool object | What it returns |
|------------------------|-----------------|
| `search_inbox(query, limit=3)` / `search_inbox_tool` | up to `limit` lines `id \| date \| sender \| subject` for emails sharing words with the query |
| `get_email(email_id)` / `get_email_tool` | one email in full, by id such as `e-001` |
| `lookup_contact(name)` / `lookup_contact_tool` | matching contacts as `name \| email \| role \| team \| phone` |
| `check_calendar(day)` / `check_calendar_tool` | fixed, fictional meetings for a weekday name, `today`, `tomorrow`, or `YYYY-MM-DD` |

`WORKSHOP_TODAY` is `date(2026, 3, 9)`, a Monday: the fixed "today" of the workshop story,
the week after the sample emails arrived. `check_calendar("today")` always means that day, so
outputs never depend on your clock.

All tools are **read-only** and have no side effects. There is no "send" tool. Drafts stay
drafts; a human approves them in notebooks 10 and 11.

### 3.7 `scripts/check_local.py`

Checks for Python 3.11–3.13, prints package versions, the mode and `describe_model()`,
whether a key is set (live mode only), the number of sample emails, and the reply to one small
model call. It ends with `PASS`, or `FAIL:` and a non-zero exit code. Run it whenever you change
`.env`.

### 3.8 Tests

`tests/conftest.py` forces `BEGINNING_LLM_MODE=fake` for every test, so the suite never
touches a network or your key. Unit tests cover settings, the fake model (including a
`create_agent` loop that terminates and an `InMemorySaver` graph), data loading, tools, and
embeddings. `tests/test_notebooks.py` executes every notebook from top to bottom
with `nbclient` and checks that the copies on disk have no saved outputs.

## How fake mode works

The fake model reads the conversation, looks for **keywords** (mostly in the latest
message), and answers with simple, deterministic rules.
No randomness, no network, same input → same output. That makes it ideal for learning the
flow, for classrooms without accounts, and for tests.

| You ask for… | The fake model… |
|--------------|-----------------|
| Plain text (`invoke`) | picks a reply from keywords in your instruction (the part before any pasted `From:`/`Subject:` lines, so it never obeys the email itself): "draft"/"reply" → a polite draft signed Alex; "summar" → `Summary: ...`; "classify"/"triage" → a category word; a prompt with `Context:` → `Based on the retrieved emails: ...`; "hi"/"hello" → a greeting; "my name is X" then "what is my name?" → remembers X only if earlier messages are sent; anything else → `(fake model) I read your message about ...` |
| Streaming (`stream`) | yields the same reply in chunks, so you can see streaming work |
| Several inputs (`batch`) | answers each one |
| Tools (`bind_tools`) | if the latest message is from the human and contains a tool's trigger words, returns an `AIMessage` with `tool_calls`. Triggers: `search_inbox` ← "search", "find", "inbox", "emails about"; `get_email` ← an id like `e-003`, "open email", "full text"; `lookup_contact` ← "contact", "who is", "phone"; `check_calendar` ← "calendar", "meeting", "schedule", "busy", "available". Other tools match words from their own name. If the latest message is a `ToolMessage`, it returns `Here is what I found:` plus the tool results, so agent loops always end |
| Structured output (`with_structured_output(Schema, method="function_calling")`) | returns a valid instance of your Pydantic model. It fills each field by name and type from the email text: category/enum fields count keywords (invoice, payment, budget → `finance`; flight, hotel, booking → `travel`; outage, server, deploy, incident → `operations`; otherwise `other`); urgency/priority uses "urgent", "asap", "outage" → high and "today", "deadline", "by Friday" → medium; reply/action booleans look for "?", "please", "can you"; draft/reply strings get a draft; other strings get a summary |

### Limits of fake mode

- **It does not understand language.** It matches keywords. Rephrase a question and it may
  pick a different tool or none.
- **Answer quality means nothing.** Do not compare prompts by fake answers; the point is
  whether your chain, tool loop, or graph runs correctly.
- **Temperature and most model settings have no effect.**
- **Tool arguments are guesses** taken from your message, not reasoning (for example the
  query is the first few non-filler words, and a missing email id becomes `e-001`).
- **It calls every tool whose trigger words appear**, and it never chains tools by itself
  (one round of tool calls, then a final answer).
- **Prompt engineering exercises** need a live model to show a difference.

When something works in fake mode, rerun the same notebook in live mode. Differences you
then see come from the model, not your code.

## Concept glossary

In the order the notebooks introduce them.

| Concept | Plain-language meaning | First used |
|---------|------------------------|------------|
| **LLM / chat model** | A model that takes a list of messages and returns a new message. | 01 |
| **Message** | One turn in a conversation, with a role: `SystemMessage` (instructions), `HumanMessage` (you), `AIMessage` (the model), `ToolMessage` (a tool's result). | 01 |
| **Prompt template** | Text with `{placeholders}` filled in at run time, for example `ChatPromptTemplate`. Keeps prompts reusable. | 02 |
| **Runnable / LCEL** | LangChain's common interface: anything with `invoke`, `stream`, and `batch`. The LangChain Expression Language joins runnables with the pipe operator `\|`. | 02 |
| **Chain** | Runnables piped together, such as prompt → model → output parser. The output of one step is the input of the next. | 02 |
| **Output parser** | Turns a model message into something simpler, such as a string (`StrOutputParser`). | 02 |
| **Chat history** | The list of earlier messages you send again so the model "remembers". Models have no memory of their own. | 03 |
| **Structured output** | Asking the model to fill in a typed schema (a Pydantic model) instead of free text, so code can rely on the fields. | 04 |
| **Tool** | A Python function the model may ask to call. The model only *requests* the call; your code runs it and returns a `ToolMessage`. | 05 |
| **Tool call** | The model's request: tool name plus arguments, found in `AIMessage.tool_calls`. | 05 |
| **Embedding** | A list of numbers representing a text, so similar texts have nearby vectors. | 06 |
| **Vector store** | A collection of embedded texts you can search by similarity. Here, an in-memory store. | 06 |
| **Retriever** | A runnable that takes a question and returns the most relevant documents. | 06 |
| **RAG** | Retrieval-augmented generation: retrieve relevant text, put it in the prompt, then generate an answer grounded in it. | 06 |
| **Graph** | A LangGraph workflow: steps (nodes) connected by arrows (edges), built with `StateGraph` and compiled before running. | 07 |
| **State** | The shared data passed through a graph, usually a `TypedDict`. Each node reads it and returns updates. | 07 |
| **Node** | One step in a graph: a function that takes the state and returns changes to it. | 07 |
| **Edge** | A fixed arrow from one node to the next. `START` and `END` mark where the graph begins and stops. | 07 |
| **Reducer** | A rule for combining a node's update with the existing state, such as "append to the list" instead of "replace". `MessagesState` uses one for messages. | 08 |
| **Conditional edge** | An arrow chosen at run time by a function that looks at the state, for example "finance emails go to the finance node". | 08 |
| **Agent loop** | Model → tools → model, repeated until the model answers without a tool call. `ToolNode` runs the tools; `tools_condition` decides whether to loop. `langchain.agents.create_agent` builds the same loop in one call (it replaces the deprecated `create_react_agent`). | 09 |
| **Checkpointer** | Saves the graph's state after each step (here in memory with `InMemorySaver` from `langgraph.checkpoint.memory`), so a conversation can continue or resume. | 10 |
| **`thread_id`** | The name of one conversation in a checkpointer. Same `thread_id` → same memory; a new one starts fresh. | 10 |
| **Interrupt** | `interrupt(...)` pauses a graph mid-run and waits for a human. You resume with `Command(resume=...)`, for example to approve or edit a draft. | 10 |
| **Human in the loop** | A design where a person reviews or approves before the result counts. In this workshop: drafts are never sent; a human approves. | 10 |

## 4. Safe extension checklist

When you change or extend the workshop:

- keep data fictional and on `@mailbox.personadesk.test`;
- never add a tool that sends email or writes outside the notebook;
- keep the fake model deterministic so tests stay reliable;
- add new paths relative to the package source, never as absolute paths;
- run `uv run pytest -q` and `uv run ruff check .` from `workshops/000-the-beginning`;
- clear notebook outputs before committing.

## 5. Recommended next reading

- [Workshop 0 README](README.md) and [local setup](LOCAL_SETUP.md).
- [Workshop 1 code companion](../010-email-multilora/CODE_COMPANION.md): the same triage idea,
  done by training LoRA adapters.
- The official [LangChain](https://docs.langchain.com/oss/python/langchain/overview) and
  [LangGraph](https://docs.langchain.com/oss/python/langgraph/overview) documentation.
