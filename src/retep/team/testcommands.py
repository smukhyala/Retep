"""Which commands test a project. What is not known here tests nothing.

To add one, add its words to TESTS or CHECKS. The first is the program. Then come its subcommands,
which must be the first words after it, or any of them for the programs in ANYWHERE. Options may
stand anywhere.
"""

import re

RUNS_CODE = "runs code"  # It runs the project's code, so it can confirm a pass.
ONLY_READS = "only reads"  # It checks types, form or whether it builds.
PREPARES = "prepares"  # It tests nothing.

TESTS = """
pytest | py.test | unittest | doctest | tox | nox | nose2 | trial | behave | hatch test | manage.py test
vitest | jest | mocha | ava | jasmine | playwright test | cypress run | node --test | tsx --test | bun test
deno test | cargo test | cargo nextest run | go test | gotestsum | swift test | zig test | zig build test
xcodebuild test | xcodebuild test-without-building | cmake --build test | meson test | ctest | make check
mvn test | mvn package | mvn verify | mvn install | gradle check | gradle build | sbt test | lein test
rspec | rake test | rake spec | rails test | phpunit | paratest | pest | codecept run | phpspec run | artisan test | dotnet test | mix test
flutter test | dart test | stack test | cabal test | bazel test | bats | prove | busted
"""
CHECKS = """
mypy | pyright | basedpyright | ty check | ruff check | ruff format --check | black --check | isort --check
flake8 | pylint | tsc | vue-tsc | svelte-check | eslint | oxlint | biome check | biome lint | biome ci
prettier --check | cargo check | cargo clippy | cargo build | cargo fmt --check | go vet | go build
golangci-lint run | staticcheck | swift build | swiftlint | xcodebuild build
rubocop | phpstan analyse | psalm | dotnet build | shellcheck | next build | vite build
"""
ANYWHERE = ("xcodebuild", "gradle", "mvn", "make", "rake", "cmake")
# Another name for a program, and programs that are themselves the first word of an interpreter.
SAME_AS = {"gradlew": "gradle", "mvnw": "mvn", "gmake": "make"}
RUN_BY_INTERPRETER = ("manage.py", "artisan")

# Programs that run what the project itself has given a name, and the word before that name.
NAMED = {
    "npm": ("run", "run-script"), "pnpm": ("run",), "yarn": ("run",), "bun": ("run",), "deno": ("task",),
    "composer": ("run", "run-script"), "turbo": ("run",), "nx": ("run",), "hatch": ("run",),
    "make": (), "just": (), "task": (),
}
NEEDS_WORD = ("npm", "deno", "hatch")  # Without the word, as in "npm ci", it is something else.
# These also run a program by its own name, some behind one of the words.
RUNS_PROGRAMS = ("pnpm", "yarn", "bun", "hatch")
RUN_WORDS = ("run", "exec", "x", "dlx")

# What a name says, by its words: "test" and "unit" in test:unit. PREPARES outweighs ONLY_READS,
# and that outweighs a test.
NAME_WORDS = {
    PREPARES: """
        install uninstall setup configure bootstrap init provision deps dependencies download fetch sync clean update
        upgrade fix write generate gen seed migrate data db database fixture fixtures image images docker env deploy
        publish release list report reports start serve server dev watcher""",
    ONLY_READS: "lint linter linting check checks typecheck typechecks type types tsc build compile format fmt style",
    RUNS_CODE: """
        test tests testing smoke verify spec specs e2e unit units integration unittest unittests pytest doctest
        doctests ci""",
}
# A file of tests, whatever it is about, such as test_install.py or test-db.sh.
TEST_FILE = re.compile(r"tests?[-_].+|.+[._](test|spec)\.\w+")
# What a program of the project in one of these folders is told, as in "bin/rails test:system".
OWN_FOLDERS = re.compile(r"(\./)?(vendor/)?bin/[^/]+")
TOLD_TO_TEST = re.compile(r"(test|spec)(:.*)?")
# The first words of Gradle tasks that end in "Test", but only prepare one.
GRADLE_PREPARES = ("clean", "assemble", "compile", "install", "uninstall", "package", "process", "generate", "lint")

# The options with a value that can stand before a subcommand, by program.
VALUES = {
    "npm": ("--prefix", "-C", "-w", "--workspace"), "pnpm": ("-C", "--dir", "-F", "--filter"), "yarn": ("--cwd",),
    "bun": ("--cwd", "--filter"), "turbo": ("--filter", "-F"), "hatch": ("-e", "--env"), "go": ("-C",),
    "cargo": ("--manifest-path",), "make": ("-C", "-f", "-I", "-o", "-W"), "rake": ("-f",), "meson": ("-C",),
    "cmake": ("--build", "--config", "-j", "--parallel", "--preset", "-B", "-S"),
    "just": ("-f", "--justfile", "-d", "--working-directory"), "task": ("-d", "--dir", "-t", "--taskfile"),
    "gradle": ("-p", "-b", "-x", "--exclude-task", "--tests", "--task"), "mvn": ("-f", "-pl", "-P", "-s"),
    "xcodebuild": (
        "-project", "-workspace", "-scheme", "-target", "-destination", "-configuration", "-sdk", "-arch", "-testPlan",
        "-derivedDataPath", "-resultBundlePath", "-enableCodeCoverage",
    ),
}

# With one of these, nothing is run, or its end says nothing. Also inside a value, as in ARGS=--help.
NOTHING = (
    "--help", "-h", "--version", "--collect-only", "--collectonly", "--co", "--fixtures", "--markers", "--setup-only",
    "--setup-plan", "--no-run", "--listTests", "--showConfig", "--clearCache", "--list", "--list-tests", "--dry-run",
    "--dry", "--if-present", "--exit-zero", "--show-files", "--show-only", "--init", "--cache-show", "--notest",
    "-DskipTests", "-Dmaven.test.skip", "-Dmaven.test.failure.ignore", "-DtestFailureIgnore", "--fail-never",
)
# The same for one program, only as words of their own.
NOTHING_FOR = {
    "pytest": ("-V",), "mypy": ("-V",), "ruff": ("-V",), "mocha": ("-V",), "cargo": ("-V",), "jest": ("-v",),
    "vitest": ("-v", "list"), "eslint": ("-v",), "tsc": ("-v",), "rspec": ("-v",), "dotnet": ("-t",),
    "tox": ("-l", "-n", "--devenv", "--listenvs", "list", "config", "devenv"),
    "nox": ("-l", "--list-sessions", "--install-only"), "go": ("-n", "-c", "-list"), "swift": ("-l", "list"),
    "ctest": ("-N", "--print-labels"), "bats": ("-c", "--count"), "gradle": ("-m",),
    "mvn": ("-fn",), "turbo": ("--graph",), "nx": ("--graph",),
    "xcodebuild": ("-n", "-dry-run", "-list", "-showBuildSettings"),
    "just": ("-n", "-l", "-s", "--show", "--summary"), "task": ("-n", "-l", "--summary"), "rake": ("-n", "-T", "-P"),
    "make": ("--just-print", "--recon", "--question", "--touch", "--ignore-errors"),
}
# Variables that give a program more options.
OPTIONS_IN = {"GOFLAGS": "go", "MAVEN_ARGS": "mvn"}
# What stands after "--" is for the program that these run.
HAND_ON = ("tox", "nox", "npm", "pnpm", "yarn", "cargo", "gradle")
# make takes its short options together, as in -sn. With i, what fails does not count.
MAKE_NOTHING = re.compile(r"-[a-zA-Z]*[nqti][a-zA-Z]*")

# What runs a script, and the options it may have before it.
INTERPRETERS = {
    re.compile(r"python(3(\.\d+)?)?"): ("-u", "-B", "-I", "-E", "-s", "-P"),
    re.compile(r"(ba|z)?sh"): ("-l", "-e", "-u", "-x", "-eu", "-ex", "-eux"),
    re.compile(r"node|tsx|ts-node|ruby|perl|php|Rscript"): (),
}
# What is in one of these folders is a program, and not a script of the project.
PROGRAM_FOLDERS = ("bin", ".bin", "node_modules", "vendor")


def kind(core: list[str], around: list[str]) -> str | None:
    """Return RUNS_CODE or ONLY_READS for a command that tests, or else None.

    Both are as in shelltext.Command.
    """
    if not core or runs_nothing(around):
        return None
    inner = _behind_interpreter(core)
    if inner is not None:
        return kind(inner, [])
    program = _program(core[0])
    if _runs_nothing(program, core[1:]):
        return None
    places = _word_places(program, core)
    words = [core[place] for place in places]
    if program == "gradle":
        return _kind_of_tasks(core, words)
    if _is_listed(TESTS, program, core, words):
        return RUNS_CODE
    if _is_listed(CHECKS, program, core, words):
        return ONLY_READS
    if program in NAMED:
        found = _kind_of_names(program, words)
        if found is None and program in RUNS_PROGRAMS and places:
            if core[places[0]] in RUN_WORDS:
                places = places[1:]
            if places:
                return kind(core[places[0] :], [])
        return found
    return _kind_of_script(core)


def runs_nothing(words: list[str]) -> bool:
    """Say whether these words, set before a command, could keep it from running anything."""
    for word in words:
        if word.startswith("MAKEFLAGS=") or _has_nothing(word):
            return True
    return False


def _has_nothing(word: str) -> bool:
    program = OPTIONS_IN.get(word.partition("=")[0])
    for part in re.split(r"[\s=]+", word):
        if part in NOTHING or part in NOTHING_FOR.get(program, ()):
            return True
    return False


def _runs_nothing(program: str, words: list[str]) -> bool:
    is_handed_on = False
    for word in words:
        if _has_nothing(word):
            return True
        if word == "--" and program in HAND_ON:
            is_handed_on = True
        if not is_handed_on and word.partition("=")[0] in NOTHING_FOR.get(program, ()):
            return True
        if program == "make" and (MAKE_NOTHING.fullmatch(word) or word.startswith("MAKEFLAGS=")):
            return True
    return False


def _program(word: str) -> str:
    """Return the name of a program without its folder, and without a version as in vitest@latest."""
    name = word.rpartition("/")[2]
    if name.find("@") > 0:
        name = name.partition("@")[0]
    if _is_in_program_folder(word):
        name = re.sub(r"\.[cm]?js$", "", name)
    return SAME_AS.get(name, name)


def _is_in_program_folder(word: str) -> bool:
    for folder in word.split("/")[:-1]:
        if folder in PROGRAM_FOLDERS:
            return True
    return False


def _behind_interpreter(core: list[str]) -> list[str] | None:
    """Return the command that an interpreter is given if that is a program, or None."""
    if len(core) < 2 or not _is_interpreter(core[0]):
        return None
    if core[1] in RUN_BY_INTERPRETER or _is_in_program_folder(core[1]):
        return core[1:]
    return None


def _is_interpreter(word: str) -> bool:
    for interpreter in INTERPRETERS:
        if interpreter.fullmatch(word.rpartition("/")[2]):
            return True
    return False


def _word_places(program: str, core: list[str]) -> list[int]:
    """Return where the words stand that are no options, no values of known ones, and no settings."""
    places = []
    is_value = False
    for place in range(1, len(core)):
        word = core[place]
        if word == "--" and program in HAND_ON:
            break
        if is_value:
            is_value = False
        elif word in VALUES.get(program, ()):
            is_value = True
        elif not word.startswith(("-", "+")) and "=" not in word:
            places.append(place)
    return places


def _is_listed(table: str, program: str, core: list[str], words: list[str]) -> bool:
    for entry in re.split(r"[|\n]", table):
        wanted = entry.split()
        if not wanted or wanted[0] != program:
            continue
        options = []
        subcommands = []
        for word in wanted[1:]:
            if word.startswith("-"):
                options.append(word)
            else:
                subcommands.append(word)
        if program in ANYWHERE:
            is_there = set(subcommands) <= set(words)
        else:
            is_there = words[: len(subcommands)] == subcommands
        if is_there and set(options) <= set(core):
            return True
    return False


def _kind_of_tasks(core: list[str], words: list[str]) -> str | None:
    """Return what the tasks of Gradle do. Any may be named after a part of the project, as in :app:test."""
    left_out = _left_out(core)
    for word in words:
        task = word.rpartition(":")[2]
        # Without a part, a task is left out in all of them.
        if _is_test_task(task) and word not in left_out and task not in left_out:
            return RUNS_CODE
        # These run the tests with much else, so what is left out could be the tests.
        if not left_out and _is_listed(TESTS, "gradle", core, [task]):
            return RUNS_CODE
    return None


def _left_out(core: list[str]) -> list[str]:
    """Return the tasks that a call of Gradle excludes."""
    tasks = []
    for place, word in enumerate(core):
        if word in ("-x", "--exclude-task"):
            tasks.extend(core[place + 1 : place + 2])
        elif word.startswith("--exclude-task="):
            tasks.append(word.partition("=")[2])
        elif word.startswith("-x"):
            tasks.append(word[2:])
    return tasks


def _is_test_task(task: str) -> bool:
    words = _words(task)
    return words != [] and words[-1] in ("test", "tests") and words[0] not in GRADLE_PREPARES


def _kind_of_names(program: str, words: list[str]) -> str | None:
    """Return what the names say that a project gave to its own commands."""
    if program == "yarn" and words[:1] == ["workspace"]:
        words = words[2:]
    if program == "npm" and words[:1] in (["test"], ["t"]):
        return RUNS_CODE
    if words and words[0] in NAMED[program]:
        words = words[1:]
    elif program in NEEDS_WORD:
        return None
    if program not in ANYWHERE:
        words = words[:1]  # The rest is given to the command.
    kinds = []
    for name in words:
        kinds.append(_meaning(name))
    if RUNS_CODE in kinds:
        return RUNS_CODE
    if ONLY_READS in kinds:
        return ONLY_READS
    return None


def _meaning(name: str) -> str | None:
    """Return the first key of NAME_WORDS that a word of this name belongs to, or None."""
    words = _words(name)
    for meaning, known in NAME_WORDS.items():
        if set(words) & set(known.split()):
            return meaning
    return None


def _words(name: str) -> list[str]:
    """Return the words in a name, such as "integration" and "test" in integrationTest."""
    apart = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name)
    return re.findall(r"[a-z0-9]+", apart.lower())


def _kind_of_script(core: list[str]) -> str | None:
    """Return what a file of the project does that is run, or None if this is something else."""
    script = core[0]
    for interpreter, options in INTERPRETERS.items():
        if interpreter.fullmatch(core[0].rpartition("/")[2]):
            words = core[1:]
            while words and words[0] in options:
                words = words[1:]
            if not words or words[0].startswith("-") or "." not in words[0]:
                return None
            script = words[0]
            break
    else:
        # As "uv run" takes one. Anything else without a folder is a program from elsewhere.
        if "/" not in script and not script.endswith(".py"):
            return None
    # Outside the project, it is no part of it.
    if script.startswith(("/", "~")) or ".." in script.split("/") or "://" in script:
        return None
    name = script.rpartition("/")[2]
    if name in (*RUN_BY_INTERPRETER, *SAME_AS):
        return None
    if TEST_FILE.fullmatch(name):
        return RUNS_CODE
    meaning = _meaning(name)
    if meaning == PREPARES:
        return None
    if meaning is None and not _is_in_program_folder(script):
        return RUNS_CODE  # Such as try_export.py, which a tester may write.
    if meaning is None and OWN_FOLDERS.fullmatch(script) and not _is_check(script):
        if len(core) > 1 and script == core[0] and TOLD_TO_TEST.fullmatch(core[1]):
            return RUNS_CODE
    return meaning


def _is_check(script: str) -> bool:
    """Say whether this is a program of CHECKS, for which "test" is only a folder to read."""
    for entry in re.split(r"[|\n]", CHECKS):
        if entry.split()[:1] == [_program(script)]:
            return True
    return False
