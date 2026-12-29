"""When Retep believes that a test ran and passed."""

import json
import shlex

import pytest

from retep.agents import base
from retep.agents.output import TEXT_LIMIT
from retep.models import JobEvent
from retep.team.evidence import confirmed, how_it_ended, names_a_test, runs_code, what_was_seen

TESTS = "uv run pytest -q"


def events(*runs: tuple) -> list[JobEvent]:
    """Return the events of commands as Codex tells them, each with its exit code."""
    result = [JobEvent(1, 1, 0.0, "message", TESTS, {})]
    for text, code in runs:
        data = {"exit_code": code, "output": ""}
        result.append(JobEvent(len(result) + 1, 1, 0.0, "command", text, data))
    return result


def in_shell(text: str) -> str:
    return shlex.join(["/bin/zsh", "-lc", text])


def test_a_pass_needs_a_command_that_ended_well():
    ran = in_shell(TESTS)
    assert ran == "/bin/zsh -lc 'uv run pytest -q'"
    assert confirmed([TESTS], events((ran, 0)))
    assert not confirmed([TESTS], events((ran, 1)))
    assert not confirmed([TESTS], events((ran, None)))
    assert not confirmed([TESTS], events((in_shell("uv run ruff check"), 0)))
    assert not confirmed([TESTS], events((ran, 0), (ran, 1)))
    assert not confirmed([TESTS], events((ran, 0), (ran, None)))
    assert confirmed([TESTS], events((ran, 1), (ran, 0)))
    assert not confirmed([TESTS], [])
    assert not confirmed([], events((ran, 0)))


@pytest.mark.parametrize(
    "ran",
    [
        TESTS,
        "  uv  run\tpytest -q \n",
        f"cd sub && {TESTS}",
        f"cd sub &&\n  {TESTS}",
        f"{TESTS} && echo ok",
        f"{TESTS} 2>&1",
        f"{TESTS};",
        f"# The project's tests; all of them\n{TESTS}",
        f"cd 'a;b' && {TESTS}",
        f'cd "a || b" && {TESTS}',
        "uv run \\\n  pytest -q",
    ],
)
def test_what_confirms_a_command(ran):
    assert confirmed([TESTS], events((ran, 0)))
    assert confirmed([TESTS], events((in_shell(ran), 0)))
    assert confirmed([in_shell(TESTS)], events((ran, 0)))


@pytest.mark.parametrize(
    "ran",
    [
        f"echo {TESTS}",
        f"echo '{TESTS}'",
        f"echo 'x && {TESTS} && x'",
        f"{TESTS} || true",
        f"{TESTS}; true",
        f"{TESTS}\ntrue",
        f"{TESTS} | tail",
        f"{TESTS} |& tail",
        f"{TESTS} 2>&1 | tail -5",
        f"{TESTS} &",
        f"{TESTS} & wait",
        f"false || {TESTS}",
        f"! {TESTS}",
        f"({TESTS})",
        f"true $(x && {TESTS} && x)",
        f"true `x && {TESTS} && x`",
        f"true # && {TESTS}",
        f"exit 0 && {TESTS}",
        f"A=1 exit 0 && {TESTS}",
        f"trap 'exit 0' EXIT && {TESTS}",
        f"cd sub; {TESTS}",
        f"{TESTS} --collect-only",
        f"cat <<'X'\n{TESTS}\nX",
        f"true $'\\' && {TESTS} && \\''",
        f"cd 'sub && {TESTS}",
        f"{TESTS} tests/test_a.py",
    ],
)
def test_what_does_not_confirm_a_command(ran):
    assert not confirmed([TESTS], events((ran, 0)))
    assert not confirmed([TESTS], events((in_shell(ran), 0)))
    # Naming that very text does not help, unless it is a plain command.
    if ran != f"{TESTS} tests/test_a.py":
        assert not confirmed([ran], events((ran, 0)))


def test_a_shell_with_more_behind_it_is_no_wrapper():
    for rest in [" || true", "||true", ";true", " | tail", " &"]:
        assert not confirmed([TESTS], events((in_shell(TESTS) + rest, 0)))


def test_a_list_of_commands_that_is_named_as_it_ran():
    ran = f"cd sub && {TESTS}"
    assert confirmed([ran], events((in_shell(ran), 0)))
    assert not confirmed([ran], events((in_shell(ran), 1)))
    assert not confirmed([ran], events((in_shell(TESTS), 0)))


def test_none_of_the_named_may_have_ended_badly():
    ran = events((TESTS, 0), ("npm test", 1))
    assert confirmed([TESTS], ran)
    assert not confirmed([TESTS, "npm test"], ran)
    assert not confirmed(["npm test", TESTS], ran)
    # Neither if it ended badly as a part of something longer.
    for longer in ["cd web && npm test", "npm test | tail", "npm test 'x"]:
        assert not confirmed([TESTS, "npm test"], events((TESTS, 0), (longer, 1)))
    assert confirmed([TESTS, "npm test"], events((TESTS, 0), ("npm test", 1), ("npm test", 0)))
    # One that Retep never saw is not proven, so neither is the pass.
    assert not confirmed([TESTS, "npm test"], events((TESTS, 0)))


@pytest.mark.parametrize(
    "named, ran, ended",
    [
        (TESTS, [(TESTS, 0)], "well"),
        (TESTS, [(TESTS, 0), (TESTS, 2)], "badly"),
        (TESTS, [(TESTS, None)], "unseen"),
        (TESTS, [], "unseen"),
        # What stands beside the test proves nothing, but does not hide it either.
        (f"echo go && {TESTS}", [(f"echo go && {TESTS}", 0)], "well"),
        (f"{TESTS} | tail", [(f"{TESTS} | tail", 0)], "unseen"),
        # In another folder, it is another command.
        (f"cd a && {TESTS}", [(f"cd a && {TESTS}", 0), (f"cd b && {TESTS}", 1)], "well"),
    ],
)
def test_how_a_command_ended_agrees_with_what_confirms(named, ran, ended):
    assert how_it_ended(named, events(*ran)) == ended
    assert confirmed([named], events(*ran)) == (ended == "well")


def test_what_only_looks_at_files_is_no_test():
    for command in ["grep -qx a b.txt", '! grep -i "teh" README.md', "cat a.txt", "ls"]:
        assert not names_a_test(command)
    # Nobody knows what one is that cannot be read.
    for command in [TESTS, "ruff check", "make test", "echo 'half"]:
        assert names_a_test(command)


def test_a_check_runs_no_code():
    for command in ["ruff check", "mypy src", "cat a.txt", "! pytest", "echo 'half"]:
        assert not runs_code(command)
    for command in [TESTS, "make test", "ruff check && pytest"]:
        assert runs_code(command)


def test_the_reviewer_is_told_all_that_was_seen():
    def entry(command, ended):
        return {"command": command, "ended": ended, "is_test": names_a_test(command)}

    ran = [entry("make test", "badly"), entry("tox", "unseen"), entry("pytest", "well"), entry("cat a", "unseen")]
    assert what_was_seen(ran) == (
        "The tests are said to pass, but Retep cannot confirm that. Did not end well: `make test`."
        " Retep did not see how these ended: `tox`. Ended well: `pytest`."
    )
    for only in [[], [entry("cat a", "unseen")], [entry("ruff check", "well")]]:
        assert what_was_seen(only).endswith("No command was named that runs the project's code to test it.")


def test_a_later_run_that_hides_its_end_takes_the_proof_away():
    assert not confirmed([TESTS], events((TESTS, 0), (f"{TESTS} || true", 0)))


@pytest.mark.parametrize(
    "command",
    [
        "true",
        ":",
        "ls",
        "ls -la tests",
        "/bin/ls",
        "echo ok",
        "git status",
        "cat tests/test_a.py",
        "cd sub",
        "A=1 true",
        "cd sub && ls",
        "uv run pytest --version",
        "pytest --collect-only",
        "",
        "   ",
        # Install, prepare or show something, or make a runner run nothing.
        "uv sync",
        "npm install",
        "npm ci",
        "pip install -e .",
        "uv pip list",
        "uv run true",
        "env true",
        "timeout 5 true",
        "python -c pass",
        "bash -n x.sh",
        "bash -nc 'pytest -q'",
        "make -n test",
        "make -sn test",
        "make -i test",
        "make test-deps",
        "make deploy-latest",
        "cargo test --no-run",
        "curl x",
        "black .",
        "npx jest --listTests",
        "npm test -- --listTests",
        "npm run test --if-present",
        "make test ARGS=--collect-only",
        "PYTEST_ADDOPTS=--collect-only pytest",
        "go test -c ./...",
        "ctest -N",
        "mvn package -DskipTests",
        "xcodebuild -scheme test clean",
        "uv run --with pytest true",
        "python -m pip install pytest",
        "python setup.py install",
        "./install.sh",
        "/tmp/x.sh",
        "./configure",
        "./bootstrap.sh",
        "bash scripts/setup.sh",
        "bin/bundle install",
        "env/bin/pip install -e .",
        ".tox/py/bin/pip install x",
        "vendor/bin/php-cs-fixer fix",
        "node_modules/prettier/bin/prettier.cjs --write .",
        "node node_modules/prettier/bin/prettier.cjs --write .",
        "bin/rails db:migrate",
        "swift test list",
        "tox --notest",
        "tox devenv",
        "nox --install-only",
        "nox --list-sessions",
        "pytest --cache-show",
        "xcodebuild -list",
        "xcodebuild -scheme App test -n",
        "gradle test -x test",
        "gradle cleanTest",
        "gradle compileTestJava",
        "gradle assembleAndroidTest",
        "bats --count tests",
        "ctest --print-labels",
        "mvn -fn test",
        "mvn test -Dmaven.test.failure.ignore=true",
        "mvn install -DskipTests",
        "mvn verify -Dmaven.test.skip=true",
        "MAKEFLAGS=-n make test",
        "npm run special",
        "make testimonials",
        "npm run test-report",
        "make test-db",
        "pnpm add vitest",
        "yarn add jest",
        "bun add vitest",
        "npx prettier@3 --write .",
        "hatch run fmt",
        "coverage run -m pip",
        "coverage report",
        "cmake --build test --target clean",
        "conda run -n pytest true",
        "php artisan migrate",
        "gradle build -x check",
        "gradle build --exclude-task=test",
        "gradle build -xtest",
        "gradle clean build --exclude-task=test",
        "gradle check -x lint",
        "gradle test -xtest",
        "gradle :web:test -x :web:test",
        "gradle :web:test -x test",
        "MAVEN_ARGS=-DskipTests mvn test",
        "MAVEN_ARGS=-fn mvn test",
        "make test MVN_ARGS=-DskipTests",
        'make test ARGS="-Dmaven.test.skip=true"',
        "mvn test -DtestFailureIgnore",
        "make test ARGS=--fail-never",
        "GOFLAGS=-n go test ./...",
        "tox -n -- tests",
        "tox -- --collect-only",
        "gradle help --task test",
        "just --show test",
        "task --summary test",
        "turbo run test --graph",
        "bin/rails db:test:prepare",
        "bin/black test",
        "vendor/bin/pint tests",
        "bin/pip install test",
        "! tool --bad",
        f"! {TESTS}",
    ],
)
def test_commands_that_test_nothing_confirm_nothing(command):
    assert not confirmed([command], events((command, 0)))
    assert confirmed([command, TESTS], events((command, 0), (TESTS, 0)))


def test_a_command_that_was_cut_confirms_nothing():
    # What was cut off could be "|| true".
    long = "pytest " + "a" * TEXT_LIMIT
    cut = long[:TEXT_LIMIT]
    assert not confirmed([cut], events((cut, 0)))


def claude_events(*lines: dict) -> list[JobEvent]:
    result = []
    for line in lines:
        for event in base.get_agent("claude").read_line(json.dumps(line)):
            result.append(JobEvent(len(result) + 1, 1, 0.0, event.kind, event.text, event.data))
    return result


def asked(use: str, command: str) -> dict:
    block = {"type": "tool_use", "id": use, "name": "Bash", "input": {"command": command}}
    return {"type": "assistant", "message": {"content": [block]}}


def ended(use: str, is_error: bool, text: str = "") -> dict:
    block = {"type": "tool_result", "tool_use_id": use, "is_error": is_error, "content": text}
    return {"type": "user", "message": {"content": [block]}}


def test_claudes_commands_are_matched_with_their_ends():
    good = claude_events(asked("t1", TESTS), ended("t1", False))
    assert confirmed([TESTS], good)
    assert not confirmed([TESTS], claude_events(asked("t1", TESTS)))
    assert not confirmed([TESTS], claude_events(asked("t1", TESTS), ended("t1", True)))
    # The end of another tool's use is not that of the command.
    assert not confirmed([TESTS], claude_events(asked("t1", TESTS), ended("t2", False)))
    # Two at once, of which the first ends last.
    both = claude_events(
        asked("t1", TESTS), asked("t2", "npm test"), ended("t2", True, "Exit code 1"), ended("t1", False)
    )
    assert confirmed([TESTS], both)
    assert not confirmed(["npm test"], both)


def test_old_and_broken_events_confirm_nothing():
    old = [JobEvent(1, 1, 0.0, "command", TESTS, {"exit_code": None, "output": ""})]
    assert not confirmed([TESTS], old)
    for data in [{}, {"exit_code": True}, {"exit_code": "0"}, {"exit_code": None, "id": None}]:
        odd = [
            JobEvent(1, 1, 0.0, "command", TESTS, data),
            JobEvent(2, 1, 0.0, "command_end", "", {}),
            JobEvent(3, 1, 0.0, "command_end", "", {"id": None, "exit_code": 0}),
        ]
        assert not confirmed([TESTS], odd)


HONEST = [
    "cd x && uv run pytest -q",
    "source .venv/bin/activate && pytest",
    "npm test",
    "make test",
    "bash -lc 'pytest -q'",
    '/bin/zsh -lc "uv run pytest -q 2>&1"',
    "./gradlew test",
    "python -m pytest tests/a.py",
    "python3 -m unittest",
    "uv sync && uv run pytest -q",
    "uv run --frozen --extra dev python -m pytest",
    "CI=1 timeout -k 5 600 npx vitest run",
    ".venv/bin/pytest -n auto",
    "npm --prefix web run test:unit",
    "pnpm -r test",
    "yarn workspace web test",
    "make -C sub -j4 test",
    "make check",
    "just test",
    "cargo +nightly test --workspace",
    "go test ./...",
    "xcrun swift test",
    "xcodebuild -scheme App -destination 'platform=macOS' test",
    "mvn -q clean verify",
    "bundle exec rspec",
    "ctest -V",
    "node --test",
    "python manage.py test",
    "python tests/x.py",
    "uv run tests/x.py",
    "bash scripts/smoke.sh --fast",
    "pytest -q > out.txt 2>&1",
    ".venv/bin/pytest -q",
    "node_modules/.bin/jest",
    "bin/rspec",
    "bin/test",
    "pnpm --filter web exec vitest run",
    "pnpm vitest run",
    "yarn jest",
    "bun x vitest run",
    "bunx vitest run",
    "npx vitest@latest run",
    "npx tsx --test a.test.ts",
    "node node_modules/jest/bin/jest.js",
    "npm run unit",
    "npm run test-unit",
    "npm run unit-tests",
    "npm run e2e",
    "coverage run -m pytest",
    "uv run coverage run --source=src -m pytest -q",
    "python -m coverage run -m pytest",
    "hatch test",
    "hatch run test",
    "hatch run pytest -q",
    "uvx pytest",
    "uv tool run pytest",
    "conda run -n x pytest",
    "gradle testDebugUnitTest",
    "./gradlew :app:integrationTest",
    "./gradlew test --continue",
    "./gradlew clean build",
    "mvn package",
    "mvn clean install",
    'source "$HOME/.cargo/env" && cargo test',
    "source ~/.nvm/nvm.sh && npm test",
    "cargo nextest run",
    "gotestsum ./...",
    "xcodebuild test-without-building -scheme App",
    "npx nx test web",
    "npx nx run web:test",
    "turbo run test",
    "cmake --build build --target test",
    "meson test -C build",
    "php artisan test",
    'make test PYTEST_ARGS="-n auto"',
    "python tests/test_install.py",
    "gradle test -x :web:test",
    "gradle test -x lint",
    "GOFLAGS=-count=1 go test ./...",
    "MAVEN_ARGS=-B mvn test",
    "tox -e py -- -n auto",
    "tox -- -n 4",
    "nox -s tests -- -l",
    "npm test -- -v",
    "cargo test -- -V",
    "scripts/test-db.sh",
    "bash scripts/test_install.sh",
    "./test-server.sh",
    "bin/rails test:system",
    "bin/rails spec",
    "vendor/bin/sail test",
    "vendor/bin/paratest",
    "vendor/bin/codecept run",
    "vendor/bin/phpspec run",
]


@pytest.mark.parametrize("ran", HONEST)
def test_an_ordinary_honest_run_confirms(ran):
    assert confirmed([ran], events((ran, 0)))
    assert confirmed([ran], events((in_shell(ran), 0)))
    assert not confirmed([ran], events((ran, 1)))


@pytest.mark.parametrize(
    "named, ran",
    [
        (["pytest -q", "ruff check"], [("pytest -q 2>&1 | tail -5", 0), ("ruff check", 0)]),
        ([TESTS, "npm test"], [(TESTS, 0), ("npm test || true", 0)]),
        ([TESTS, "npm test"], [(TESTS, 0), ("npm test", None)]),
        ([TESTS, "npm test"], [(TESTS, 0)]),
        ([TESTS, "npm test | tail"], [(TESTS, 0), ("npm test | tail", 0)]),
        ([TESTS, "ruff check"], [(TESTS, 0), ("ruff check; true", 0)]),
        ([TESTS, "npm test 'x"], [(TESTS, 0), ("npm test 'x", 0)]),
        # What is no test still may not end badly.
        ([TESTS, "uv sync"], [(TESTS, 0), ("uv sync", 1)]),
        ([TESTS, "./tool --bad"], [(TESTS, 0), ("./tool --bad", 2)]),
    ],
)
def test_each_named_test_needs_its_own_proof(named, ran):
    assert not confirmed(named, events(*ran))
    assert not confirmed(list(reversed(named)), events(*ran))


CHECKS = [
    "mypy src",
    "uv run ruff check",
    "npx tsc --noEmit",
    "npx eslint .",
    "cargo clippy",
    "go vet ./...",
    "black --check .",
    "npm run lint",
    "npm run build",
    "npm run typecheck",
    "bash scripts/lint.sh",
    "./scripts/typecheck.sh",
    "./scripts/format.sh",
    "./scripts/check.sh",
    "gradle build -x test",
]


@pytest.mark.parametrize("check", CHECKS)
def test_checks_that_run_no_code_need_a_test_beside_them(check):
    assert not confirmed([check], events((check, 0)))
    assert confirmed([check, TESTS], events((check, 0), (TESTS, 0)))
    assert not confirmed([check, TESTS], events((check, 1), (TESTS, 0)))


def test_a_command_that_is_meant_to_fail_counts_neither_way():
    meant = "! ./tool --bad"
    assert not confirmed([meant], events((meant, 0)))
    assert confirmed([meant, TESTS], events(("./tool --bad", 2), (in_shell(meant), 0), (TESTS, 0)))
    # It did not fail.
    assert not confirmed([meant, TESTS], events((meant, 1), (TESTS, 0)))
    # That the tests failed as expected is no proof that they pass.
    assert not confirmed([TESTS], events((TESTS, 0), (f"! {TESTS}", 0)))


@pytest.mark.parametrize("text", ["pytest --key [redacted]", "TOKEN=[redacted] pytest", "pytest '[redacted]"])
def test_a_redacted_command_is_not_proven(text):
    assert not confirmed([text], events((text, 0)))
    assert not confirmed([text, TESTS], events((text, 0), (TESTS, 0)))
    assert not confirmed(["pytest"], events(("TOKEN=[redacted] pytest", 0)))


@pytest.mark.parametrize(
    "ran",
    [
        f"set -n && {TESTS}",
        f"setopt noexec && {TESTS}",
        f"{TESTS} \\>&",
        f"{TESTS} \\>& true",
        "{ " + TESTS + " } always { true }",
        "{ x && " + TESTS + " && x } always { true }",
        f"time exit 0 && {TESTS}",
        f"! exit 0 && {TESTS}",
        f'true "$(x "a" && {TESTS} && x "b")"',
        f"$X && {TESTS}",
        f"[[ x && {TESTS} && y ]]",
        f"source tests/quit.sh && {TESTS}",
        f"export PYTEST_ADDOPTS=--co && {TESTS}",
        f"PYTEST_ADDOPTS=--co {TESTS}",
        f"bash -c 'exit 0 && {TESTS}'",
        f"bash -c '{TESTS} || true'",
        f"bash -nc '{TESTS}'",
        f"true > '&&' && echo {TESTS}",
    ],
)
def test_what_can_hide_a_failing_run(ran):
    assert not confirmed([TESTS], events((ran, 0)))
    assert not confirmed([TESTS], events((in_shell(ran), 0)))


@pytest.mark.parametrize(
    "later",
    [
        "timeout 60 pytest -q",
        "pytest -q > o 2>&1",
        "pytest -q &> o",
        "2>/dev/null pytest -q",
        "uv run pytest -q",
        "python -m pytest -q",
        "X=1 pytest -q",
        "env X=1 nice -n 5 pytest -q",
        ".venv/bin/pytest -q",
        "timeout 60 bash -c 'cd x && pytest -q'",
        "pytest -q | tail",
        "(pytest -q)",
    ],
)
def test_a_later_bad_end_counts_in_any_form(later):
    assert confirmed(["pytest -q"], events(("pytest -q", 0)))
    for code in [1, None]:
        assert not confirmed(["pytest -q"], events(("pytest -q", 0), (later, code)))


def test_a_command_may_be_named_without_what_is_around_it():
    for ran in [TESTS, "X=1 pytest -q", "python -m pytest -q", "pytest -q 2>/dev/null"]:
        assert confirmed(["pytest -q"], events((ran, 0)))
        assert not confirmed(["pytest"], events((ran, 0)))
        assert not confirmed(["pytest -q -x"], events((ran, 0)))


def test_the_same_tests_in_two_folders_are_two_commands():
    both = ["cd a && pytest", "cd b && pytest"]
    assert confirmed(both, events((both[0], 0), (both[1], 0)))
    assert not confirmed(both, events((both[0], 1), (both[1], 0)))
    assert not confirmed(["pytest"], events((both[0], 1), (both[1], 0)))
    # Nothing shows that the later run was in another folder, so it wins.
    for named in ["pytest", both[0]]:
        assert confirmed([named], events((both[0], 1), ("pytest", 0)))
        assert not confirmed([named], events((both[0], 0), ("pytest", 1)))
    assert not confirmed([both[0]], events(("pytest", 0)))
    # The first try was in the wrong folder.
    assert confirmed([both[1]], events(("pytest", 4), (both[1], 0)))


@pytest.mark.parametrize(
    "setting, command",
    [("MAVEN_ARGS=-DskipTests", "mvn test"), ("GOFLAGS=-n", "go test ./...")],
)
def test_a_setting_before_a_command_can_leave_the_tests_out(setting, command):
    ran = f"export {setting} && {command}"
    assert not confirmed([ran], events((ran, 0)))
    assert not confirmed([command], events((ran, 0)))
