"""Every notebook must be saved without outputs and must run top to bottom in fake mode."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import nbformat
import pytest
from jupyter_client.kernelspec import KernelSpecManager
from nbclient import NotebookClient

NOTEBOOK_DIR = Path(__file__).resolve().parents[1] / "notebooks"
NOTEBOOKS = sorted(NOTEBOOK_DIR.glob("*.ipynb"))
TIMEOUT_SECONDS = 120

if not NOTEBOOKS:
    pytest.skip("No notebooks found in notebooks/ yet.", allow_module_level=True)


def _ids(paths: list[Path]) -> list[str]:
    return [path.name for path in paths]


@pytest.mark.parametrize("path", NOTEBOOKS, ids=_ids(NOTEBOOKS))
def test_notebook_is_saved_without_outputs(path: Path) -> None:
    notebook = nbformat.read(path, as_version=4)
    nbformat.validate(notebook)
    assert notebook.metadata.get("kernelspec", {}).get("name") == "python3"
    for index, cell in enumerate(notebook.cells):
        if cell.cell_type != "code":
            continue
        assert cell.get("outputs") == [], f"cell {index} has saved outputs"
        assert cell.get("execution_count") is None, f"cell {index} has an execution count"


@pytest.fixture
def venv_kernel(monkeypatch: pytest.MonkeyPatch) -> None:
    """Put this environment's kernelspecs first so `python3` is the project venv's ipykernel."""
    venv_jupyter = Path(sys.prefix) / "share" / "jupyter"
    extra = os.environ.get("JUPYTER_PATH")
    monkeypatch.setenv(
        "JUPYTER_PATH", os.pathsep.join([str(venv_jupyter), *([extra] if extra else [])])
    )


def test_python3_kernel_is_this_environment(venv_kernel: None) -> None:
    command = KernelSpecManager().get_kernel_spec("python3").argv[0]
    # jupyter_client swaps a bare "python" for the interpreter running this test.
    if command not in ("python", "python3"):
        assert Path(command).resolve() == Path(sys.executable).resolve()


@pytest.mark.parametrize("path", NOTEBOOKS, ids=_ids(NOTEBOOKS))
def test_notebook_runs_in_fake_mode(
    path: Path, monkeypatch: pytest.MonkeyPatch, venv_kernel: None
) -> None:
    # The kernel inherits this process environment: fake mode, no network model calls.
    monkeypatch.setenv("BEGINNING_LLM_MODE", "fake")
    monkeypatch.setenv("PYDEVD_DISABLE_FILE_VALIDATION", "1")
    notebook = nbformat.read(path, as_version=4)
    client = NotebookClient(
        notebook,
        kernel_name="python3",
        timeout=TIMEOUT_SECONDS,
        resources={"metadata": {"path": str(NOTEBOOK_DIR)}},
    )
    client.execute(env=dict(os.environ))
