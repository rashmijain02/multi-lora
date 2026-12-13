# Local setup

All examples start at the `multi-lora` repository root and then enter the workshop folder,
`workshops/000-the-beginning`. Windows PowerShell is the primary path; macOS and Linux
equivalents follow each step.

You need no GPU, no cloud account, and no API key for the default **fake** model. A live
model is optional and can be added later (step 3).

## Requirements

- Python 3.11–3.13. `uv` can install one for you if you do not have it.
- [uv](https://docs.astral.sh/uv/), the package and environment manager used by every
  workshop in this repository.
- Internet access once, to download packages. After that the fake model works offline.
- Optional: VS Code with the Python and Jupyter extensions, if you prefer it to JupyterLab.
- Optional for live mode: a LiteLLM proxy, an Ollama install, or an OpenAI API key.

The workshop creates its own `.venv` inside `workshops/000-the-beginning`. It does not touch
your system Python or any other workshop's environment.

## 1. Install uv

Windows PowerShell (either option):

```powershell
winget install --id=astral-sh.uv -e
# or the official installer script, for this process only:
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

If script execution is blocked, follow your organization's policy; do not weaken the
machine-wide execution policy. Open a **new** terminal afterwards so `uv` is on your `PATH`.

macOS or Linux:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
# or on macOS with Homebrew:
brew install uv
```

Check it works, and install a Python if you need one:

```powershell
uv --version
uv python install 3.12
```

## 2. Create the environment

Windows PowerShell:

```powershell
Set-Location workshops\000-the-beginning
uv sync --extra dev
Copy-Item .env.example .env
```

macOS or Linux:

```bash
cd workshops/000-the-beginning
uv sync --extra dev
cp .env.example .env
```

`uv sync` reads `pyproject.toml` and the committed `uv.lock`, creates `.venv`, and installs
LangChain, LangGraph, `langchain-openai`, Pydantic, NumPy, `python-dotenv`, and the workshop's
own `beginning_workshop` package. The `dev` extra adds Jupyter (JupyterLab and `ipykernel`),
`nbclient`/`nbformat` for the notebook tests, pytest, and ruff.

`.env` is your private settings file. It is ignored by Git. As copied, it sets
`BEGINNING_LLM_MODE=fake` and lists the LiteLLM, Ollama, and OpenAI setups as commented-out
lines. `.env.example` only holds placeholders such as `REPLACE_WITH_YOUR_OPENAI_KEY`; never put
a real key in it.

## 3. Choose a model backend

The workshop reads four settings. Values already set in your shell win over `.env`.

| Setting | Meaning |
|---------|---------|
| `BEGINNING_LLM_MODE` | `fake` (the default when unset) or `live` |
| `BEGINNING_MODEL` | Live only: the model name your backend expects |
| `OPENAI_BASE_URL` | Live only: the OpenAI-compatible endpoint |
| `OPENAI_API_KEY` | Live only: the key for that endpoint |

Every live backend is called through the same OpenAI-compatible client, so you change only
`.env`: set `BEGINNING_LLM_MODE=live`, then uncomment the three lines for your backend and fill
in the values. Any value other than `fake` or `live` stops with an error that names the
setting. After any change, **restart the notebook kernel** (or rerun `check_local.py`).

### Fake (default, offline)

Leave `.env` as copied, or set:

```dotenv
BEGINNING_LLM_MODE=fake
```

The fake model is built into the workshop package. It makes no network calls and always
gives the same answer for the same input. See
[how fake mode works](CODE_COMPANION.md#how-fake-mode-works) for what it can and cannot do.

### LiteLLM proxy

Use this when you have a [LiteLLM](https://docs.litellm.ai/) proxy running locally in front
of hosted models. Start the proxy as its documentation describes, bound to `127.0.0.1` on
port 4000. Then in `.env`:

```dotenv
BEGINNING_LLM_MODE=live
BEGINNING_MODEL=claude-haiku-5.5
OPENAI_BASE_URL=http://127.0.0.1:4000/v1
OPENAI_API_KEY=REPLACE_WITH_YOUR_LITELLM_KEY
```

`BEGINNING_MODEL` must be a model name your proxy serves, such as `claude-haiku-5.5` or
`claude-sonnet-5.5`. The key is the proxy's master key. To list them (Windows uses
`curl.exe` so PowerShell does not substitute its own `curl` alias):

```powershell
curl.exe -s http://127.0.0.1:4000/v1/models -H "Authorization: Bearer REPLACE_WITH_YOUR_LITELLM_KEY"
```

If your proxy routes to GitHub Copilot (`github_copilot/...` models), add this to the proxy's
`config.yaml`. Without it, LiteLLM turns system messages into assistant messages and Claude
models ignore your system prompt:

```yaml
litellm_settings:
  disable_copilot_system_to_assistant: true
```

### Ollama (free, local)

Install [Ollama](https://ollama.com/), make sure it is running (it listens on
`127.0.0.1:11434` by default), and download a model that supports tool calling:

```powershell
ollama pull qwen2.5:7b
```

Then in `.env`:

```dotenv
BEGINNING_LLM_MODE=live
BEGINNING_MODEL=qwen2.5:7b
OPENAI_BASE_URL=http://127.0.0.1:11434/v1
OPENAI_API_KEY=ollama
```

Ollama ignores the key; any non-empty text such as `ollama` works. (If you leave the key
empty, the workshop sends a placeholder for you.)
A 7B model runs on a laptop CPU but is slow; expect several seconds per answer.

### OpenAI

```dotenv
BEGINNING_LLM_MODE=live
BEGINNING_MODEL=gpt-4o-mini
OPENAI_BASE_URL=https://api.openai.com/v1
OPENAI_API_KEY=REPLACE_WITH_YOUR_OPENAI_KEY
```

Hosted calls cost money. The notebooks make few, short calls, but keep an eye on usage.

### Switching for one terminal only

You can override `.env` without editing it:

```powershell
$env:BEGINNING_LLM_MODE = "fake"
```

```bash
export BEGINNING_LLM_MODE=fake
```

## 4. Check your setup

From `workshops/000-the-beginning`:

```powershell
uv run python scripts/check_local.py
```

It prints:

- your Python version (3.11–3.13 is required) and the versions of `langchain`,
  `langchain-core`, `langchain-openai`, `langchain-text-splitters`, `langgraph`, `pydantic`,
  and `python-dotenv`;
- `mode:` and `model:`, for example
  `fake offline model (BEGINNING_LLM_MODE=fake): deterministic, no network` or
  `live: qwen2.5:7b at http://127.0.0.1:11434/v1`;
- in live mode, `api key set: yes` or `no` (never the key itself);
- the number of sample emails (14);
- `model says:` and the reply to one small model call, then `PASS`.

If anything fails it prints `FAIL:` with the error and exits with a non-zero code; see
[troubleshooting](#troubleshooting).

## 5. Open the notebooks

### JupyterLab

From `workshops/000-the-beginning`:

```powershell
uv run jupyter lab notebooks
```

JupyterLab opens in your browser on a `127.0.0.1` address. Start with
`01_first_chat_model.ipynb`. The kernel is the workshop's `.venv`, because `uv run` starts
Jupyter from it.

### VS Code

1. Open `workshops/000-the-beginning/the-beginning.code-workspace` (File → Open Workspace from
   File).
2. Open a notebook from `notebooks/`.
3. Click **Select Kernel** (top right) → **Python Environments** → the `.venv` inside
   `workshops/000-the-beginning`.

If `.venv` is not listed, run `uv sync --extra dev` first, then reload the window.

## 6. Run the tests

From `workshops/000-the-beginning`:

```powershell
uv run pytest -q
uv run ruff check .
```

The tests force fake mode (whatever your `.env` says), check the package helpers, run a
`create_agent` loop and an `InMemorySaver` graph against the fake model, and execute every
notebook from top to bottom (up to 120 s per notebook). They also confirm the committed
notebooks have no saved outputs. Run one test with,
for example, `uv run pytest tests/test_fake_model.py -q`.

## Clear notebook outputs

Saved outputs can contain local paths, model responses, or settings. Clear them before you
commit or share a notebook. From `workshops/000-the-beginning`:

```powershell
uv run jupyter nbconvert --clear-output --inplace notebooks/*.ipynb
```

In JupyterLab you can also use **Edit → Clear Outputs of All Cells**, then save.

## Troubleshooting

| Symptom | Likely cause and fix |
|---------|----------------------|
| `uv` is not recognized | Open a new terminal after installing, or add uv's install folder to `PATH`. |
| VS Code: kernel not found, or `ModuleNotFoundError: beginning_workshop` | The notebook uses another Python. Run `uv sync --extra dev` in `workshops/000-the-beginning`, then select that folder's `.venv` kernel. In JupyterLab, start it with `uv run jupyter lab`. |
| Settings changes have no effect | Restart the kernel. A shell variable (for example `$env:BEGINNING_LLM_MODE`) overrides `.env`; remove it or change it too. |
| `Connection refused` / `APIConnectionError` | The backend is not running or the URL is wrong. Start LiteLLM or Ollama, and check `OPENAI_BASE_URL` includes the port and ends in `/v1`. |
| `401 Unauthorized` / `AuthenticationError` | Wrong or missing `OPENAI_API_KEY` (an empty key is sent as a placeholder, which LiteLLM and OpenAI reject). For LiteLLM use the proxy's master key, not a provider key. |
| `404` or "model not found" | `BEGINNING_MODEL` is not a name the backend serves. List models (LiteLLM) or `ollama list` (Ollama). |
| `BEGINNING_LLM_MODE must be 'fake' or 'live'` | A typo in the mode. Use exactly `fake` or `live`. |
| Error saying live mode needs a model or base URL | `BEGINNING_LLM_MODE=live` is set but `BEGINNING_MODEL` or `OPENAI_BASE_URL` is empty. Fill them in, or go back to `fake`. |
| Notebook 05, 09, 10, or 11 never calls a tool, or errors on `tools` / `create_agent` | The model lacks tool calling. Use a tool-capable model, such as `qwen2.5:7b` on Ollama or a current Claude or GPT model. |
| Notebook 04 fails to parse structured output | The notebooks call `with_structured_output(..., method="function_calling")`, which needs tool calling. Use a tool-capable model; do not switch the method to `json_schema`, which fewer backends support. |
| Live model ignores the system message (LiteLLM + GitHub Copilot) | Set `litellm_settings.disable_copilot_system_to_assistant: true` in the proxy config and restart the proxy (see [LiteLLM proxy](#litellm-proxy)). |
| Live answers are slow | Normal for local 7B models on CPU. Use fake mode to learn the flow, then rerun a notebook live. |
| A notebook hangs waiting for input | An interactive cell was enabled. Set `INTERACTIVE = False`, or type into the input box and press Enter. |
