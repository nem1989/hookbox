"""Exercise the POSIX installer with fake interpreters, without package installs."""

import os
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]


def posix_path(path):
    value = Path(path).as_posix()
    if os.name == "nt":
        return f"/{value[0].lower()}{value[2:]}"
    return value


@pytest.fixture(scope="module")
def shell():
    if os.name == "nt":
        candidates = [Path("C:/Program Files/Git/bin/bash.exe"), Path("C:/Program Files/Git/usr/bin/bash.exe")]
        executable = next((str(path) for path in candidates if path.is_file()), None)
    else:
        executable = shutil.which("sh")
    if executable is None:
        pytest.skip("POSIX shell (or Git Bash on Windows) is unavailable")
    return executable


FAKE_PYTHON = r'''#!/bin/sh
set -eu
printf 'BEGIN\n' >> "$TRACE_FILE"
printf '%s\n' "$@" >> "$TRACE_FILE"
printf 'END\n' >> "$TRACE_FILE"
printf '%s|%s|%s|%s|%s|%s\n' "$PWD" "${PYTHONHOME-unset}" "${PYTHONPATH-unset}" "$PYTHONUTF8" "$PYTHONNOUSERSITE" "$PYTHONSAFEPATH" >> "$ENV_TRACE_FILE"
case "$1" in
  -c)
    case "$2" in
      *sys.base_prefix*) stage=validate ;;
      *) stage=version ;;
    esac
    ;;
  -m)
    case "$2" in
      venv) stage=create ;;
      pip) stage=$3 ;;
      *) exit 99 ;;
    esac
    ;;
  -I) stage=initialize ;;
  */main.py) stage=config ;;
  *) exit 99 ;;
esac
if [ "${FAIL_STAGE-}" = "$stage" ]; then exit 7; fi
if [ "$stage" = create ]; then
  mkdir -p "$3/bin"
  cp "$0" "$3/bin/python"
  chmod +x "$3/bin/python"
fi
'''


@pytest.fixture
def installation(tmp_path, shell):
    root = tmp_path / "Hookbox installation with spaces"
    (root / "scripts").mkdir(parents=True)
    (root / "hookbox").mkdir()
    shutil.copyfile(ROOT / "scripts/setup-linux.sh", root / "scripts/setup-linux.sh")
    for name in ("main.py", "requirements.txt", "requirements-dev.txt", "scripts/initialize-config.py"):
        (root / name).write_text("# test fixture\n", encoding="utf-8")
    bootstrap = tmp_path / "Python with spaces"
    bootstrap.write_text(FAKE_PYTHON, encoding="utf-8", newline="\n")
    bootstrap.chmod(0o700)
    trace = tmp_path / "calls.txt"
    env_trace = tmp_path / "environment.txt"
    unrelated = tmp_path / "unrelated working directory"
    unrelated.mkdir()

    def run(*args, **changes):
        env = {
            **os.environ,
            "HOOKBOX_PYTHON": posix_path(bootstrap),
            "TRACE_FILE": posix_path(trace), "ENV_TRACE_FILE": posix_path(env_trace),
            "PYTHONHOME": "untrusted-home", "PYTHONPATH": "untrusted-imports",
            **changes,
        }
        result = subprocess.run(
            [shell, posix_path(root / "scripts/setup-linux.sh"), *args],
            cwd=unrelated, env=env, text=True, capture_output=True, timeout=20,
        )
        calls = []
        if trace.exists():
            for block in trace.read_text(encoding="utf-8").split("BEGIN\n")[1:]:
                calls.append(block.removesuffix("END\n").splitlines())
        return result, calls

    return root, bootstrap, trace, env_trace, run


def test_linux_setup_creates_environment_and_runs_all_stages_from_project_root(installation):
    root, _, _, env_trace, run = installation
    result, calls = run()
    assert result.returncode == 0, result.stderr
    assert [call[:2] for call in calls] == [
        ["-c", "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)"],
        ["-m", "venv"],
        ["-c", "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) and sys.prefix != sys.base_prefix else 1)"],
        ["-m", "pip"], ["-m", "pip"],
        ["-I", posix_path(root / "scripts/initialize-config.py")],
        [posix_path(root / "main.py"), "--config"],
    ]
    assert calls[1][2] == posix_path(root / ".venv")
    assert calls[3] == ["-m", "pip", "install", "--upgrade", "--requirement", posix_path(root / "requirements.txt")]
    assert calls[4] == ["-m", "pip", "check"]
    assert calls[6] == [posix_path(root / "main.py"), "--config", posix_path(root / "config.yaml"), "--check-config"]
    assert all(line == f"{posix_path(root)}|unset|unset|1|1|1" for line in env_trace.read_text().splitlines())
    assert "No service was registered or started" in result.stdout
    assert "Open /admin" in result.stdout
    assert "First startup creates data/.hookbox-admin-password" in result.stdout
    assert ".hookbox-token" not in result.stdout


def test_linux_setup_reuses_existing_environment_and_preserves_config_and_token(installation):
    root, bootstrap, _, _, run = installation
    (root / ".venv/bin").mkdir(parents=True)
    shutil.copyfile(bootstrap, root / ".venv/bin/python")
    (root / ".venv/bin/python").chmod(0o700)
    (root / "config.yaml").write_bytes(b"user-owned config\n")
    (root / ".hookbox-token").write_bytes(b"user-owned token\n")
    result, calls = run("--dev", HOOKBOX_PYTHON="/does/not/exist")
    assert result.returncode == 0, result.stderr
    assert len(calls) == 5
    assert "sys.base_prefix" in calls[0][1]
    assert calls[1][-1] == posix_path(root / "requirements-dev.txt")
    assert (root / "config.yaml").read_bytes() == b"user-owned config\n"
    assert (root / ".hookbox-token").read_bytes() == b"user-owned token\n"


@pytest.mark.parametrize("args,code", [(('--help',), 0), (('--invalid',), 2), (('--dev', '--dev'), 2), (('--help', 'extra'), 2)])
def test_linux_setup_help_and_invalid_arguments_do_not_mutate(installation, args, code):
    root, _, _, _, run = installation
    result, calls = run(*args)
    assert result.returncode == code
    assert "Usage:" in result.stdout + result.stderr
    assert calls == []
    assert not (root / ".venv").exists()


@pytest.mark.parametrize("kind", ["file", "broken-directory"])
def test_linux_setup_refuses_invalid_existing_venv_without_mutation(installation, kind):
    root, _, _, _, run = installation
    path = root / ".venv"
    if kind == "file":
        path.write_text("keep me", encoding="utf-8")
    else:
        path.mkdir()
        (path / "keep.txt").write_text("keep me", encoding="utf-8")
    result, calls = run()
    assert result.returncode == 2
    assert calls == []
    assert (path if kind == "file" else path / "keep.txt").read_text() == "keep me"


@pytest.mark.skipif(os.name == "nt", reason="Windows symlink creation requires extra privileges")
def test_linux_setup_refuses_symlink_venv_even_if_dangling(installation, tmp_path):
    root, _, _, _, run = installation
    (root / ".venv").symlink_to(tmp_path / "missing-target", target_is_directory=True)
    result, calls = run()
    assert result.returncode == 2
    assert "symbolic link" in result.stderr
    assert calls == []


def test_linux_setup_missing_interpreter_is_actionable(installation):
    root, _, _, _, run = installation
    result, calls = run(HOOKBOX_PYTHON="/does/not/exist")
    assert result.returncode == 2
    assert "HOOKBOX_PYTHON" in result.stderr
    assert not (root / ".venv").exists()
    assert calls == []


@pytest.mark.parametrize("stage,expected_count,exit_code", [
    ("version", 1, 2), ("create", 2, 7), ("validate", 3, 2),
    ("install", 4, 7), ("check", 5, 7), ("initialize", 6, 7), ("config", 7, 7),
])
def test_linux_setup_stops_at_first_failed_stage(installation, stage, expected_count, exit_code):
    _, _, _, _, run = installation
    result, calls = run(FAIL_STAGE=stage)
    assert result.returncode == exit_code
    assert len(calls) == expected_count
    assert "Hookbox is ready" not in result.stdout


def test_linux_setup_rejects_incomplete_source_before_creating_environment(installation):
    root, _, _, _, run = installation
    (root / "main.py").unlink()
    result, calls = run()
    assert result.returncode == 2
    assert "incomplete Hookbox" in result.stderr
    assert not (root / ".venv").exists()
    assert calls == []
