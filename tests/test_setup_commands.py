from pathlib import Path

from retep.setup_commands import propose

PIP = "python3 -m venv .venv && .venv/bin/pip install -r requirements.txt"


def make(folder: Path, *names: str) -> Path:
    for name in names:
        (folder / name).write_text("")
    return folder


def test_uv_lock(tmp_path):
    assert propose(make(tmp_path, "uv.lock")) == "uv sync"


def test_pnpm_lock(tmp_path):
    folder = make(tmp_path, "pnpm-lock.yaml")
    assert propose(folder) == "pnpm install --frozen-lockfile"


def test_yarn_lock(tmp_path):
    assert propose(make(tmp_path, "yarn.lock")) == "yarn install --immutable"


def test_package_lock(tmp_path):
    assert propose(make(tmp_path, "package-lock.json")) == "npm ci"


def test_poetry_lock(tmp_path):
    assert propose(make(tmp_path, "poetry.lock")) == "poetry install"


def test_requirements_txt(tmp_path):
    assert propose(make(tmp_path, "requirements.txt")) == PIP


def test_none_found(tmp_path):
    assert propose(make(tmp_path, "README.md", "package.json")) is None


def test_python_and_node_are_joined(tmp_path):
    folder = make(tmp_path, "uv.lock", "package-lock.json")
    assert propose(folder) == "uv sync && npm ci"


def test_requirements_and_node_are_joined(tmp_path):
    folder = make(tmp_path, "requirements.txt", "yarn.lock")
    assert propose(folder) == PIP + " && yarn install --immutable"


def test_first_python_rule_wins(tmp_path):
    folder = make(tmp_path, "uv.lock", "poetry.lock", "requirements.txt")
    assert propose(folder) == "uv sync"


def test_first_node_rule_wins(tmp_path):
    folder = make(tmp_path, "pnpm-lock.yaml", "yarn.lock", "package-lock.json")
    assert propose(folder) == "pnpm install --frozen-lockfile"


def test_lockfile_below_the_top_level_is_ignored(tmp_path):
    (tmp_path / "web").mkdir()
    make(tmp_path / "web", "package-lock.json")
    assert propose(tmp_path) is None


def test_folder_named_like_a_lockfile_is_ignored(tmp_path):
    (tmp_path / "uv.lock").mkdir()
    assert propose(tmp_path) is None
