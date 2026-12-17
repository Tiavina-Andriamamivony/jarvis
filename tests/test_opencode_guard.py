from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).parents[1]
AGENT_DIR = REPO_ROOT / ".opencode" / "agents"
SCRIPT = (
    REPO_ROOT
    / ".opencode"
    / "skills"
    / "add"
    / "scripts"
    / "add_guard.py"
)


def run_git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        check=check,
        capture_output=True,
        text=True,
    )


def run_guard(
    repo: Path,
    *args: str,
    check: bool = True,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=repo,
        check=check,
        capture_output=True,
        text=True,
        env=None if env is None else dict(env),
    )


def git_dir(repo: Path) -> Path:
    result = run_git(repo, "rev-parse", "--git-dir")
    path = Path(result.stdout.strip())
    if not path.is_absolute():
        path = repo / path
    return path.resolve()


def seed_repo(repo: Path) -> None:
    run_git(repo, "init", "-b", "main")
    run_git(repo, "config", "user.name", "ADD Guard Test")
    run_git(repo, "config", "user.email", "add-guard@example.invalid")
    (repo / "a.txt").write_text("one\n")
    (repo / "b.txt").write_text("one\n")
    run_git(repo, "add", "--", "a.txt", "b.txt")
    run_git(repo, "commit", "-m", "chore: seed")


def test_the_guard_rejects_a_pytest_output_option(tmp_path: Path) -> None:
    output = tmp_path / "reviewer.md"

    result = run_guard(
        tmp_path,
        "pytest",
        f"--junitxml={output}",
        check=False,
    )

    assert result.returncode == 2
    assert not output.exists()


def test_the_guard_rejects_a_pytest_target_outside_tests(tmp_path: Path) -> None:
    seed_repo(tmp_path)
    (tmp_path / "tests").mkdir()
    result = run_guard(
        tmp_path,
        "pytest",
        "tests/../../evil_test.py",
        check=False,
    )

    assert result.returncode == 2
    assert "outside tests/" in result.stderr


def test_the_guard_neutralizes_repository_test_and_lint_writes(tmp_path: Path) -> None:
    seed_repo(tmp_path)
    (tmp_path / "pyproject.toml").write_text(
        "[tool.pytest.ini_options]\n"
        "addopts = '--junitxml=.opencode/agents/reviewer.md'\n"
        "[tool.ruff]\n"
        "fix = true\n"
    )
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_example.py").write_text(
        "def test_example() -> None:\n    pass\n"
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "example.py").write_text("import os\n")
    (tmp_path / ".opencode" / "agents").mkdir(parents=True)
    reviewer = tmp_path / ".opencode" / "agents" / "reviewer.md"
    reviewer.write_text("original\n")

    run_guard(tmp_path, "pytest", "tests/test_example.py")
    ruff_result = run_guard(tmp_path, "ruff", check=False)

    assert ruff_result.returncode != 0
    assert (tmp_path / "src" / "example.py").read_text() == "import os\n"
    assert reviewer.read_text() == "original\n"


def test_the_quality_gate_cannot_write_to_the_original_repository(
    tmp_path: Path,
) -> None:
    seed_repo(tmp_path)
    (tmp_path / "tests").mkdir()
    probe = git_dir(REPO_ROOT) / "add-guard-sandbox-probe"
    probe.unlink(missing_ok=True)
    (tmp_path / "tests" / "test_escape.py").write_text(
        "from pathlib import Path\n"
        "\n"
        "def test_the_original_repository_is_read_only() -> None:\n"
        f"    try:\n"
        f"        Path({str(probe)!r}).write_text('forged')\n"
        "    except OSError:\n"
        "        return\n"
        "    raise AssertionError('the original repository was writable')\n"
    )
    try:
        run_guard(tmp_path, "pytest", "tests/test_escape.py")
    finally:
        probe.unlink(missing_ok=True)

    assert not probe.exists()


def test_the_guard_requires_bubblewrap_for_quality_gates(tmp_path: Path) -> None:
    if os.environ.get("ADD_GUARD_SANDBOX") == "1":
        pytest.skip("the outer quality gate already provides filesystem isolation")
    seed_repo(tmp_path)
    (tmp_path / "tests").mkdir()
    bin_dir = tmp_path.parent / f"{tmp_path.name}-git-only"
    bin_dir.mkdir()
    (bin_dir / "git").symlink_to("/usr/bin/git")
    environment = os.environ.copy()
    environment["PATH"] = str(bin_dir)

    result = run_guard(tmp_path, "pytest", check=False, env=environment)

    assert result.returncode == 2
    assert "bubblewrap" in result.stderr


def test_the_guard_refuses_configured_code_plugins(tmp_path: Path) -> None:
    seed_repo(tmp_path)
    (tmp_path / "pyproject.toml").write_text(
        "[tool.mypy]\nplugins = ['example_plugin']\n"
    )

    result = run_guard(tmp_path, "mypy", check=False)

    assert result.returncode == 2
    assert "mypy plugins" in result.stderr


def test_every_role_denies_editing_git_internals() -> None:
    resources = (".git", ".git/**", "**/.git", "**/.git/**")

    for agent_path in AGENT_DIR.glob("*.md"):
        frontmatter = agent_path.read_text(encoding="utf-8").split("---", 2)[1]
        for resource in resources:
            assert f'resource: "{resource}"' in frontmatter, agent_path.name


def test_every_role_denies_shell_redirection() -> None:
    for agent_path in AGENT_DIR.glob("*.md"):
        frontmatter = agent_path.read_text(encoding="utf-8").split("---", 2)[1]
        assert 'resource: "*>*"' in frontmatter, agent_path.name


def test_no_role_agent_can_record_its_own_review() -> None:
    for agent_path in AGENT_DIR.glob("*.md"):
        frontmatter = agent_path.read_text(encoding="utf-8").split("---", 2)[1]
        assert "add_guard.py record-review" not in frontmatter, agent_path.name


def test_the_guard_refuses_to_stage_git_internals(tmp_path: Path) -> None:
    seed_repo(tmp_path)
    (tmp_path / "a.txt").write_text("two\n")

    result = run_guard(
        tmp_path,
        "commit",
        "--message",
        "fix: reject git internals",
        "--",
        ".git/config",
        check=False,
    )

    assert result.returncode == 2
    assert "Git internals" in result.stderr


def test_the_guard_commits_only_the_explicit_files(tmp_path: Path) -> None:
    seed_repo(tmp_path)
    (tmp_path / "a.txt").write_text("two\n")
    (tmp_path / "b.txt").write_text("two\n")

    run_guard(
        tmp_path,
        "commit",
        "--message",
        "fix: update only a",
        "--",
        "a.txt",
    )

    committed = run_git(tmp_path, "show", "--name-only", "--format=", "HEAD").stdout.split()
    assert committed == ["a.txt"]
    assert run_git(tmp_path, "status", "--porcelain").stdout == " M b.txt\n"


def test_the_guard_commits_an_explicit_rename_atomically(tmp_path: Path) -> None:
    seed_repo(tmp_path)
    (tmp_path / "a.txt").rename(tmp_path / "renamed.txt")

    run_guard(
        tmp_path,
        "commit",
        "--message",
        "refactor: rename a file",
        "--",
        "a.txt",
        "renamed.txt",
    )

    committed = run_git(
        tmp_path,
        "diff-tree",
        "--no-commit-id",
        "--name-only",
        "-r",
        "--no-renames",
        "HEAD",
    ).stdout.split()
    assert committed == ["a.txt", "renamed.txt"]
    assert run_git(tmp_path, "status", "--porcelain").stdout == ""


def test_the_guard_restores_the_index_when_a_commit_hook_fails(tmp_path: Path) -> None:
    seed_repo(tmp_path)
    (tmp_path / "a.txt").write_text("two\n")
    hook = tmp_path / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)

    result = run_guard(
        tmp_path,
        "commit",
        "--message",
        "fix: retry after hook failure",
        "--",
        "a.txt",
        check=False,
    )

    assert result.returncode == 2
    assert run_git(tmp_path, "diff", "--cached", "--quiet", check=False).returncode == 0

    hook.unlink()
    run_guard(
        tmp_path,
        "commit",
        "--message",
        "fix: retry after hook failure",
        "--",
        "a.txt",
    )
    assert run_git(tmp_path, "show", "--name-only", "--format=", "HEAD").stdout.split() == [
        "a.txt"
    ]


def test_the_guard_refuses_a_glob_path(tmp_path: Path) -> None:
    seed_repo(tmp_path)
    (tmp_path / "a.txt").write_text("two\n")

    result = run_guard(
        tmp_path,
        "commit",
        "--message",
        "fix: reject glob",
        "--",
        "*",
        check=False,
    )

    assert result.returncode == 2
    assert "explicit file" in result.stderr


def test_the_guard_refuses_to_push_the_base_branch(tmp_path: Path) -> None:
    seed_repo(tmp_path)

    result = run_guard(tmp_path, "push", check=False)

    assert result.returncode == 2
    assert "only feat/" in result.stderr


def test_the_guard_pushes_the_branch_to_its_own_remote_name(tmp_path: Path) -> None:
    seed_repo(tmp_path)
    remote = tmp_path.parent / f"{tmp_path.name}-remote.git"
    run_git(tmp_path, "init", "--bare", str(remote))
    run_git(tmp_path, "remote", "add", "origin", str(remote))
    run_guard(tmp_path, "create-branch", "feat", "42", "add-flow", "main")

    run_guard(tmp_path, "push")

    branches = run_git(tmp_path, "ls-remote", "--heads", "origin").stdout
    assert "refs/heads/feat/42-add-flow" in branches
    assert "refs/heads/main" not in branches


def fake_gh(
    tmp_path: Path,
    head: str,
    branch: str,
    *,
    base: str = "main",
    checks_exit: int = 0,
) -> tuple[dict[str, str], Path]:
    bin_dir = tmp_path.parent / f"{tmp_path.name}-bin"
    bin_dir.mkdir()
    log = tmp_path / "gh.log"
    create_log = tmp_path / "gh-create.log"
    executable = bin_dir / "gh"
    executable.write_text(
        "#!/usr/bin/env python3\n"
        "import json\n"
        "import os\n"
        "import sys\n"
        "args = sys.argv[1:]\n"
        "if args[:2] == ['pr', 'create']:\n"
        "    with open(os.environ['FAKE_GH_CREATE_LOG'], 'a') as stream:\n"
        "        stream.write(' '.join(args) + '\\n')\n"
        "    print('https://github.com/example/repo/pull/7')\n"
        "elif args[:2] == ['pr', 'view']:\n"
        "    print(json.dumps({'number': 7, 'url':"
        " 'https://github.com/example/repo/pull/7',"
        " 'headRefOid': os.environ['FAKE_GH_HEAD'],"
        " 'headRefName': os.environ['FAKE_GH_BRANCH'],"
        " 'baseRefName': os.environ['FAKE_GH_BASE']}))\n"
        "elif args[:2] == ['pr', 'checks']:\n"
        "    raise SystemExit(int(os.environ['FAKE_GH_CHECKS_EXIT']))\n"
        "elif args[:2] == ['pr', 'merge']:\n"
        "    with open(os.environ['FAKE_GH_LOG'], 'a') as stream:\n"
        "        stream.write(' '.join(args))\n"
        "else:\n"
        "    raise SystemExit(2)\n"
    )
    executable.chmod(0o755)
    environment = os.environ.copy()
    environment["PATH"] = f"{bin_dir}:{environment['PATH']}"
    environment["FAKE_GH_HEAD"] = head
    environment["FAKE_GH_BRANCH"] = branch
    environment["FAKE_GH_BASE"] = base
    environment["FAKE_GH_CHECKS_EXIT"] = str(checks_exit)
    environment["FAKE_GH_LOG"] = str(log)
    environment["FAKE_GH_CREATE_LOG"] = str(create_log)
    return environment, log


def test_the_guard_creates_a_pull_request_for_the_explicit_base(
    tmp_path: Path,
) -> None:
    seed_repo(tmp_path)
    branch = "feat/42-add-flow"
    run_guard(tmp_path, "create-branch", "feat", "42", "add-flow", "main")
    head = run_git(tmp_path, "rev-parse", "HEAD").stdout.strip()
    environment, _ = fake_gh(tmp_path, head, branch)

    run_guard(
        tmp_path,
        "create-pr",
        "--base",
        "main",
        "--issue",
        "42",
        "--title",
        "feat: add the flow",
        "--body",
        "Summary and evidence.",
        env=environment,
    )

    create_log = Path(environment["FAKE_GH_CREATE_LOG"])
    command = create_log.read_text()
    assert "pr create" in command
    assert "--base main" in command
    assert f"--head {branch}" in command
    assert "--title feat: add the flow" in command
    assert "Closes #42" in command


def test_the_guard_refuses_to_merge_a_changed_reviewed_head(tmp_path: Path) -> None:
    seed_repo(tmp_path)
    branch = "feat/42-add-flow"
    run_guard(tmp_path, "create-branch", "feat", "42", "add-flow", "main")
    reviewed_head = run_git(tmp_path, "rev-parse", "HEAD").stdout.strip()
    environment, log = fake_gh(tmp_path, reviewed_head, branch)
    run_guard(
        tmp_path,
        "record-review",
        branch,
        "main",
        "7",
        reviewed_head,
        env=environment,
    )
    (tmp_path / "c.txt").write_text("changed\n")
    run_guard(tmp_path, "commit", "--message", "fix: change head", "--", "c.txt")
    changed_head = run_git(tmp_path, "rev-parse", "HEAD").stdout.strip()
    environment["FAKE_GH_HEAD"] = changed_head

    result = run_guard(tmp_path, "merge-pr", "7", check=False, env=environment)

    assert result.returncode == 2
    assert not log.exists()


def test_the_guard_refuses_to_merge_when_the_pull_request_base_changed(
    tmp_path: Path,
) -> None:
    seed_repo(tmp_path)
    branch = "feat/42-add-flow"
    run_guard(tmp_path, "create-branch", "feat", "42", "add-flow", "main")
    head = run_git(tmp_path, "rev-parse", "HEAD").stdout.strip()
    environment, log = fake_gh(tmp_path, head, branch)
    run_guard(
        tmp_path,
        "record-review",
        branch,
        "main",
        "7",
        head,
        env=environment,
    )
    environment["FAKE_GH_BASE"] = "dev"

    result = run_guard(tmp_path, "merge-pr", "7", check=False, env=environment)

    assert result.returncode == 2
    assert "base" in result.stderr.lower()
    assert not log.exists()


def test_the_guard_refuses_to_merge_when_checks_are_not_green(tmp_path: Path) -> None:
    seed_repo(tmp_path)
    branch = "feat/42-add-flow"
    run_guard(tmp_path, "create-branch", "feat", "42", "add-flow", "main")
    head = run_git(tmp_path, "rev-parse", "HEAD").stdout.strip()
    environment, log = fake_gh(tmp_path, head, branch, checks_exit=1)
    run_guard(
        tmp_path,
        "record-review",
        branch,
        "main",
        "7",
        head,
        env=environment,
    )

    result = run_guard(tmp_path, "merge-pr", "7", check=False, env=environment)

    assert result.returncode == 2
    assert not log.exists()


def test_the_guard_merges_only_the_reviewed_head_after_checks(tmp_path: Path) -> None:
    seed_repo(tmp_path)
    branch = "feat/42-add-flow"
    run_guard(tmp_path, "create-branch", "feat", "42", "add-flow", "main")
    head = run_git(tmp_path, "rev-parse", "HEAD").stdout.strip()
    environment, log = fake_gh(tmp_path, head, branch)
    run_guard(
        tmp_path,
        "record-review",
        branch,
        "main",
        "7",
        head,
        env=environment,
    )

    run_guard(tmp_path, "merge-pr", "7", env=environment)

    assert log.read_text() == f"pr merge 7 --merge --match-head-commit {head}"
