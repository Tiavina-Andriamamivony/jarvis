#!/usr/bin/env python3
"""Constrain ADD subagents to safe, repository-local operations."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path

_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]*$")
_SHA_RE = re.compile(r"^[0-9a-fA-F]{40,64}$")
_ISSUE_RE = re.compile(r"^[0-9]+$")
_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_TEST_TARGET_RE = re.compile(
    r"^tests/[A-Za-z0-9_./-]+(?:::[A-Za-z0-9_.\[\]-]+)?$"
)
_COMMIT_RE = re.compile(
    r"^(feat|fix|docs|style|refactor|perf|test|build|ci|chore|revert)"
    r"(?:\([a-z0-9][a-z0-9._/-]*\))?!?: [^\n]+$"
)
_BRANCH_TYPES = ("feat", "fix", "docs", "test", "chore")
_SANDBOX_MARKER = "ADD_GUARD_SANDBOX"


class GuardError(RuntimeError):
    """Raised when an operation would violate the ADD safety boundary."""


def _run(
    command: Sequence[str],
    *,
    cwd: Path,
    check: bool = True,
    capture: bool = False,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(command),
        cwd=cwd,
        env=dict(env) if env is not None else None,
        check=check,
        capture_output=capture,
        text=True,
    )


def _root() -> Path:
    try:
        result = _run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=Path.cwd(),
            capture=True,
        )
    except subprocess.CalledProcessError as exc:
        raise GuardError("not inside a Git repository") from exc
    return Path(result.stdout.strip()).resolve()


@contextlib.contextmanager
def _execution_copy(root: Path) -> Iterator[Path]:
    with tempfile.TemporaryDirectory(prefix="add-guard-") as temporary:
        destination = Path(temporary) / "repo"
        shutil.copytree(
            root,
            destination,
            ignore=shutil.ignore_patterns(
                ".git",
                ".opencode",
                ".venv",
                ".pytest_cache",
                ".mypy_cache",
                ".ruff_cache",
                "__pycache__",
                "*.pyc",
            ),
        )
        script_source = Path(__file__).resolve()
        script_destination = (
            destination
            / ".opencode"
            / "skills"
            / "add"
            / "scripts"
            / "add_guard.py"
        )
        script_destination.parent.mkdir(parents=True)
        shutil.copy2(script_source, script_destination)
        yield destination


def _sandbox_environment(sandbox: Path) -> dict[str, str]:
    home = sandbox / ".home"
    home.mkdir(exist_ok=True)
    path = os.environ.get("PATH", "")
    if not path:
        raise GuardError("PATH is required to run the isolated quality gates")
    return {
        "ADD_GUARD_SANDBOX": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
        "HOME": str(home),
        "LANG": os.environ.get("LANG", "C.UTF-8"),
        "LC_ALL": os.environ.get("LC_ALL", "C.UTF-8"),
        "PATH": path,
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONHASHSEED": "0",
        "PYTHONNOUSERSITE": "1",
        "TMPDIR": "/tmp",
        "TZ": os.environ.get("TZ", "UTC"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_STATE_HOME": str(home / ".local" / "state"),
    }


def _run_sandboxed(
    sandbox: Path,
    command: Sequence[str],
    environment: Mapping[str, str],
) -> None:
    if os.environ.get(_SANDBOX_MARKER) == "1":
        _run(command, cwd=sandbox, env=environment)
        return

    bubblewrap = shutil.which("bwrap")
    if bubblewrap is None:
        raise GuardError("bubblewrap is required to isolate the quality gates")

    isolated_environment = _sandbox_environment(sandbox)
    isolated_environment["HOME"] = "/mnt/.home"
    isolated_environment["XDG_CACHE_HOME"] = "/mnt/.home/.cache"
    isolated_environment["XDG_CONFIG_HOME"] = "/mnt/.home/.config"
    isolated_environment["XDG_STATE_HOME"] = "/mnt/.home/.local/state"
    for key in ("MYPYPATH", "PYTHONPATH", "PYTEST_DISABLE_PLUGIN_AUTOLOAD"):
        value = environment.get(key)
        if value is None:
            continue
        sandbox_prefix = f"{sandbox}{os.sep}"
        if value.startswith(sandbox_prefix):
            value = f"/mnt{value[len(str(sandbox)):]}"
        isolated_environment[key] = value
    sandbox_command = list(command)
    virtual_environment: Path | None = None
    if command and command[0] == sys.executable:
        prefix = Path(sys.prefix)
        if prefix != Path(sys.base_prefix):
            virtual_environment = prefix
            sandbox_command[0] = "/mnt/.venv/bin/python3"
        else:
            resolved_python = str(Path(command[0]).resolve())
            if resolved_python.startswith("/tmp/"):
                sandbox_command[0] = resolved_python

    bwrap_command = [
        bubblewrap,
        "--die-with-parent",
        "--new-session",
        "--unshare-all",
        "--cap-drop",
        "ALL",
        "--ro-bind",
        "/",
        "/",
        "--bind",
        str(sandbox),
        "/mnt",
    ]
    if virtual_environment is not None:
        bwrap_command.extend(["--ro-bind", str(virtual_environment), "/mnt/.venv"])
    bwrap_command.extend(
        [
            "--tmpfs",
            "/tmp",
            "--dev",
            "/dev",
            "--proc",
            "/proc",
            "--chdir",
            "/mnt",
            "--clearenv",
        ]
    )
    for key, value in isolated_environment.items():
        bwrap_command.extend(["--setenv", key, value])
    bwrap_command.extend(sandbox_command)
    _run(bwrap_command, cwd=sandbox)


def _assert_safe_tool_config(root: Path) -> None:
    pyproject = root / "pyproject.toml"
    if not pyproject.is_file():
        return
    try:
        with pyproject.open("rb") as stream:
            document = tomllib.load(stream)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise GuardError("could not read the repository tool configuration") from exc

    tool = document.get("tool", {})
    if not isinstance(tool, dict):
        raise GuardError("invalid repository tool configuration")
    pytest_section = tool.get("pytest", {})
    pytest_config = (
        pytest_section.get("ini_options", {})
        if isinstance(pytest_section, dict)
        else {}
    )
    if isinstance(pytest_config, dict):
        if "required_plugins" in pytest_config:
            raise GuardError("pytest required_plugins are not allowed in the ADD guard")
        pythonpath = pytest_config.get("pythonpath", [])
        if isinstance(pythonpath, list) and any(
            isinstance(entry, str)
            and (Path(entry).is_absolute() or ".." in Path(entry).parts)
            for entry in pythonpath
        ):
            raise GuardError("pytest pythonpath cannot escape the repository")
    mypy_config = tool.get("mypy", {})
    if isinstance(mypy_config, dict) and "plugins" in mypy_config:
        raise GuardError("mypy plugins are not allowed in the ADD guard")


def _validated_ref(value: str) -> str:
    if not _REF_RE.fullmatch(value) or ".." in value:
        raise GuardError(f"invalid Git ref: {value!r}")
    return value


def _validated_base(root: Path, value: str) -> str:
    validated = _validated_ref(value)
    if validated == "HEAD" or validated.startswith(("refs/", "origin/")):
        raise GuardError(f"invalid integration branch: {value!r}")
    valid = _run(
        ["git", "check-ref-format", "--branch", validated],
        cwd=root,
        check=False,
    )
    if valid.returncode != 0:
        raise GuardError(f"invalid integration branch: {value!r}")
    return validated


def _relative_files(root: Path, raw_paths: Sequence[str]) -> list[str]:
    if not raw_paths:
        raise GuardError("at least one explicit file path is required")

    files: list[str] = []
    for raw_path in raw_paths:
        if raw_path.startswith("-") or any(char in raw_path for char in "*?[]"):
            raise GuardError(f"path must be an explicit file: {raw_path!r}")
        candidate = Path(raw_path)
        if candidate.is_absolute() or ".." in candidate.parts:
            raise GuardError(f"path must stay inside the repository: {raw_path!r}")
        resolved = (root / candidate).resolve(strict=False)
        try:
            relative = resolved.relative_to(root)
        except ValueError as exc:
            raise GuardError(
                f"path resolves outside the repository: {raw_path!r}"
            ) from exc
        if relative.parts and relative.parts[0] == ".git":
            raise GuardError("Git internals cannot be staged")
        if resolved.exists():
            if not resolved.is_file():
                raise GuardError(f"path is not a regular file: {raw_path!r}")
        else:
            tracked = _run(
                ["git", "ls-files", "--error-unmatch", "--", relative.as_posix()],
                cwd=root,
                check=False,
            )
            if tracked.returncode != 0:
                raise GuardError(f"path does not exist: {raw_path!r}")
        files.append(relative.as_posix())

    if len(set(files)) != len(files):
        raise GuardError("the same file was provided more than once")
    return files


def _validated_test_target(root: Path, target: str) -> str:
    if not _TEST_TARGET_RE.fullmatch(target):
        raise GuardError("pytest target must be a path under tests/")

    path_text, separator, node_id = target.partition("::")
    path = Path(path_text)
    if ".." in path.parts:
        raise GuardError("pytest target cannot traverse outside tests/")

    tests_root = (root / "tests").resolve(strict=True)
    resolved = (root / path).resolve(strict=False)
    try:
        relative = resolved.relative_to(tests_root)
    except ValueError as exc:
        raise GuardError("pytest target resolves outside tests/") from exc
    if not relative.parts:
        raise GuardError("pytest target must name a file under tests/")

    canonical = (Path("tests") / relative).as_posix()
    return f"{canonical}{separator}{node_id}" if separator else canonical


def _pytest(root: Path, target: str | None) -> None:
    _assert_safe_tool_config(root)
    validated_target = None if target is None else _validated_test_target(root, target)

    with _execution_copy(root) as sandbox:
        environment = _sandbox_environment(sandbox)
        environment["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
        environment["PYTHONPATH"] = str(sandbox / "src")

        command = [
            sys.executable,
            "-m",
            "pytest",
            "-o",
            "addopts=",
            "-m",
            "not integration",
            "-p",
            "pytest_asyncio.plugin",
            "-p",
            "no:cacheprovider",
        ]
        if validated_target is not None:
            command.append(validated_target)
        _run_sandboxed(sandbox, command, environment)


def _ruff(root: Path) -> None:
    _assert_safe_tool_config(root)
    with _execution_copy(root) as sandbox:
        _run_sandboxed(
            sandbox,
            [sys.executable, "-m", "ruff", "check", "--no-fix", "src", "tests"],
            _sandbox_environment(sandbox),
        )


def _mypy(root: Path) -> None:
    _assert_safe_tool_config(root)
    with _execution_copy(root) as sandbox:
        environment = _sandbox_environment(sandbox)
        environment["MYPYPATH"] = str(sandbox / "src")
        _run_sandboxed(
            sandbox,
            [sys.executable, "-m", "mypy", "src", "tests"],
            environment,
        )


def _diff(root: Path, base: str | None) -> None:
    _run(
        [
            "git",
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--no-color",
            "HEAD",
        ],
        cwd=root,
    )
    if base is not None:
        _run(
            [
                "git",
                "diff",
                "--no-ext-diff",
                "--no-textconv",
                "--no-color",
                f"{base}...HEAD",
            ],
            cwd=root,
        )


def _status(root: Path) -> None:
    _run(
        ["git", "status", "--short", "--branch", "--untracked-files=all"],
        cwd=root,
    )


def _log(root: Path) -> None:
    _run(
        [
            "git",
            "log",
            "--no-ext-diff",
            "--no-textconv",
            "--no-color",
            "--oneline",
            "-20",
        ],
        cwd=root,
    )


def _show(root: Path) -> None:
    _run(
        [
            "git",
            "show",
            "--no-ext-diff",
            "--no-textconv",
            "--no-color",
            "--format=fuller",
            "HEAD",
        ],
        cwd=root,
    )


def _untracked(root: Path) -> None:
    _run(["git", "ls-files", "--others", "--exclude-standard"], cwd=root)


def _branch(root: Path) -> None:
    _run(
        ["git", "branch", "--list", "--format=%(refname:short) %(upstream:short)"],
        cwd=root,
    )


def _current_branch(root: Path) -> None:
    _run(["git", "branch", "--show-current"], cwd=root)


def _head(root: Path) -> None:
    _run(["git", "rev-parse", "HEAD"], cwd=root)


def _remote(root: Path) -> None:
    _run(["git", "remote", "-v"], cwd=root)


def _merge_base(root: Path, base: str) -> None:
    _run(
        ["git", "merge-base", _validated_ref(base), "HEAD"],
        cwd=root,
    )


def _clean_worktree(root: Path) -> None:
    result = _run(
        ["git", "status", "--porcelain"],
        cwd=root,
        capture=True,
    )
    if result.stdout:
        raise GuardError("the worktree must be clean before changing branches")


def _restore_index(root: Path) -> None:
    staged_paths = _run(
        ["git", "diff", "--cached", "--no-renames", "--name-only", "-z"],
        cwd=root,
        capture=True,
    ).stdout.split("\0")
    paths = [path for path in staged_paths if path]
    if paths:
        _run(["git", "reset", "--quiet", "--", *paths], cwd=root)


def _create_branch(
    root: Path,
    branch_type: str,
    issue: str,
    slug: str,
    base: str,
) -> None:
    if branch_type not in _BRANCH_TYPES:
        raise GuardError(f"unsupported branch type: {branch_type!r}")
    if not _ISSUE_RE.fullmatch(issue):
        raise GuardError("issue must be numeric")
    if not _SLUG_RE.fullmatch(slug):
        raise GuardError("slug must contain lowercase kebab-case words")
    validated_base = _validated_base(root, base)
    branch = f"{branch_type}/{issue}-{slug}"
    _clean_worktree(root)
    exists = _run(
        ["git", "show-ref", "--verify", "--quiet", f"refs/heads/{branch}"],
        cwd=root,
        check=False,
    )
    if exists.returncode == 0:
        raise GuardError(f"branch already exists: {branch}")
    _run(
        ["git", "switch", "-c", branch, validated_base],
        cwd=root,
    )


def _commit(
    root: Path,
    message: str,
    body: Sequence[str],
    raw_paths: Sequence[str],
) -> None:
    if len(message) > 72 or not _COMMIT_RE.fullmatch(message):
        raise GuardError(
            "commit subject must be a Conventional Commit of at most 72 characters"
        )
    files = _relative_files(root, raw_paths)

    staged = _run(
        ["git", "diff", "--cached", "--quiet", "--"],
        cwd=root,
        check=False,
    )
    if staged.returncode == 1:
        raise GuardError("the index already contains changes; refusing a mixed commit")
    if staged.returncode not in (0, 1):
        raise GuardError("could not inspect the Git index")

    for path in files:
        ignored = _run(
            ["git", "check-ignore", "-q", "--", path],
            cwd=root,
            check=False,
        )
        if ignored.returncode == 0:
            raise GuardError(f"refusing to stage an ignored file: {path}")
        if ignored.returncode != 1:
            raise GuardError(f"could not inspect ignore rules for: {path}")

    command = ["git", "commit", "-m", message]
    for paragraph in body:
        if not paragraph.strip():
            raise GuardError("commit body paragraphs must not be empty")
        command.extend(["-m", paragraph])

    try:
        _run(["git", "add", "--", *files], cwd=root)
        staged_paths = _run(
            ["git", "diff", "--cached", "--no-renames", "--name-only", "-z"],
            cwd=root,
            capture=True,
        ).stdout.split("\0")
        staged_files = {path for path in staged_paths if path}
        if staged_files != set(files):
            raise GuardError("the staged paths do not exactly match the requested files")
        _run(command, cwd=root)
    except subprocess.CalledProcessError as exc:
        _restore_index(root)
        raise GuardError("the commit failed; the guard restored the index") from exc
    except GuardError:
        _restore_index(root)
        raise


def _push(root: Path) -> None:
    branch_result = _run(
        ["git", "symbolic-ref", "--quiet", "--short", "HEAD"],
        cwd=root,
        capture=True,
    )
    branch = branch_result.stdout.strip()
    if not any(branch.startswith(f"{branch_type}/") for branch_type in _BRANCH_TYPES):
        raise GuardError("only feat/, fix/, docs/, test/ or chore/ branches may be pushed")
    if ".." in branch or branch.endswith("/") or "//" in branch:
        raise GuardError(f"invalid branch name: {branch!r}")
    _run(["git", "push", "-u", "origin", branch], cwd=root)


def _git_dir(root: Path) -> Path:
    result = _run(
        ["git", "rev-parse", "--git-dir"],
        cwd=root,
        capture=True,
    )
    git_dir = Path(result.stdout.strip())
    if not git_dir.is_absolute():
        git_dir = root / git_dir
    return git_dir.resolve()


def _validated_branch(branch: str) -> str:
    if not any(branch.startswith(f"{branch_type}/") for branch_type in _BRANCH_TYPES):
        raise GuardError("only ADD feature branches may carry a review artifact")
    if ".." in branch or branch.endswith("/") or "//" in branch:
        raise GuardError(f"invalid branch name: {branch!r}")
    return branch


def _strict_current_branch(root: Path) -> str:
    result = _run(
        ["git", "symbolic-ref", "--quiet", "--short", "HEAD"],
        cwd=root,
        capture=True,
        check=False,
    )
    if result.returncode != 0:
        raise GuardError("the current branch must be a named ADD branch")
    return _validated_branch(result.stdout.strip())


def _pull_request_data(root: Path, selector: str, fields: str) -> dict[str, object]:
    view = _run(
        ["gh", "pr", "view", selector, "--json", fields],
        cwd=root,
        capture=True,
    )
    try:
        data = json.loads(view.stdout)
    except json.JSONDecodeError as exc:
        raise GuardError("could not read the pull request metadata") from exc
    if not isinstance(data, dict):
        raise GuardError("could not read the pull request metadata")
    return data


def _create_pr(
    root: Path,
    base: str,
    issue: str,
    title: str,
    body: str,
) -> None:
    validated_base = _validated_base(root, base)
    if not _ISSUE_RE.fullmatch(issue):
        raise GuardError("issue must be numeric")
    if len(title) > 72 or "\n" in title or not _COMMIT_RE.fullmatch(title):
        raise GuardError("pull request title must be a Conventional Commit")
    if not body.strip():
        raise GuardError("pull request body must not be empty")

    branch = _strict_current_branch(root)
    current_head = _run(
        ["git", "rev-parse", "HEAD"],
        cwd=root,
        capture=True,
    ).stdout.strip()
    pull_request_body = f"Closes #{issue}\n\n{body.strip()}"
    created = _run(
        [
            "gh",
            "pr",
            "create",
            "--base",
            validated_base,
            "--head",
            branch,
            "--title",
            title,
            "--body",
            pull_request_body,
        ],
        cwd=root,
        capture=True,
    )
    match = re.search(r"https://\S+/pull/(\d+)", created.stdout)
    if match is None:
        raise GuardError("GitHub did not return the created pull request URL")
    url = match.group(0)
    number = match.group(1)

    data = _pull_request_data(
        root,
        url,
        "number,url,headRefOid,headRefName,baseRefName",
    )
    if str(data.get("number")) != number:
        raise GuardError("GitHub returned inconsistent pull request metadata")
    if data.get("headRefName") != branch:
        raise GuardError("the created pull request has an unexpected head branch")
    if data.get("baseRefName") != validated_base:
        raise GuardError("the created pull request has an unexpected base branch")
    remote_head = data.get("headRefOid")
    if not isinstance(remote_head, str) or remote_head.lower() != current_head.lower():
        raise GuardError("the created pull request does not point to the current HEAD")
    print(json.dumps(data, sort_keys=True))


def _review_artifact(root: Path, branch: str) -> Path:
    digest = hashlib.sha256(branch.encode("utf-8")).hexdigest()[:16]
    return _git_dir(root) / f"add-review-{digest}.json"


def _write_review_artifact(
    root: Path,
    branch: str,
    payload: Mapping[str, object],
) -> None:
    artifact = _review_artifact(root, branch)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix="add-review-",
        dir=artifact.parent,
    )
    temporary = Path(temporary_name)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, sort_keys=True)
        os.replace(temporary, artifact)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _read_review_artifact(root: Path, branch: str) -> dict[str, object]:
    artifact = _review_artifact(root, branch)
    if artifact.is_symlink() or not artifact.is_file():
        raise GuardError("the reviewed head artifact is missing")
    try:
        payload = json.loads(artifact.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise GuardError("the reviewed head artifact is invalid") from exc
    if not isinstance(payload, dict):
        raise GuardError("the reviewed head artifact is invalid")
    return payload


def _record_review(
    root: Path,
    branch: str,
    base: str,
    pull_request: str,
    reviewed_head: str,
) -> None:
    validated_branch = _validated_branch(branch)
    validated_base = _validated_base(root, base)
    if not _ISSUE_RE.fullmatch(pull_request):
        raise GuardError("pull request number must be numeric")
    if not _SHA_RE.fullmatch(reviewed_head):
        raise GuardError("reviewed head must be a full Git SHA")
    if _strict_current_branch(root) != validated_branch:
        raise GuardError("the review must be recorded from the reviewed branch")
    _clean_worktree(root)
    current_head = _run(
        ["git", "rev-parse", "HEAD"],
        cwd=root,
        capture=True,
    ).stdout.strip()
    if current_head.lower() != reviewed_head.lower():
        raise GuardError("the reviewed head must be the current HEAD")

    data = _pull_request_data(
        root,
        pull_request,
        "number,headRefOid,headRefName,baseRefName",
    )
    if str(data.get("number")) != pull_request:
        raise GuardError("the pull request number does not match its metadata")
    if data.get("headRefName") != validated_branch:
        raise GuardError("the pull request head branch does not match the review")
    if data.get("baseRefName") != validated_base:
        raise GuardError("the pull request base branch does not match the review")
    remote_head = data.get("headRefOid")
    if not isinstance(remote_head, str) or remote_head.lower() != reviewed_head.lower():
        raise GuardError("the pull request head does not match the reviewed head")

    payload: dict[str, object] = {
        "branch": validated_branch,
        "base": validated_base,
        "pull_request": pull_request,
        "reviewed_head": reviewed_head,
    }
    _write_review_artifact(root, validated_branch, payload)


def _merge_pr(root: Path, pull_request: str) -> None:
    if not _ISSUE_RE.fullmatch(pull_request):
        raise GuardError("pull request number must be numeric")
    data = _pull_request_data(
        root,
        pull_request,
        "number,headRefOid,headRefName,baseRefName",
    )
    if str(data.get("number")) != pull_request:
        raise GuardError("the pull request number does not match its metadata")
    actual_head = data.get("headRefOid")
    actual_branch = data.get("headRefName")
    actual_base = data.get("baseRefName")
    if not isinstance(actual_head, str) or not isinstance(actual_branch, str):
        raise GuardError("could not read the pull request head")
    if not isinstance(actual_base, str):
        raise GuardError("could not read the pull request base")
    try:
        validated_branch = _validated_branch(actual_branch)
    except GuardError as exc:
        raise GuardError("the pull request head is not an ADD branch") from exc

    payload = _read_review_artifact(root, validated_branch)
    if payload.get("branch") != validated_branch:
        raise GuardError("the reviewed head artifact belongs to another branch")
    if payload.get("pull_request") != pull_request:
        raise GuardError("the reviewed head artifact belongs to another pull request")
    if payload.get("base") != actual_base:
        raise GuardError("the pull request base changed after review")
    expected_head = payload.get("reviewed_head")
    if not isinstance(expected_head, str) or not _SHA_RE.fullmatch(expected_head):
        raise GuardError("the reviewed head artifact is invalid")
    if actual_head.lower() != expected_head.lower():
        raise GuardError("the pull request head changed after review")

    try:
        _run(["gh", "pr", "checks", pull_request], cwd=root)
    except subprocess.CalledProcessError as exc:
        raise GuardError("the pull request checks are not all green") from exc
    _run(
        [
            "gh",
            "pr",
            "merge",
            pull_request,
            "--merge",
            "--match-head-commit",
            expected_head,
        ],
        cwd=root,
    )
    _review_artifact(root, validated_branch).unlink(missing_ok=True)


def _sync(root: Path, base: str) -> None:
    validated_base = _validated_base(root, base)
    _clean_worktree(root)
    _run(["git", "fetch", "origin", validated_base], cwd=root)
    _run(["git", "switch", validated_base], cwd=root)
    _run(
        ["git", "pull", "--ff-only", "origin", validated_base],
        cwd=root,
    )


def _delete_branch(root: Path, branch: str) -> None:
    if not any(branch.startswith(f"{branch_type}/") for branch_type in _BRANCH_TYPES):
        raise GuardError("only ADD feature branches may be deleted")
    current = _run(
        ["git", "branch", "--show-current"],
        cwd=root,
        capture=True,
    ).stdout.strip()
    if branch == current:
        raise GuardError("cannot delete the current branch")
    _run(["git", "branch", "-d", branch], cwd=root)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    pytest_parser = commands.add_parser("pytest")
    pytest_parser.add_argument("target", nargs="?")

    commands.add_parser("ruff")
    commands.add_parser("mypy")

    diff_parser = commands.add_parser("diff")
    diff_parser.add_argument("base", nargs="?")

    commands.add_parser("status")
    commands.add_parser("log")
    commands.add_parser("show")
    commands.add_parser("untracked")
    commands.add_parser("branch")
    commands.add_parser("current")
    commands.add_parser("head")
    commands.add_parser("remote")

    merge_base_parser = commands.add_parser("merge-base")
    merge_base_parser.add_argument("base")

    branch_parser = commands.add_parser("create-branch")
    branch_parser.add_argument("branch_type", choices=_BRANCH_TYPES)
    branch_parser.add_argument("issue")
    branch_parser.add_argument("slug")
    branch_parser.add_argument("base")

    commit_parser = commands.add_parser("commit")
    commit_parser.add_argument("--message", required=True)
    commit_parser.add_argument("--body", action="append", default=[])
    commit_parser.add_argument("paths", nargs="+")

    commands.add_parser("push")

    create_pr_parser = commands.add_parser("create-pr")
    create_pr_parser.add_argument("--base", required=True)
    create_pr_parser.add_argument("--issue", required=True)
    create_pr_parser.add_argument("--title", required=True)
    create_pr_parser.add_argument("--body", required=True)

    review_parser = commands.add_parser("record-review")
    review_parser.add_argument("branch")
    review_parser.add_argument("base")
    review_parser.add_argument("pull_request")
    review_parser.add_argument("reviewed_head")

    merge_parser = commands.add_parser("merge-pr")
    merge_parser.add_argument("pull_request")

    sync_parser = commands.add_parser("sync")
    sync_parser.add_argument("base")

    delete_parser = commands.add_parser("delete-branch")
    delete_parser.add_argument("branch")

    return parser


def _dispatch(args: argparse.Namespace) -> None:
    root = _root()
    if args.command == "pytest":
        _pytest(root, args.target)
    elif args.command == "ruff":
        _ruff(root)
    elif args.command == "mypy":
        _mypy(root)
    elif args.command == "diff":
        _diff(root, args.base)
    elif args.command == "status":
        _status(root)
    elif args.command == "log":
        _log(root)
    elif args.command == "show":
        _show(root)
    elif args.command == "untracked":
        _untracked(root)
    elif args.command == "branch":
        _branch(root)
    elif args.command == "current":
        _current_branch(root)
    elif args.command == "head":
        _head(root)
    elif args.command == "remote":
        _remote(root)
    elif args.command == "merge-base":
        _merge_base(root, args.base)
    elif args.command == "create-branch":
        _create_branch(root, args.branch_type, args.issue, args.slug, args.base)
    elif args.command == "commit":
        _commit(root, args.message, args.body, args.paths)
    elif args.command == "push":
        _push(root)
    elif args.command == "create-pr":
        _create_pr(root, args.base, args.issue, args.title, args.body)
    elif args.command == "record-review":
        _record_review(
            root,
            args.branch,
            args.base,
            args.pull_request,
            args.reviewed_head,
        )
    elif args.command == "merge-pr":
        _merge_pr(root, args.pull_request)
    elif args.command == "sync":
        _sync(root, args.base)
    elif args.command == "delete-branch":
        _delete_branch(root, args.branch)
    else:
        raise GuardError(f"unsupported command: {args.command}")


def main() -> int:
    parser = _parser()
    args = parser.parse_args()
    try:
        _dispatch(args)
    except GuardError as exc:
        print(f"add_guard: {exc}", file=sys.stderr)
        return 2
    except subprocess.CalledProcessError as exc:
        print(f"add_guard: command failed: {exc.cmd}", file=sys.stderr)
        return exc.returncode or 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
