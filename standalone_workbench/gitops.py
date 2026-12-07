"""Read Git identities and inspect explicitly selected working trees."""

import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess


def _run(repo, *args, isolated=False):
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_REPLACE_OBJECTS="1", GIT_NO_LAZY_FETCH="1")
    if isolated:
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_ATTR_NOSYSTEM="1")
    return subprocess.run(
        ["git", "-C", os.fspath(repo), "-c", "core.fsmonitor=false", *args],
        env=env, stdin=subprocess.DEVNULL, capture_output=True, check=False,
    )


def _output(result, operation):
    if result.returncode:
        error = result.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(f"Git {operation} failed ({result.returncode}): {error}")
    return result.stdout.decode("utf-8")


def git(repo: str | Path, *args: str, isolated: bool = False) -> str:
    return _output(_run(repo, *args, isolated=isolated), args[0])


def snapshot(repo: str | Path, *, isolated: bool = False) -> dict:
    root = Path(repo).resolve(strict=True)
    top = git(root, "rev-parse", "--show-toplevel", isolated=isolated).rstrip("\r\n")
    if Path(top).resolve(strict=True) != root:
        raise ValueError(f"Expected a Git working tree root: {root}")
    common = git(root, "rev-parse", "--path-format=absolute", "--git-common-dir", isolated=isolated)
    branch = _run(root, "symbolic-ref", "--quiet", "HEAD", isolated=isolated)
    head = _run(root, "rev-parse", "--verify", "--quiet", "HEAD", isolated=isolated)
    return {
        "repo": str(root),
        "git": str(Path(common.rstrip("\r\n")).resolve(strict=True)),
        "head": None if head.returncode == 1 else _output(head, "rev-parse").strip(),
        "branch": None if branch.returncode == 1 else _output(branch, "symbolic-ref").strip().removeprefix("refs/heads/"),
        "dirty": bool(git(root, "status", "--porcelain=v1", "--untracked-files=all",
                          "--ignore-submodules=none", isolated=isolated)),
    }


def commit(repo: str | Path, sha: str) -> str:
    if not isinstance(sha, str) or not re.fullmatch(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})", sha):
        raise ValueError("A full Git commit SHA is required")
    object_format = git(repo, "rev-parse", "--show-object-format").strip()
    if len(sha) != {"sha1": 40, "sha256": 64}.get(object_format):
        raise ValueError(f"Commit SHA length differs from Git object format {object_format}")
    sha = sha.lower()
    if git(repo, "cat-file", "-t", sha).strip() != "commit":
        raise ValueError(f"Git object is not a commit: {sha}")
    return sha


def contains(repo: str | Path, head: str, ancestor: str) -> bool:
    head, ancestor = commit(repo, head), commit(repo, ancestor)
    result = _run(repo, "merge-base", "--is-ancestor", ancestor, head)
    if result.returncode == 1:
        return False
    _output(result, "merge-base")
    return True


def fingerprint(repo: str | Path, approved: list[str]) -> dict:
    """Measure the selected tracked paths and every unignored untracked file."""
    root = Path(repo).resolve(strict=True)
    size_limit = 8 * 1024 * 1024
    total = 0

    def inventory():
        before = snapshot(root)
        staged = git(root, "ls-files", "--stage", "-z").split("\0")[:-1]
        loose = git(root, "ls-files", "--others", "--exclude-standard", "-z").split("\0")[:-1]
        index = {}
        for item in staged:
            entry, name = item.split("\t", 1)
            if not any(name == path or name.startswith(path + "/") for path in approved):
                continue
            mode, oid, stage = entry.split()
            if stage != "0" or mode not in ("100644", "100755") or name in index:
                raise ValueError("Unverifiable Git index entry")
            index[name] = [mode, oid]
        names = sorted(set(index) | set(loose) | {
            name for name in approved if not any(path.startswith(name + "/") for path in index)
            and not (root / name).is_dir()
        })
        if len(names) > 4096 or len({name.casefold() for name in names}) != len(names):
            raise ValueError("Worktree file limit or ambiguous path spelling")
        return before, index, names

    def signature(info):
        return info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns

    def identity(info):
        # Windows reports different ctime meanings for a path and an open handle.
        return signature(info)[:-1]

    def observe(name):
        nonlocal total
        path = root / name
        if not path.parent.resolve().is_relative_to(root):
            raise ValueError("Worktree path escapes its registered root")
        for parent in path.parents:
            if parent == root:
                break
            if parent.is_symlink() or (parent.exists() and getattr(parent.lstat(), 'st_file_attributes', 0) & 1024):
                raise ValueError("Unverifiable worktree parent")
        try:
            start = path.lstat()
        except FileNotFoundError:
            return None, None
        if (not stat.S_ISREG(start.st_mode) or getattr(start, 'st_file_attributes', 0) & 1024
                or start.st_size > size_limit or total + start.st_size > 64 * 1024 * 1024):
            raise ValueError("Unverifiable worktree file or byte limit")
        with path.open("rb") as stream:
            handle = os.fstat(stream.fileno())
            raw = stream.read(size_limit + 1)
            if (len(raw) != start.st_size or identity(handle) != identity(start)
                    or signature(os.fstat(stream.fileno())) != signature(handle)
                    or signature(path.lstat()) != signature(start)):
                raise ValueError("Worktree changed during fingerprinting")
        total += len(raw)
        return [stat.S_IMODE(start.st_mode), hashlib.sha256(raw).hexdigest()], signature(start)

    before, index, names = inventory()
    files, stamps = {}, {}
    for name in names:
        value, stamp = observe(name)
        files[name] = {"index": index.get(name), "worktree": value}
        stamps[name] = stamp
    if (before, index, names) != inventory():
        raise ValueError("Worktree inventory changed during fingerprinting")
    for name, old in stamps.items():
        try:
            fresh = signature((root / name).lstat())
        except FileNotFoundError:
            fresh = None
        if fresh != old:
            raise ValueError("Worktree file changed during fingerprinting")
    return {**before, "files": files}
