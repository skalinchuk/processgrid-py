"""The mutation gate selects shards of the core and counts only killed mutants as caught."""

import fnmatch
import json
import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

from mutation_gate import (
    ROOT,
    GateError,
    ShardScore,
    gate,
    inventory,
    main,
    minimum_score,
    pattern_of,
    read_results,
    score,
    select,
    selected_modules,
    shards,
)

NIGHTLY = ROOT / ".github" / "workflows" / "nightly.yml"


def write(root: Path, relative: str, text: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    """A repository with a core of two shards, an empty sub-package and a root module."""
    write(
        tmp_path,
        "pyproject.toml",
        "[tool.quality-gates]\nmutation-min-score = 100\n"
        '[tool.mutmut]\ndo_not_mutate = ["src/processgrid/core/model/_generated.py"]\n',
    )
    core = "src/processgrid/core"
    write(tmp_path, f"{core}/__init__.py", '"""The core."""\n')
    write(tmp_path, f"{core}/_json.py", "def parse(text):\n    return text\n")
    write(tmp_path, f"{core}/cel/__init__.py", '"""Expressions."""\n')
    write(
        tmp_path,
        f"{core}/cel/checker.py",
        "def check(x):\n"
        "    # The limit is never reached by a test: any value gives the same verdicts.\n"
        "    limit = 3  # pragma: no mutate\n"
        "    return x + limit\n",
    )
    write(tmp_path, f"{core}/schema/__init__.py", "class Type:\n    pass\n")
    write(
        tmp_path,
        f"{core}/schema/types.py",
        "def size(x):\n    return len(x)  # pragma: no mutate - the length is never asked\n",
    )
    write(tmp_path, f"{core}/interpreter/__init__.py", '"""Still empty."""\n')
    write(tmp_path, f"{core}/model/_generated.py", "def generated():\n    return 1\n")
    write(tmp_path, f"{core}/model/__init__.py", '"""Models."""\n')
    return tmp_path


# --- shards and selection ------------------------------------------------------------------------


def test_the_project_requires_every_mutant_killed() -> None:
    assert minimum_score() == 100.0


def test_a_shard_is_a_sub_package_with_code_or_the_root_modules(repository: Path) -> None:
    found = shards(repository)
    assert list(found) == ["cel", "core", "schema"]
    assert [m.as_posix() for m in found["cel"]] == [
        "src/processgrid/core/cel/__init__.py",
        "src/processgrid/core/cel/checker.py",
    ]
    assert [m.name for m in found["core"]] == ["__init__.py", "_json.py"]


def test_the_shards_of_the_project_are_the_jobs_of_the_nightly_run() -> None:
    matrix = re.search(r"shard: \[(?P<names>[^\]]*)\]", NIGHTLY.read_text(encoding="utf-8"))
    assert matrix is not None
    assert [name.strip() for name in matrix["names"].split(",")] == list(shards())


def test_the_nightly_mutation_job_stays_under_six_hours() -> None:
    text = NIGHTLY.read_text(encoding="utf-8")
    job = text[text.index("  mutation:\n") : text.index("  benchmark:\n")]
    minutes = re.search(r"timeout-minutes: (\d+)", job)
    assert minutes is not None
    assert int(minutes[1]) < 6 * 60
    assert 'scripts/verify.sh mutation --shard "$SHARD"' in job


def test_select_a_shard(repository: Path) -> None:
    patterns, what = select(["--shard", "cel"], repository)
    assert patterns == ["processgrid.core.cel.x*", "processgrid.core.cel.checker.x*"]
    assert what == "the shards cel"


def test_select_several_shards_once_each(repository: Path) -> None:
    patterns, _ = select(["--shard", "core", "--shard", "schema", "--shard", "core"], repository)
    assert patterns == [
        "processgrid.core.x*",
        "processgrid.core._json.x*",
        "processgrid.core.schema.x*",
        "processgrid.core.schema.types.x*",
    ]


def test_select_every_shard(repository: Path) -> None:
    patterns, what = select(["--all"], repository)
    assert len(patterns) == 6
    assert "processgrid.core.model._generated.x*" not in patterns
    assert what == "every shard: cel, core, schema"


@pytest.mark.parametrize(
    ("arguments", "reason"),
    [
        (["--shard", "interpreter"], "unknown shard interpreter (the shards: cel, core, schema)"),
        (["--shard"], "unknown arguments --shard"),
        ([], "unknown arguments (none)"),
        (["--all", "--shard", "cel"], "unknown arguments --all --shard cel"),
        (["cel"], "unknown arguments cel"),
    ],
)
def test_select_rejects_what_it_does_not_know(
    repository: Path, arguments: list[str], reason: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["select", *arguments], repository) == 1
    out = capsys.readouterr().out.strip()
    assert out.startswith(f"mutation: FAIL: {reason}")
    if reason.startswith("unknown arguments"):
        assert out.endswith(": --all, --shard NAME ..., --changed BASE or --changed-or-all BASE")


def git(root: Path, *arguments: str) -> None:
    subprocess.run(["git", *arguments], cwd=root, check=True, capture_output=True)


@pytest.fixture
def history(repository: Path) -> Path:
    """The repository with a default branch and a work branch on top of it."""
    git(repository, "init", "--quiet", "--initial-branch=main")
    git(repository, "-c", "user.name=t", "-c", "user.email=t@example.org", "add", ".")
    git(repository, "-c", "user.name=t", "-c", "user.email=t@example.org", "commit", "-qm", "a")
    git(repository, "checkout", "--quiet", "-b", "work")
    return repository


def test_select_the_changed_modules_committed_or_not(
    history: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(history, "src/processgrid/core/cel/checker.py", "def check(x):\n    return x\n")
    git(history, "-c", "user.name=t", "-c", "user.email=t@example.org", "commit", "-qam", "b")
    write(history, "src/processgrid/core/_json.py", "def parse(text):\n    return 1\n")
    write(history, "src/processgrid/core/schema/new.py", "def new():\n    return 2\n")
    write(history, "src/processgrid/core/interpreter/__init__.py", '"""Changed."""\n')
    write(history, "src/processgrid/core/model/_generated.py", "def generated():\n    return 2\n")
    write(history, "README.md", "outside the core\n")
    assert main(["select", "--changed", "main"], history) == 0
    out, err = capsys.readouterr()
    assert out.splitlines() == [
        "processgrid.core._json.x*",
        "processgrid.core.cel.checker.x*",
        "processgrid.core.schema.new.x*",
    ]
    assert err.strip() == (
        "mutation: mutating the modules changed against main: processgrid.core._json,"
        " processgrid.core.cel.checker, processgrid.core.schema.new"
    )


def test_nothing_changed_fails_and_names_the_remedies(
    history: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["select", "--changed", "main"], history) == 1
    assert capsys.readouterr().out.strip() == (
        "mutation: FAIL: no mutated module of the core differs from main: nothing to mutate"
        " (name a shard with --shard, or mutate every shard with --all)"
    )


@pytest.mark.parametrize("option", ["--changed", "--changed-or-all"])
def test_an_unknown_base_fails(
    history: Path, option: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["select", option, "absent"], history) == 1
    assert capsys.readouterr().out.startswith("mutation: FAIL: git merge-base absent HEAD failed")


EVERY_PATTERN = [
    "processgrid.core.cel.x*",
    "processgrid.core.cel.checker.x*",
    "processgrid.core.x*",
    "processgrid.core._json.x*",
    "processgrid.core.schema.x*",
    "processgrid.core.schema.types.x*",
]


def commit(root: Path, message: str) -> None:
    git(root, "-c", "user.name=t", "-c", "user.email=t@example.org", "add", ".")
    git(root, "-c", "user.name=t", "-c", "user.email=t@example.org", "commit", "-qm", message)


def selected(root: Path, arguments: list[str], capsys: pytest.CaptureFixture[str]) -> list[str]:
    assert main(["select", *arguments], root) == 0
    return capsys.readouterr().out.splitlines()


@pytest.mark.parametrize("base", ["main", "HEAD"])
def test_the_clean_tip_of_the_default_branch_mutates_every_shard(
    history: Path, base: str, capsys: pytest.CaptureFixture[str]
) -> None:
    git(history, "checkout", "--quiet", "main")
    assert selected(history, ["--changed-or-all", base], capsys) == EVERY_PATTERN
    assert main(["select", "--changed-or-all", base], history) == 0
    assert capsys.readouterr().err.strip() == (
        f"mutation: mutating no mutated module of the core differs from {base}:"
        " every shard: cel, core, schema"
    )
    # The explicit changed-only selection still refuses to mutate nothing.
    assert main(["select", "--changed", base], history) == 1
    assert capsys.readouterr().out.strip() == (
        f"mutation: FAIL: no mutated module of the core differs from {base}: nothing to mutate"
        " (name a shard with --shard, or mutate every shard with --all)"
    )


@pytest.mark.parametrize("base", ["main", "HEAD"])
def test_a_change_to_the_documents_alone_mutates_every_shard(
    history: Path, base: str, capsys: pytest.CaptureFixture[str]
) -> None:
    write(history, "docs/guide.md", "A guide.\n")
    commit(history, "docs")
    write(history, "README.md", "Not yet committed.\n")
    # A module outside the mutated ones is no change of the core either.
    write(history, "src/processgrid/core/model/_generated.py", "def generated():\n    return 2\n")
    assert selected(history, ["--changed-or-all", base], capsys) == EVERY_PATTERN
    assert main(["select", "--changed", base], history) == 1


def test_a_change_to_the_core_mutates_the_changed_modules_alone(
    history: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(history, "src/processgrid/core/cel/checker.py", "def check(x):\n    return x\n")
    write(history, "docs/guide.md", "A guide.\n")
    commit(history, "core and docs")
    for option in ("--changed", "--changed-or-all"):
        assert selected(history, [option, "main"], capsys) == ["processgrid.core.cel.checker.x*"]
    # Against the work branch itself only the working tree counts, and it is clean.
    assert selected(history, ["--changed-or-all", "HEAD"], capsys) == EVERY_PATTERN


# --- the gate ------------------------------------------------------------------------------------

RESULTS = """\
    processgrid.core.cel.checker.x_check__mutmut_1: killed
    processgrid.core.cel.checker.x_check__mutmut_2: killed
    processgrid.core._json.x_parse__mutmut_1: killed
    processgrid.core.schema.types.x_size__mutmut_1: survived
    processgrid.core.schema.types.x_size__mutmut_2: not checked
"""


def generated_by(root: Path, text: str, patterns: list[str]) -> dict[Path, list[str]]:
    """Return an inventory in which each selected module has the mutants of ``text`` it names."""
    names = list(read_results(text))
    return {
        module: [name for name in names if fnmatch.fnmatchcase(name, pattern_of(module))]
        for module in selected_modules(patterns, root)
    }


def write_inventory(mutants: Path, generated: dict[Path, list[str]]) -> Path:
    """Write the inventory as mutmut does: ``<module>.meta`` with ``exit_code_by_key``."""
    for module, names in generated.items():
        meta = mutants / (module.as_posix() + ".meta")
        meta.parent.mkdir(parents=True, exist_ok=True)
        meta.write_text(json.dumps({"exit_code_by_key": dict.fromkeys(names)}), encoding="utf-8")
    return mutants


def scored(root: Path, text: str, patterns: list[str]) -> list[ShardScore]:
    """Score ``text`` against an inventory that has exactly the selected mutants it names."""
    return score(read_results(text), patterns, generated_by(root, text, patterns), root)


def test_read_results_takes_the_status_of_every_mutant() -> None:
    assert read_results("header\n" + RESULTS)["processgrid.core.schema.types.x_size__mutmut_2"] == (
        "not_checked"
    )
    assert len(read_results(RESULTS)) == 5


def test_each_shard_is_scored_on_its_own_with_its_pragmas(repository: Path) -> None:
    patterns, _ = select(["--all"], repository)
    scores = {shard.name: shard for shard in scored(repository, RESULTS, patterns)}
    assert scores["cel"].verdict(100) == (
        True,
        "mutation: cel: PASS: score 100.0 % (2/2 mutants killed), minimum 100 %; 1 pragma",
    )
    assert scores["core"].verdict(100) == (
        True,
        "mutation: core: PASS: score 100.0 % (1/1 mutants killed), minimum 100 %; 0 pragmas",
    )
    assert scores["schema"].verdict(100) == (
        False,
        "mutation: schema: FAIL: score 0.0 % (0/2 mutants killed), minimum 100 %; 1 pragma;"
        " 1 survived, 1 not checked",
    )


def test_mutants_outside_the_selection_are_not_counted(repository: Path) -> None:
    patterns, _ = select(["--shard", "cel"], repository)
    assert [shard.name for shard in scored(repository, RESULTS, patterns)] == ["cel"]


def test_a_selected_shard_without_a_mutant_fails(repository: Path) -> None:
    patterns, _ = select(["--shard", "cel", "--shard", "core"], repository)
    # No mutant was generated in the modules of core: its shard has nothing to score.
    scores = scored(
        repository, "    processgrid.core.cel.checker.x_check__mutmut_1: killed\n", patterns
    )
    assert scores[1].verdict(100) == (
        False,
        "mutation: core: FAIL: no mutant was tested; 0 pragmas",
    )


def test_results_without_a_selected_mutant_fail(repository: Path) -> None:
    with pytest.raises(GateError, match="the results hold no mutant"):
        scored(repository, RESULTS, ["processgrid.core.digests.x*"])
    with pytest.raises(GateError, match="the results hold no mutant"):
        scored(repository, "", ["processgrid.core.cel.x*"])
    with pytest.raises(GateError, match="no pattern selects a mutant"):
        scored(repository, RESULTS, [])


def test_a_pragma_without_a_reason_fails_its_shard(repository: Path) -> None:
    write(
        repository,
        "src/processgrid/core/_json.py",
        "def parse(text):\n    return text  # pragma: no mutate\n",
    )
    patterns, _ = select(["--shard", "core"], repository)
    (shard,) = scored(repository, RESULTS, patterns)
    passed, line = shard.verdict(100)
    assert not passed
    assert line.endswith("1 pragma; a pragma without a reason at src/processgrid/core/_json.py:2")


def shard(**counts: int) -> ShardScore:
    return ShardScore("cel", counts, 0, [])


def test_a_timed_out_mutant_is_not_caught() -> None:
    assert shard(timeout=1).verdict(100) == (
        False,
        "mutation: cel: FAIL: score 0.0 % (0/1 mutants killed), minimum 100 %; 0 pragmas;"
        " 1 timeout",
    )


def test_a_timeout_fails_even_below_a_lower_threshold() -> None:
    passed, line = shard(killed=9, timeout=1).verdict(50)
    assert not passed
    assert line.endswith("; 1 timeout")


@pytest.mark.parametrize("kind", ["no_tests", "suspicious", "segfault", "not_checked"])
def test_other_unkilled_outcomes_fail(kind: str) -> None:
    assert not shard(killed=4, **{kind: 1}).verdict(50)[0]


def test_skipped_mutants_are_not_tested() -> None:
    assert shard(killed=2, skipped=3).verdict(100)[0]
    assert shard(skipped=3).verdict(100) == (
        False,
        "mutation: cel: FAIL: no mutant was tested; 0 pragmas",
    )


def test_gate_writes_every_shard_and_fails_when_one_fails(
    repository: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    results, target = tmp_path / "results.txt", tmp_path / "score.json"
    results.write_text(RESULTS, encoding="utf-8")
    patterns, _ = select(["--all"], repository)
    mutants = write_inventory(tmp_path / "mutants", generated_by(repository, RESULTS, patterns))
    assert main(["gate", str(mutants), str(results), str(target), *patterns], repository) == 1
    record = json.loads(target.read_text(encoding="utf-8"))
    assert record["shards"]["cel"] == {
        "score": 100.0,
        "pragmas": 1,
        "tested": 2,
        "killed": 2,
        "modules-without-mutants": ["processgrid.core.cel"],
    }
    assert record["shards"]["schema"]["survived"] == 1
    lines = capsys.readouterr().out.splitlines()
    assert lines[:3] == [
        "mutation: cel: no mutant was generated in processgrid.core.cel",
        "mutation: core: no mutant was generated in processgrid.core",
        "mutation: schema: no mutant was generated in processgrid.core.schema",
    ]
    assert lines[-1] == "mutation: FAIL: 1 of 3 shard(s): schema"


def test_gate_passes_when_every_shard_passes(
    repository: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    results, target = tmp_path / "results.txt", tmp_path / "score.json"
    results.write_text(RESULTS, encoding="utf-8")
    patterns, _ = select(["--shard", "cel", "--shard", "core"], repository)
    mutants = write_inventory(tmp_path / "mutants", generated_by(repository, RESULTS, patterns))
    assert gate(mutants, results, target, patterns, repository) == 0
    assert capsys.readouterr().out.splitlines()[-1] == (
        "mutation: PASS: 2 shard(s), every mutant that was not skipped killed"
    )


LEXER = "processgrid.core.cel.lexer.xǁTokenǁdescribe__mutmut_1"
EVALUATOR = [f"processgrid.core.cel.evaluator.x_evaluate__mutmut_{i}" for i in range(1, 986)]
LEXER_AND_EVALUATOR = ["processgrid.core.cel.lexer.x*", "processgrid.core.cel.evaluator.x*"]


def test_a_truncated_result_fails_naming_the_module_and_the_count_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lexer, evaluator = (Path(f"src/processgrid/core/cel/{n}.py") for n in ("lexer", "evaluator"))
    mutants = write_inventory(tmp_path / "mutants", {lexer: [LEXER], evaluator: EVALUATOR})
    results, target = tmp_path / "results.txt", tmp_path / "score.json"
    # One genuine kill of the lexer; every row of the evaluator is missing.
    results.write_text(f"    {LEXER}: killed\n", encoding="utf-8")
    arguments = [str(mutants), str(results), str(target), *LEXER_AND_EVALUATOR]
    assert main(["gate", *arguments]) == 1
    assert capsys.readouterr().out.strip() == (
        "mutation: FAIL: the results do not match the mutants generated:"
        " processgrid.core.cel.evaluator: 985 of 985 mutants have no result"
    )
    assert not target.exists()
    # The complete result passes the reconciliation.
    rows = [f"    {LEXER}: killed", *(f"    {name}: killed" for name in EVALUATOR)]
    results.write_text("\n".join(rows) + "\n", encoding="utf-8")
    assert main(["gate", *arguments]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == (
        "mutation: PASS: 1 shard(s), every mutant that was not skipped killed"
    )


def test_each_module_missing_results_is_named_with_its_count(repository: Path) -> None:
    patterns, _ = select(["--all"], repository)
    generated = generated_by(repository, RESULTS, patterns)
    truncated = "\n".join(RESULTS.splitlines()[1:4]) + "\n"
    with pytest.raises(GateError) as caught:
        score(read_results(truncated), patterns, generated, repository)
    assert str(caught.value) == (
        "the results do not match the mutants generated:"
        " processgrid.core.cel.checker: 1 of 2 mutants have no result;"
        " processgrid.core.schema.types: 1 of 2 mutants have no result"
    )


def test_a_result_for_a_mutant_not_generated_fails(repository: Path) -> None:
    patterns, _ = select(["--shard", "cel"], repository)
    generated = generated_by(repository, RESULTS, patterns)
    extra = RESULTS + "    processgrid.core.cel.checker.x_check__mutmut_9: killed\n"
    with pytest.raises(GateError) as caught:
        score(read_results(extra), patterns, generated, repository)
    assert str(caught.value) == (
        "the results do not match the mutants generated: 1 result(s) for mutants not generated"
        " in this run, such as processgrid.core.cel.checker.x_check__mutmut_9"
    )


def test_a_selected_module_without_an_inventory_fails(repository: Path, tmp_path: Path) -> None:
    patterns, _ = select(["--shard", "cel"], repository)
    generated = generated_by(repository, RESULTS, patterns)
    checker = Path("src/processgrid/core/cel/checker.py")
    del generated[checker]
    with pytest.raises(
        GateError, match=r"^no inventory of the mutants of processgrid\.core\.cel\.checker$"
    ):
        score(read_results(RESULTS), patterns, generated, repository)
    mutants = write_inventory(tmp_path / "mutants", generated)
    with pytest.raises(
        GateError, match=r"^no inventory of the mutants of processgrid\.core\.cel\.checker: no "
    ):
        inventory(mutants, selected_modules(patterns, repository))


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("{", "JSONDecodeError"),
        ("[]", "TypeError"),
        ('{"exit_code_by_key": []}', "AttributeError"),
        ('{"exit_code_by_key": null}', "AttributeError"),
        ("{}", "KeyError"),
    ],
)
def test_a_malformed_inventory_fails(tmp_path: Path, text: str, reason: str) -> None:
    module = Path("src/processgrid/core/cel/checker.py")
    meta = tmp_path / "src/processgrid/core/cel/checker.py.meta"
    meta.parent.mkdir(parents=True)
    meta.write_text(text, encoding="utf-8")
    with pytest.raises(GateError, match=f"checker.py.meta is malformed .*: {reason}"):
        inventory(tmp_path, [module])


def test_an_inventory_lists_the_mutants_of_each_module(tmp_path: Path) -> None:
    module = Path("src/processgrid/core/cel/checker.py")
    names = [
        "processgrid.core.cel.checker.x_check__mutmut_2",
        "processgrid.core.cel.checker.x_check__mutmut_1",
    ]
    write_inventory(tmp_path, {module: names})
    assert inventory(tmp_path, [module]) == {module: sorted(names)}


def test_unknown_commands_print_the_usage(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["score"]) == 2
    assert "Usage:" in capsys.readouterr().out


def test_shards_prints_one_name_per_line(
    repository: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["shards"], repository) == 0
    assert capsys.readouterr().out.splitlines() == ["cel", "core", "schema"]


def fake_uv(directory: Path, record: Path) -> dict[str, str]:
    """Return an environment whose ``uv`` records the selection asked of the gate and stops.

    Every other call goes to the real ``uv``; the selection fails, so nothing is mutated.
    """
    real = shutil.which("uv")
    assert real is not None
    script = directory / "uv"
    script.write_text(
        "#!/usr/bin/env bash\n"
        'if [[ " $* " == *" scripts/mutation_gate.py select "* ]]; then\n'
        f'  printf "%s\\n" "$@" > {shlex.quote(str(record))}\n'
        '  echo "selection recorded"\n'
        "  exit 1\n"
        "fi\n"
        f'exec {shlex.quote(real)} "$@"\n',
        encoding="utf-8",
    )
    script.chmod(0o755)
    return {**os.environ, "PATH": f"{directory}{os.pathsep}{os.environ['PATH']}"}


@pytest.mark.parametrize(
    ("arguments", "selection"),
    [
        ([], ["--changed-or-all", "HEAD"]),
        (["--changed"], ["--changed", "HEAD"]),
        (["--all"], ["--all"]),
        (["--shard", "cel", "--shard", "core"], ["--shard", "cel", "--shard", "core"]),
        (["--changed", "main"], ["--changed", "main"]),
    ],
)
def test_verify_hands_the_selection_to_the_gate(
    tmp_path: Path, arguments: list[str], selection: list[str]
) -> None:
    record = tmp_path / "selection.txt"
    run = subprocess.run(
        ["scripts/verify.sh", "mutation", *arguments],
        cwd=ROOT,
        env={**fake_uv(tmp_path, record), "MUTATION_BASE": "HEAD"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.stdout.strip().splitlines() == ["selection recorded", "mutation: FAIL"]
    recorded = record.read_text(encoding="utf-8").splitlines()
    assert recorded[recorded.index("select") + 1 :] == selection


@pytest.mark.parametrize(
    ("arguments", "environment", "reason"),
    [
        (["--shard", "absent"], {}, "mutation: FAIL: unknown shard absent"),
        ([], {"MUTATION_BASE": "absent-base"}, "mutation: FAIL: git merge-base absent-base HEAD"),
    ],
)
def test_verify_fails_before_mutating_when_nothing_can_be_selected(
    arguments: list[str], environment: dict[str, str], reason: str
) -> None:
    run = subprocess.run(
        ["scripts/verify.sh", "mutation", *arguments],
        cwd=ROOT,
        env={**os.environ, **environment},
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 1
    lines = run.stdout.strip().splitlines()
    assert lines[-2].startswith(reason)
    assert lines[-1] == "mutation: FAIL"


@pytest.mark.parametrize("statuses", [("survived", "killed"), ("killed", "survived")])
def test_a_mutant_listed_twice_is_refused(statuses: tuple[str, str]) -> None:
    text = "".join(f"    {LEXER}: {status}\n" for status in statuses)
    with pytest.raises(GateError, match=f"^the results list the mutant {LEXER} more than once$"):
        read_results(text)


def test_gate_fails_on_a_survivor_listed_before_a_kill_of_the_same_mutant(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lexer = Path("src/processgrid/core/cel/lexer.py")
    mutants = write_inventory(tmp_path / "mutants", {lexer: [LEXER]})
    results, target = tmp_path / "results.txt", tmp_path / "score.json"
    results.write_text(f"    {LEXER}: survived\n    {LEXER}: killed\n", encoding="utf-8")
    arguments = [str(mutants), str(results), str(target), "processgrid.core.cel.lexer.x*"]
    assert main(["gate", *arguments]) == 1
    assert capsys.readouterr().out.strip() == (
        f"mutation: FAIL: the results list the mutant {LEXER} more than once"
    )
    assert not target.exists()
