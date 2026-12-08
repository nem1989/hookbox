"""Update an installed Hookbox tree from Git or ZIP; restore is always explicit.

Run with a base Python interpreter, not with the virtual environment being replaced.
Only application files are supplied by a release. Local configuration and data stay put.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import uuid
import zipfile


class UpdateError(RuntimeError):
    pass


DIRECTORIES = {"hookbox", "scripts", "deploy", "examples", "tests", "docs", ".github"}
FILES = {"main.py", "requirements.txt", "requirements-dev.txt", "requirements.lock",
         "config.example.yaml", "README.md", "AGENTS.md", ".gitignore", ".gitattributes",
         "pyproject.toml", "LICENSE", "CHANGELOG.md"}
PRIVATE = {"config.yaml", ".hookbox-token", ".env", ".git", ".venv", "logs", "data"}
MARKERS = ("main.py", "hookbox/__init__.py", "requirements.txt", "config.example.yaml",
           "scripts/setup-linux.sh", "scripts/setup-windows.bat", "scripts/setup-windows.ps1",
           "scripts/initialize-config.py")
MAX_ARCHIVE_BYTES = 256 * 1024 * 1024
MAX_ARCHIVE_ENTRIES = 20_000


def is_link(path: Path) -> bool:
    metadata = path.lstat()
    return stat.S_ISLNK(metadata.st_mode) or bool(
        getattr(metadata, "st_file_attributes", 0)
        & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    )


def real_path(path: Path, *, directory: bool) -> None:
    if is_link(path) or (not path.is_dir() if directory else not path.is_file()):
        raise UpdateError(f"Expected a real {'directory' if directory else 'file'}: {path}")


def validate_root(path: Path, *, project_required: bool = True) -> Path:
    path = path.absolute()
    real_path(path, directory=True)
    root = path.resolve(strict=True)
    if root.parent == root or root.name.lower() in {"opt", "usr", "var", "home", "users", "windows", "program files"}:
        raise UpdateError("Choose a dedicated Hookbox application directory")
    if project_required:
        validate_project(root)
    return root


def validate_project(root: Path) -> None:
    for marker in MARKERS:
        path = root
        for component in Path(marker).parts:
            path /= component
            real_path(path, directory=path != root / marker)


def checked_remove(path: Path, parent: Path) -> None:
    """Remove only one checked child of an already known directory, never its target."""
    if path.parent.resolve() != parent.resolve() or path.name in {"", ".", ".."}:
        raise UpdateError("Refusing to remove a path outside the expected directory")
    if not os.path.lexists(path):
        return
    if is_link(path):
        raise UpdateError(f"Refusing to remove a link: {path}")
    if path.is_dir():
        def clear_readonly(function, filename, exception_info):
            failed = Path(filename)
            if (os.name != "nt" or not isinstance(exception_info[1], PermissionError)
                    or not failed.resolve().is_relative_to(path.resolve()) or is_link(failed)):
                raise exception_info[1]
            failed.chmod(failed.stat().st_mode | stat.S_IWRITE)
            function(filename)
        shutil.rmtree(path, onerror=clear_readonly)
    elif path.is_file():
        path.unlink()
    else:
        raise UpdateError(f"Refusing to remove a special file: {path}")


def run(arguments: list[str], *, cwd: Path | None = None, capture: bool = True) -> str:
    result = subprocess.run(arguments, cwd=cwd, check=False, text=True,
                            encoding="utf-8", errors="replace",
                            stdout=subprocess.PIPE if capture else None,
                            stderr=subprocess.PIPE if capture else None)
    if result.returncode:
        # Git URLs and package diagnostics may include credentials; don't echo them.
        raise UpdateError(f"{Path(arguments[0]).name} failed with exit code {result.returncode}")
    return result.stdout.strip() if capture else ""


@contextmanager
def update_lock(root: Path):
    lock = root.with_name(root.name + ".update.lock")
    if os.path.lexists(lock):
        real_path(lock, directory=False)
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(lock, flags, 0o600)
    acquired = False
    try:
        if os.name == "nt":
            import msvcrt
            if os.fstat(descriptor).st_size == 0:
                os.write(descriptor, b" ")
            os.lseek(descriptor, 0, os.SEEK_SET)
            try:
                msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
            except OSError:
                raise UpdateError("Another updater is running for this installation") from None
        else:
            import fcntl
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise UpdateError("Another updater is running for this installation") from None
        acquired = True
        yield
    finally:
        if acquired:
            if os.name == "nt":
                os.lseek(descriptor, 0, os.SEEK_SET)
                msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)
        # Keep the lock inode: unlinking it would let concurrent waiters use different locks.


def safe_member(name: str) -> tuple[str, ...]:
    if not name or "\\" in name or ":" in name or name.startswith("/") or "\x00" in name:
        raise UpdateError("Archive contains an unsafe path")
    parts = name.rstrip("/").split("/")
    if any(not part or part in {".", ".."} or part.endswith((".", " "))
           or any(ord(char) < 32 for char in part)
           or re.fullmatch(r"(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", part)
           for part in parts):
        raise UpdateError("Archive contains an unsafe path")
    return tuple(parts)


def prepare_zip(archive: Path, staging: Path) -> Path:
    """Validate the complete namespace before extracting even one file."""
    with zipfile.ZipFile(archive) as source:
        entries = source.infolist()
        if not entries or len(entries) > MAX_ARCHIVE_ENTRIES or sum(item.file_size for item in entries) > MAX_ARCHIVE_BYTES:
            raise UpdateError("Archive is empty or exceeds the release size limit")
        paths = [(item, safe_member(item.filename)) for item in entries]
        # Accept either a release tree at its root or one GitHub ZIP wrapper directory.
        has_root_main = any(parts == ("main.py",) for _, parts in paths)
        first = {parts[0] for _, parts in paths}
        prefix = () if has_root_main else (next(iter(first)),) if len(first) == 1 else None
        if prefix is None:
            raise UpdateError("Archive must contain one Hookbox release tree")
        names: dict[str, bool] = {}
        spellings: dict[str, str] = {}
        extracted = []
        for item, full in paths:
            parts = full[len(prefix):]
            if not parts:
                if not item.is_dir():
                    raise UpdateError("Archive release root is not a directory")
                continue
            lowered = tuple(part.casefold() for part in parts)
            if any(part in {".git", ".venv", "__pycache__"} for part in lowered) or lowered[0] in PRIVATE or lowered[0].startswith(".env."):
                raise UpdateError("Release contains private configuration or runtime files")
            if parts[0] not in DIRECTORIES | FILES or (parts[0] in FILES and len(parts) != 1):
                raise UpdateError(f"Unsupported release path: {parts[0]}")
            mode = item.external_attr >> 16
            file_type = stat.S_IFMT(mode)
            if file_type not in {0, stat.S_IFREG, stat.S_IFDIR} or (file_type == stat.S_IFDIR and not item.is_dir()):
                raise UpdateError("Release contains a link or special file")
            key = "/".join(lowered)
            for count in range(1, len(parts) + 1):
                folded = "/".join(lowered[:count])
                spelling = "/".join(parts[:count])
                if folded in spellings and spellings[folded] != spelling:
                    raise UpdateError("Release contains case-colliding parent paths")
                spellings[folded] = spelling
            if key in names:
                raise UpdateError("Release contains duplicate or case-colliding paths")
            names[key] = item.is_dir()
            extracted.append((item, parts))
        for key in names:
            parent = PurePosixPath(key).parent
            while str(parent) != ".":
                if str(parent) in names and not names[str(parent)]:
                    raise UpdateError("Release path conflicts with a parent file")
                parent = parent.parent
        release = staging / "release"
        release.mkdir()
        for item, parts in extracted:
            destination = release.joinpath(*parts)
            if item.is_dir():
                destination.mkdir(parents=True, exist_ok=True)
            else:
                destination.parent.mkdir(parents=True, exist_ok=True)
                with source.open(item) as reader, destination.open("xb") as writer:
                    shutil.copyfileobj(reader, writer)
                destination.chmod(0o750 if item.external_attr >> 16 & 0o111 else 0o640)
        validate_project(release)
        return release


def git_output(root: Path, *args: str) -> str:
    return run(["git", "-C", str(root), *args])


def prepare_git(root: Path, staging: Path) -> tuple[Path, str]:
    real_path(root / ".git", directory=True)
    git_output(root, "diff", "--quiet")
    git_output(root, "diff", "--cached", "--quiet")
    branch = git_output(root, "symbolic-ref", "--quiet", "--short", "HEAD")
    remote = git_output(root, "config", "--get", f"branch.{branch}.remote")
    merge = git_output(root, "config", "--get", f"branch.{branch}.merge")
    if remote == "." or not merge.startswith("refs/heads/"):
        raise UpdateError("Git mode requires a tracked branch on a remote repository")
    # Fetch updates Git metadata only. No worktree is modified before validation/backup.
    git_output(root, "fetch", "--no-tags", "--", remote, merge)
    target = git_output(root, "rev-parse", "FETCH_HEAD^{commit}")
    git_output(root, "merge-base", "--is-ancestor", "HEAD", target)
    archive = staging / "source.zip"
    git_output(root, "archive", "--format=zip", f"--output={archive}", target)
    release = prepare_zip(archive, staging)
    for item in release.rglob("*"):
        if item.is_file():
            local = root / item.relative_to(release)
            if os.path.lexists(local):
                relative = item.relative_to(release).as_posix()
                git_output(root, "ls-files", "--error-unmatch", "--", relative)
    return release, target


class WindowsPermissions:
    """Copy NTFS DACLs without depending on translated command output."""

    def __init__(self):
        import ctypes
        from ctypes import wintypes
        self.ctypes = ctypes
        self.api = ctypes.WinDLL("advapi32", use_last_error=True)
        self.api.GetFileSecurityW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p,
                                             wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
        self.api.GetFileSecurityW.restype = wintypes.BOOL
        self.api.SetFileSecurityW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p]
        self.api.SetFileSecurityW.restype = wintypes.BOOL
        self.api.GetSecurityDescriptorDacl.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL),
                                                       ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.BOOL)]
        self.api.GetSecurityDescriptorDacl.restype = wintypes.BOOL
        self.api.SetNamedSecurityInfoW.argtypes = [wintypes.LPWSTR, ctypes.c_int, wintypes.DWORD,
                                                  ctypes.c_void_p, ctypes.c_void_p,
                                                  ctypes.c_void_p, ctypes.c_void_p]
        self.api.SetNamedSecurityInfoW.restype = wintypes.DWORD
        self.api.GetSecurityDescriptorControl.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.WORD),
                                                          ctypes.POINTER(wintypes.DWORD)]
        self.api.GetSecurityDescriptorControl.restype = wintypes.BOOL

    def read(self, path: Path) -> bytes:
        ctypes = self.ctypes
        needed = ctypes.c_ulong()
        self.api.GetFileSecurityW(str(path), 4, None, 0, ctypes.byref(needed))
        if not needed.value:
            raise ctypes.WinError(ctypes.get_last_error())
        buffer = ctypes.create_string_buffer(needed.value)
        if not self.api.GetFileSecurityW(str(path), 4, buffer, needed.value, ctypes.byref(needed)):
            raise ctypes.WinError(ctypes.get_last_error())
        return buffer.raw

    def write(self, path: Path, descriptor: bytes, *, propagate: bool = False) -> None:
        ctypes = self.ctypes
        buffer = ctypes.create_string_buffer(descriptor)
        control, revision = ctypes.c_ushort(), ctypes.c_ulong()
        if not self.api.GetSecurityDescriptorControl(buffer, ctypes.byref(control), ctypes.byref(revision)):
            raise ctypes.WinError(ctypes.get_last_error())
        present, defaulted, dacl = ctypes.c_int(), ctypes.c_int(), ctypes.c_void_p()
        if not self.api.GetSecurityDescriptorDacl(buffer, ctypes.byref(present), ctypes.byref(dacl), ctypes.byref(defaulted)):
            raise ctypes.WinError(ctypes.get_last_error())
        flags = 4 | (0x80000000 if control.value & 0x1000 else 0x20000000)
        mode = path.stat().st_mode
        readonly = not mode & stat.S_IWRITE
        if readonly:
            path.chmod(mode | stat.S_IWRITE)
        try:
            if propagate:
                error = self.api.SetNamedSecurityInfoW(str(path), 1, flags, None, None, dacl, None)
                if error:
                    raise ctypes.WinError(error)
            elif not self.api.SetFileSecurityW(str(path), flags, buffer):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            if readonly:
                path.chmod(mode)


_windows_permissions = None


def windows_permissions() -> WindowsPermissions:
    global _windows_permissions
    if _windows_permissions is None:
        _windows_permissions = WindowsPermissions()
    return _windows_permissions


def permission_signature(path: Path) -> tuple:
    metadata = path.lstat()
    if os.name == "posix":
        return (stat.S_IMODE(metadata.st_mode), metadata.st_uid, metadata.st_gid)
    if os.name == "nt" and not is_link(path):
        descriptor = bytearray(windows_permissions().read(path))
        # Windows may update AUTO_INHERITED bookkeeping when assigning the same ACL.
        # Verify access rules and the protection flag, not that bookkeeping bit.
        control = int.from_bytes(descriptor[2:4], "little") & ~0x0500
        descriptor[2:4] = control.to_bytes(2, "little")
        return (bytes(descriptor),)
    return ()


def tree_signature(root: Path) -> dict[str, tuple]:
    result = {".": ("directory", *permission_signature(root))}
    for base, directories, files in os.walk(root, followlinks=False):
        for name in directories + files:
            path = Path(base) / name
            relative = path.relative_to(root).as_posix()
            permissions = permission_signature(path)
            if is_link(path):
                # Portable symlinks are copied as links, never dereferenced.
                if not path.is_symlink():
                    raise UpdateError("Backup contains an unsupported reparse point")
                result[relative] = ("link", os.readlink(path), *permissions)
            elif path.is_file():
                digest = hashlib.sha256()
                with path.open("rb") as stream:
                    while chunk := stream.read(1024 * 1024):
                        digest.update(chunk)
                result[relative] = ("file", digest.hexdigest(), *permissions)
            elif path.is_dir():
                result[relative] = ("directory", *permissions)
            else:
                raise UpdateError("Backup contains a special file")
    return result


def copy_verified(source: Path, destination: Path) -> None:
    before = tree_signature(source)
    shutil.copytree(source, destination, symlinks=True)
    # copy2 omits POSIX owner/group and Windows DACLs. Both matter for service access.
    paths = [source]
    for base, directories, files in os.walk(source, followlinks=False):
        paths.extend(Path(base) / name for name in directories + files)
    for path in paths:
        target = destination / path.relative_to(source)
        metadata = path.lstat()
        copied = target.lstat()
        if os.name == "posix":
            if (copied.st_uid, copied.st_gid) != (metadata.st_uid, metadata.st_gid):
                os.chown(target, metadata.st_uid, metadata.st_gid, follow_symlinks=False)
        elif os.name == "nt" and not is_link(path):
            windows_permissions().write(target, windows_permissions().read(path))
    if tree_signature(destination) != before or tree_signature(source) != before:
        raise UpdateError("Backup verification failed: source changed or copy is incomplete")


def create_backup(root: Path) -> Path:
    backup = root.with_name(root.name + ".backup")
    if os.path.lexists(backup):
        real_path(backup, directory=True)
    staging = root.with_name(root.name + ".backup-new-" + uuid.uuid4().hex)
    previous = root.with_name(root.name + ".backup-old-" + uuid.uuid4().hex)
    try:
        copy_verified(root, staging)
        if backup.exists():
            backup.rename(previous)
        try:
            staging.rename(backup)
        except OSError:
            if previous.exists():
                previous.rename(backup)
            raise
        if previous.exists():
            checked_remove(previous, root.parent)
    finally:
        if staging.exists():
            checked_remove(staging, root.parent)
    return backup


def validate_destinations(root: Path) -> None:
    for name in DIRECTORIES | FILES | {".venv"}:
        target = root / name
        if os.path.lexists(target):
            real_path(target, directory=name in DIRECTORIES or name == ".venv")
            if target.is_dir() and name != ".venv":
                for base, directories, files in os.walk(target, followlinks=False):
                    if any(is_link(Path(base) / child) for child in directories + files):
                        raise UpdateError("Application source tree contains a link")


def apply_access_policy(path: Path, previous: os.stat_result, *, posix: bool | None = None,
                        windows_acl: bytes | None = None) -> None:
    """Keep the installation's service UID/GID and read/traverse policy on POSIX."""
    if posix is None:
        posix = os.name == "posix"
    if not posix:
        if windows_acl is not None:
            windows_permissions().write(path, windows_acl, propagate=True)
        return
    access = stat.S_IMODE(previous.st_mode) & 0o055
    paths = [path]
    if path.is_dir():
        paths.extend(path.rglob("*"))
    for target in paths:
        metadata = target.lstat()
        if is_link(target):
            continue
        os.chown(target, previous.st_uid, previous.st_gid)
        mode = stat.S_IMODE(metadata.st_mode) & 0o700
        mode |= access if target.is_dir() else access & 0o044
        if not target.is_dir() and metadata.st_mode & 0o111:
            mode |= access & 0o011
        target.chmod(mode)


def apply_zip(root: Path, release: Path) -> None:
    fallback = (root / "hookbox").stat()
    policies = {name: (root / name).stat() if (root / name).exists() else fallback for name in DIRECTORIES | FILES}
    acls = {name: windows_permissions().read(root / name)
            for name in DIRECTORIES | FILES if os.name == "nt" and (root / name).exists()}
    for name in DIRECTORIES:
        # A release owns these directories; obsolete code must not survive an update.
        checked_remove(root / name, root)
        if (release / name).exists():
            shutil.copytree(release / name, root / name)
            apply_access_policy(root / name, policies[name], windows_acl=acls.get(name))
    for name in FILES:
        if (release / name).exists():
            shutil.copy2(release / name, root / name)
            apply_access_policy(root / name, policies[name], windows_acl=acls.get(name))


def setup(root: Path) -> None:
    previous = (root / ".venv").stat() if (root / ".venv").exists() else (root / "hookbox").stat()
    acl = windows_permissions().read(root / ".venv") if os.name == "nt" and (root / ".venv").exists() else None
    checked_remove(root / ".venv", root)
    environment = dict(os.environ)
    environment["HOOKBOX_PYTHON"] = sys.executable
    environment.pop("PYTHONHOME", None)
    environment.pop("PYTHONPATH", None)
    if os.name == "nt":
        # cmd receives a fixed relative command; the installation path is only cwd.
        command = [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/c", "scripts\\setup-windows.bat"]
    else:
        command = ["sh", str(root / "scripts" / "setup-linux.sh")]
    result = subprocess.run(command, cwd=root, env=environment, check=False)
    if (root / ".venv").exists():
        apply_access_policy(root / ".venv", previous, windows_acl=acl)
    if result.returncode:
        raise UpdateError(f"Environment/configuration setup failed with exit code {result.returncode}")


def check_restored_config(root: Path) -> None:
    interpreter = root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    run([str(interpreter), str(root / "main.py"), "--config", str(root / "config.yaml"), "--check-config"], cwd=root, capture=False)


class Service:
    def __init__(self, name: str):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.@-]*", name):
            raise UpdateError("Invalid service name")
        self.name = name
        self.windows = os.name == "nt"

    def active(self) -> bool:
        if self.windows:
            # Numeric ServiceController status is stable across Windows display languages.
            output = run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                          f"$ErrorActionPreference='Stop'; [int](Get-Service -Name '{self.name}').Status"])
            if output not in {"1", "4"}:
                raise UpdateError("Cannot determine Windows service state")
            return output == "4"
        state = run(["systemctl", "show", "--property=LoadState", "--value", self.name])
        if state != "loaded":
            raise UpdateError("Requested systemd service is not installed")
        state = run(["systemctl", "show", "--property=ActiveState", "--value", self.name])
        if state not in {"active", "inactive", "failed"}:
            raise UpdateError("Service is transitioning; retry when it is running or stopped")
        return state == "active"

    def change(self, action: str) -> None:
        command = ["sc.exe", action, self.name] if self.windows else ["systemctl", action, self.name]
        run(command)
        deadline = time.monotonic() + 60
        desired = action == "start"
        while time.monotonic() < deadline:
            try:
                if self.active() == desired:
                    if desired:
                        time.sleep(1)
                        if not self.active():
                            raise UpdateError("Service exited immediately after starting")
                    return
            except UpdateError:
                pass
            time.sleep(0.25)
        raise UpdateError(f"Service did not {'start' if desired else 'stop'} within 60 seconds")


def restore(root: Path, backup: Path) -> Path:
    real_path(backup, directory=True)
    validate_project(backup)
    staging = root.with_name(root.name + ".restore-new-" + uuid.uuid4().hex)
    discarded = root.with_name(root.name + ".restore-discard-" + uuid.uuid4().hex)
    try:
        copy_verified(backup, staging)
        root.rename(discarded)
        try:
            staging.rename(root)
        except OSError:
            discarded.rename(root)
            raise
    finally:
        if staging.exists():
            checked_remove(staging, root.parent)
    return discarded


def update(root: Path, *, archive: Path | None = None, git: bool = False,
           restoring: bool = False, service: Service | None = None) -> None:
    root = validate_root(root, project_required=not restoring)
    backup = root.with_name(root.name + ".backup")
    with update_lock(root), tempfile.TemporaryDirectory(prefix="hookbox-update-") as temporary:
        staging = Path(temporary)
        if not restoring:
            validate_destinations(root)
        if restoring:
            real_path(backup, directory=True)
            validate_project(backup)
            # Read the full snapshot before stopping a service.
            tree_signature(backup)
        elif git:
            release, target = prepare_git(root, staging)
        elif archive is not None:
            release = prepare_zip(archive, staging)
        else:
            raise UpdateError("Select exactly one update source")
        was_active = service.active() if service else False
        if service is None:
            print("Service management is disabled. All Hookbox processes must already be stopped.")
        if service and was_active:
            service.change("stop")
        try:
            if restoring:
                discarded = restore(root, backup)
                print(f"Previous installation retained at: {discarded}")
                check_restored_config(root)
            else:
                create_backup(root)
                print(f"Verified backup: {backup}")
                if git:
                    fallback = (root / "hookbox").stat()
                    policies = {name: (root / name).stat() if (root / name).exists() else fallback
                                for name in DIRECTORIES | FILES}
                    git_output(root, "merge", "--ff-only", target)
                    for name, policy in policies.items():
                        if (root / name).exists():
                            apply_access_policy(root / name, policy)
                else:
                    apply_zip(root, release)
                setup(root)
            if service and was_active:
                service.change("start")
        except (OSError, UpdateError) as error:
            if service and was_active:
                # A failed restart may have briefly launched a process; leave it stopped.
                try:
                    service.change("stop")
                except UpdateError:
                    print("Could not confirm service stop; check its status manually.", file=sys.stderr)
            raise UpdateError(f"{error}. No automatic restore was performed. Backup: {backup}") from None
    print("Hookbox update completed. Configuration and local data were preserved." if not restoring else "Hookbox backup restored.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--git", action="store_true", help="Fast-forward the configured upstream branch")
    mode.add_argument("--zip", type=Path, help="Install a trusted local source ZIP")
    mode.add_argument("--restore", action="store_true", help="Restore the full sibling .backup explicitly")
    parser.add_argument("--project-dir", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--service", help="Manage this existing systemd/Windows service during update")
    args = parser.parse_args(argv)
    try:
        if sys.version_info < (3, 11) or sys.prefix != sys.base_prefix:
            raise UpdateError("Run the updater with base Python 3.11+, outside the application's .venv")
        root = args.project_dir.absolute()
        archive = args.zip.absolute() if args.zip else None
        # Windows cannot rename the directory containing the updater's current working directory.
        os.chdir(root.parent)
        update(root, archive=archive, git=args.git, restoring=args.restore,
               service=Service(args.service) if args.service else None)
    except (OSError, UpdateError, zipfile.BadZipFile) as error:
        print(f"Update failed: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
