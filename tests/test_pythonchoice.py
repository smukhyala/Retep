import pytest

from retep import pythonchoice
from retep.agents import base

INTEL = bytes.fromhex("cffaedfe07000001") + bytes(24)
ARM = bytes.fromhex("cffaedfe0c000001") + bytes(24)
UNIVERSAL = bytes.fromhex("cafebabe00000002") + bytes(48)


@pytest.fixture
def intel_uv(tmp_path, monkeypatch):
    """An Intel uv on PATH, on a Mac with Apple Silicon."""
    program = tmp_path / "uv"
    program.write_bytes(INTEL)
    monkeypatch.setattr(pythonchoice.shutil, "which", lambda name: str(program))
    monkeypatch.setattr(pythonchoice, "_is_apple_silicon", lambda: True)
    monkeypatch.delenv("UV_PYTHON", raising=False)
    return program


@pytest.mark.parametrize(
    "content, expected",
    [(INTEL, True), (ARM, False), (UNIVERSAL, False), (b"#!/bin/sh\n", False), (b"", False)],
)
def test_only_an_intel_program_is_intel(tmp_path, content, expected):
    program = tmp_path / "program"
    program.write_bytes(content)
    assert pythonchoice.is_intel_only(program) is expected


def test_a_program_that_cannot_be_read_is_not_intel(tmp_path):
    assert pythonchoice.is_intel_only(tmp_path / "gone") is False


def test_an_intel_uv_is_told_to_use_apple_silicon_python(intel_uv, tmp_path):
    assert pythonchoice.uv_python(tmp_path) == "cpython-macos-aarch64"


@pytest.mark.parametrize(
    "pinned, expected",
    [
        ("3.12\n", "cpython-3.12-macos-aarch64"),
        ("3.12.4", "cpython-3.12.4-macos-aarch64"),
        ("pypy@3.10", None),
        ("3.12\n3.11\n", None),
        ("٣.١٢", None),
    ],
)
def test_a_pinned_version_is_kept(intel_uv, tmp_path, pinned, expected):
    (tmp_path / ".python-version").write_text(pinned)
    assert pythonchoice.uv_python(tmp_path) == expected


def test_a_pin_that_cannot_be_read_is_left_to_uv(intel_uv, tmp_path):
    (tmp_path / ".python-version").write_bytes(b"\xff\xfe")
    assert pythonchoice.uv_python(tmp_path) is None


def requiring(folder, version):
    (folder / "pyproject.toml").write_text(f'[project]\nname = "app"\nrequires-python = "{version}"\n')


@pytest.mark.parametrize(
    "required, expected",
    [
        (">=3.13", "cpython->=3.13-macos-aarch64"),
        ("==3.13.*", "cpython-==3.13.*-macos-aarch64"),
        (">=3.13,<3.14", "cpython->=3.13,<3.14-macos-aarch64"),
        (" >= 3.10, != 3.11.4 , <4 ", "cpython->=3.10,!=3.11.4,<4-macos-aarch64"),
        ("~=3.12.0", "cpython-~=3.12.0-macos-aarch64"),
        (">=3.13.0rc1", "cpython->=3.13.0rc1-macos-aarch64"),
        ("==3.13.1", "cpython-==3.13.1-macos-aarch64"),
    ],
)
def test_the_versions_a_project_requires_go_along(intel_uv, tmp_path, required, expected):
    requiring(tmp_path, required)
    assert pythonchoice.uv_python(tmp_path) == expected


@pytest.mark.parametrize(
    "required",
    [
        "", "3.13", "^3.12", ">=3.12,", ">=3. 12", ">=3.12 <3.14", ">=3.12; rm -rf x", ">=3.12/../../bin/sh",
        ">=3.12-macos-x86_64", ">=3.12\\n", ">=٣.١٢", ">=3.12" + ",>=3.12" * 50,
    ],
)
def test_a_requirement_that_is_no_plain_one_is_left_to_uv(intel_uv, tmp_path, required):
    requiring(tmp_path, required)
    assert pythonchoice.uv_python(tmp_path) is None


@pytest.mark.parametrize(
    "content",
    [
        b"[project", b"\xff\xfe", b"project = 1\n", b"[project]\nrequires-python = 3.13\n",
        b"a = " + b"[" * 100_000, b"#" * 1_100_000,
    ],
)
def test_a_project_file_that_cannot_be_read_is_left_to_uv(intel_uv, tmp_path, content):
    (tmp_path / "pyproject.toml").write_bytes(content)
    assert pythonchoice.uv_python(tmp_path) is None


@pytest.mark.parametrize("content", ["", "[tool.ruff]\n", '[project]\nname = "app"\n'])
def test_a_project_that_requires_no_version_gets_any(intel_uv, tmp_path, content):
    (tmp_path / "pyproject.toml").write_text(content)
    assert pythonchoice.uv_python(tmp_path) == "cpython-macos-aarch64"


def test_a_pin_counts_before_what_is_required(intel_uv, tmp_path):
    requiring(tmp_path, ">=3.12")
    (tmp_path / ".python-version").write_text("3.13\n")
    assert pythonchoice.uv_python(tmp_path) == "cpython-3.13-macos-aarch64"


def test_a_native_uv_and_an_intel_mac_are_left_alone(intel_uv, tmp_path, monkeypatch):
    intel_uv.write_bytes(ARM)
    assert pythonchoice.uv_python(tmp_path) is None
    intel_uv.write_bytes(INTEL)
    monkeypatch.setattr(pythonchoice, "_is_apple_silicon", lambda: False)
    assert pythonchoice.uv_python(tmp_path) is None


def test_without_uv_nothing_is_named(intel_uv, tmp_path, monkeypatch):
    monkeypatch.setattr(pythonchoice.shutil, "which", lambda name: None)
    assert pythonchoice.uv_python(tmp_path) is None


@pytest.mark.parametrize("required", ["==3.13", "== 3", ">=3.12, == 3.13", "==3.13,<4"])
def test_a_version_that_only_looks_like_a_family_is_left_to_uv(intel_uv, tmp_path, required):
    """It means 3.13.0 and nothing else, but in a request to uv it would name any 3.13."""
    requiring(tmp_path, required)
    assert pythonchoice.uv_python(tmp_path) is None


def test_what_the_person_set_stays(intel_uv, tmp_path, monkeypatch):
    monkeypatch.setenv("UV_PYTHON", "3.11")
    assert base.base_environment(tmp_path)["UV_PYTHON"] == "3.11"


def test_the_environment_names_the_python_only_for_a_folder(intel_uv, tmp_path):
    assert base.base_environment(tmp_path)["UV_PYTHON"] == "cpython-macos-aarch64"
    assert "UV_PYTHON" not in base.base_environment()
