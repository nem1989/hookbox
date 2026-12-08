"""Run the Windows installer with an executable shim, without network or pip changes."""

import base64
import os
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows batch installer")


@pytest.fixture(scope="module")
def fake_python(tmp_path_factory):
    directory = tmp_path_factory.mktemp("python shim")
    executable = directory / "bootstrap.exe"
    # A real .exe preserves the exact cmd.exe invocation behavior, unlike .bat shims.
    source = r'''
using System;
using System.IO;
using System.Text;
using System.Collections.Generic;
public class PythonShim {
    public static int Main(string[] args) {
        string exe = System.Reflection.Assembly.GetExecutingAssembly().Location;
        var fields = new List<string> { Directory.GetCurrentDirectory(), exe };
        foreach (string name in new[] { "PYTHONHOME", "PYTHONPATH", "PYTHONUTF8", "PYTHONIOENCODING", "PYTHONNOUSERSITE", "PYTHONSAFEPATH" })
            fields.Add(Environment.GetEnvironmentVariable(name) ?? "");
        fields.AddRange(args);
        File.AppendAllText(Environment.GetEnvironmentVariable("FAKE_LOG"),
            String.Join("|", fields.ConvertAll(x => Convert.ToBase64String(Encoding.UTF8.GetBytes(x)) )) + "\n");
        if (args.Length > 0 && args[0] == "-3")
            args = new List<string>(args).GetRange(1, args.Length - 1).ToArray();
        string joined = String.Join(" ", args);
        bool inVenv = exe.IndexOf(".venv", StringComparison.OrdinalIgnoreCase) >= 0;
        string step = args.Length > 0 && args[0] == "-c" ? (inVenv ? "validate_venv" : "validate_bootstrap") :
            joined.Contains("-m venv") ? "venv" :
            joined.Contains("pip install") ? "install" :
            joined.Contains("pip check") ? "check" :
            joined.Contains("initialize-config.py") ? "initialize" : "config_check";
        string failProgram = Environment.GetEnvironmentVariable("FAKE_FAIL_PROGRAM");
        if (step == Environment.GetEnvironmentVariable("FAKE_FAIL_STEP") &&
            (String.IsNullOrEmpty(failProgram) || Path.GetFileName(exe) == failProgram))
            return Int32.Parse(Environment.GetEnvironmentVariable("FAKE_FAIL_CODE") ?? "19");
        if (step == "venv") {
            string target = Path.Combine(args[args.Length - 1], "Scripts");
            Directory.CreateDirectory(target);
            File.Copy(exe, Path.Combine(target, "python.exe"));
        }
        return 0;
    }
}
'''
    source_file = directory / "shim.cs"
    source_file.write_text(source, encoding="utf-8")
    command = "$ErrorActionPreference='Stop'; Add-Type -TypeDefinition (Get-Content -LiteralPath $env:SHIM_SOURCE -Raw) -OutputAssembly $env:SHIM_EXE -OutputType ConsoleApplication"
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
        env={**os.environ, "SHIM_SOURCE": str(source_file), "SHIM_EXE": str(executable)},
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    return executable


@pytest.fixture
def setup_project(tmp_path, fake_python):
    project = tmp_path / "Hookbox with spaces"
    (project / "scripts").mkdir(parents=True)
    (project / "hookbox").mkdir()
    shutil.copyfile(ROOT / "scripts/setup-windows.bat", project / "scripts/setup-windows.bat")
    shutil.copyfile(ROOT / "scripts/setup-windows.ps1", project / "scripts/setup-windows.ps1")
    for name in ("main.py", "hookbox/config.py", "scripts/initialize-config.py", "requirements.txt", "requirements-dev.txt"):
        (project / name).write_text("# fixture\n", encoding="utf-8")
    caller = tmp_path / "unrelated directory"
    caller.mkdir()
    return project, caller, fake_python


def run_setup(setup_project, *args, existing=False, **env_changes):
    project, caller, fake_python = setup_project
    if existing:
        executable = project / ".venv/Scripts/python.exe"
        executable.parent.mkdir(parents=True)
        shutil.copyfile(fake_python, executable)
    log = caller / "calls.log"
    env = {
        **os.environ, "HOOKBOX_PYTHON": str(fake_python), "FAKE_LOG": str(log),
        "PYTHONHOME": "poison-home", "PYTHONPATH": "poison-path", **env_changes,
    }
    result = subprocess.run(
        ["cmd.exe", "/d", "/c", "call", str(project / "scripts/setup-windows.bat"), *args],
        cwd=caller, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
    )
    calls = []
    if log.exists():
        for line in log.read_text(encoding="utf-8-sig").splitlines():
            values = [base64.b64decode(value).decode("utf-8") for value in line.split("|")]
            calls.append({"cwd": values[0], "exe": values[1], "env": values[2:8], "args": values[8:]})
    return result, calls


def test_fresh_setup_from_unrelated_directory_and_isolated_environment(setup_project):
    project, caller, _ = setup_project
    result, calls = run_setup(setup_project)
    assert result.returncode == 0, result.stdout + result.stderr
    assert len(calls) == 7
    assert calls[0]["args"][0] == "-c"
    assert "sys.version_info >= (3, 11)" in calls[0]["args"][1]
    assert calls[1]["args"] == ["-m", "venv", str(project / ".venv")]
    assert "sys.prefix != sys.base_prefix" in calls[2]["args"][1]
    assert calls[3]["args"] == ["-m", "pip", "install", "--upgrade", "--requirement", str(project / "requirements.txt")]
    assert calls[4]["args"] == ["-m", "pip", "check"]
    assert calls[5]["args"] == ["-I", str(project / "scripts/initialize-config.py")]
    assert calls[6]["args"] == [str(project / "main.py"), "--config", str(project / "config.yaml"), "--check-config"]
    for call in calls:
        assert call["env"] == ["", "", "1", "utf-8", "1", "1"]
    assert all(Path(call["cwd"]) == project for call in calls[3:])
    assert not (caller / ".venv").exists()
    assert "Open /admin" in result.stdout
    assert "First startup creates data/.hookbox-admin-password" in result.stdout
    assert ".hookbox-token" not in result.stdout


def test_dev_setup_reuses_existing_environment_and_preserves_config(setup_project):
    project, _, _ = setup_project
    config = project / "config.yaml"
    config.write_bytes(b"existing config\r\n")
    result, calls = run_setup(setup_project, "--dev", existing=True, HOOKBOX_PYTHON="missing-override.exe")
    assert result.returncode == 0, result.stdout + result.stderr
    assert len(calls) == 5
    assert all(".venv" in call["exe"] for call in calls)
    assert calls[1]["args"][-1] == str(project / "requirements-dev.txt")
    assert config.read_bytes() == b"existing config\r\n"


@pytest.mark.parametrize("arguments,status", [(["--help"], 0), (["--unknown"], 2), (["--dev", "extra"], 2), (["--help", "extra"], 2), (["--dev", "", "extra"], 2)])
def test_argument_handling_precedes_mutation(setup_project, arguments, status):
    project, _, _ = setup_project
    result, calls = run_setup(setup_project, *arguments)
    assert result.returncode == status
    assert calls == []
    assert not (project / ".venv").exists()


@pytest.mark.parametrize("kind", ["file", "directory"])
def test_broken_environment_is_preserved(setup_project, kind):
    project, _, _ = setup_project
    target = project / ".venv"
    if kind == "file":
        target.write_text("keep", encoding="utf-8")
    else:
        target.mkdir()
        (target / "keep.txt").write_text("keep", encoding="utf-8")
    result, calls = run_setup(setup_project)
    assert result.returncode == 2
    assert calls == []
    assert (target if kind == "file" else target / "keep.txt").read_text(encoding="utf-8") == "keep"


def test_linked_environment_is_rejected(setup_project):
    project, caller, _ = setup_project
    target = caller / "external env"
    target.mkdir()
    result = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(project / ".venv"), str(target)], capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr
    result, calls = run_setup(setup_project)
    assert result.returncode == 2
    assert calls == []
    assert list(target.iterdir()) == []


@pytest.mark.parametrize("step,count,expected", [
    ("validate_bootstrap", 1, 2), ("venv", 2, 19), ("validate_venv", 3, 2),
    ("install", 4, 19), ("check", 5, 19), ("initialize", 6, 19), ("config_check", 7, 19),
])
def test_failures_stop_following_steps(setup_project, step, count, expected):
    result, calls = run_setup(setup_project, FAKE_FAIL_STEP=step)
    assert result.returncode == expected, result.stdout + result.stderr
    assert len(calls) == count
    assert "Hookbox is ready" not in result.stdout


@pytest.mark.parametrize("launcher_old", [False, True])
def test_python_discovery_uses_launcher_then_falls_back(setup_project, launcher_old):
    _, caller, fake_python = setup_project
    tools_dir = caller / "python tools"
    tools_dir.mkdir()
    shutil.copyfile(fake_python, tools_dir / "py.exe")
    shutil.copyfile(fake_python, tools_dir / "python.exe")
    system32 = Path(os.environ["SystemRoot"]) / "System32"
    path = os.pathsep.join(map(str, [tools_dir, system32, system32 / "WindowsPowerShell/v1.0"]))
    options = {"FAKE_FAIL_STEP": "validate_bootstrap", "FAKE_FAIL_PROGRAM": "py.exe"} if launcher_old else {}
    result, calls = run_setup(setup_project, HOOKBOX_PYTHON="", PATH=path, **options)
    assert result.returncode == 0, result.stdout + result.stderr
    assert Path(calls[0]["exe"]).name == "py.exe"
    assert calls[0]["args"][:2] == ["-3", "-c"]
    if launcher_old:
        assert Path(calls[1]["exe"]).name == "python.exe"
        assert calls[1]["args"][0] == "-c"
        assert calls[2]["args"][:2] == ["-m", "venv"]
    else:
        assert calls[1]["args"][:3] == ["-3", "-m", "venv"]


def test_missing_python_does_not_create_environment(setup_project):
    project, _, _ = setup_project
    system32 = Path(os.environ["SystemRoot"]) / "System32"
    path = os.pathsep.join(map(str, [system32, system32 / "WindowsPowerShell/v1.0"]))
    result, calls = run_setup(setup_project, HOOKBOX_PYTHON="", PATH=path)
    assert result.returncode == 2
    assert "Python 3.11 or newer was not found" in result.stdout
    assert calls == []
    assert not (project / ".venv").exists()


@pytest.mark.parametrize("step,status,count", [("", 0, 7), ("validate_bootstrap", 2, 1), ("install", 19, 4)])
def test_source_archive_lf_batch_handles_success_and_failure(setup_project, step, status, count):
    project, _, _ = setup_project
    batch = project / "scripts/setup-windows.bat"
    batch.write_bytes(batch.read_bytes().replace(b"\r\n", b"\n"))
    result, calls = run_setup(setup_project, FAKE_FAIL_STEP=step)
    assert result.returncode == status, result.stdout + result.stderr
    assert len(calls) == count
