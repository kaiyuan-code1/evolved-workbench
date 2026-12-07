"""Materialize a candidate and commit evidence from an isolated test process."""

from base64 import b64decode
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from importlib import machinery, metadata
import json
import os
from pathlib import Path, PurePosixPath
import platform
import subprocess
import sys
import sysconfig
import tempfile
from types import ModuleType

# The isolated process runs a copy of this file without importing our package.
if __name__ != "__main__":
    from . import gitops


LIMIT = 2 * 1024 * 1024
RETURN_STAGES = (None, "requirements", "design", "implementation", "environment")


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _unique_object(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("Duplicate JSON field")
    return value


def _decode(raw):
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    _json(value)  # Reject non-finite numbers and unpaired surrogates.
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    return value


def _digest(raw):
    return sha256(raw).hexdigest()


def _file_digest(path):
    with path.open("rb") as stream:
        digest = sha256()
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
        return digest.hexdigest()


def _read(path):
    with path.open("rb") as stream:
        raw = stream.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError(f"Evidence exceeds 2 MiB: {path}")
    return raw


def _relative(value):
    if (not isinstance(value, str) or any(char in value for char in "\\:\0")
            or any(part.casefold() in ("", ".", "..", ".git")
                   or (os.name == "nt" and part.endswith((" ", "."))) for part in value.split("/"))):
        raise ValueError(f"Invalid checkout-relative path: {value!r}")
    return PurePosixPath(value)


def _inside(root, path):
    path = path.resolve(strict=True)
    if not path.is_relative_to(root):
        raise ValueError(f"Path {path} escapes {root}")
    return path


def _oracle_files(checkout, oracle, ctx):
    entry = _relative(ctx["entry"])
    files = {}
    for original in ctx["oracles"]:
        relative = _relative(original["path"])
        if not relative.is_relative_to(entry.parent):
            raise ValueError(f"Oracle helper lies outside the entry directory: {relative}")
        target = oracle / relative.relative_to(entry.parent)
        if target in files:
            raise ValueError(f"Duplicate oracle path: {relative}")
        tracked = gitops.git(checkout, "--literal-pathspecs", "ls-tree", "-z", "HEAD", "--",
                             relative.as_posix(), isolated=True)
        if not tracked.startswith(("100644 blob ", "100755 blob ")):
            raise ValueError(f"Candidate does not track a regular oracle file: {relative}")
        source = _inside(checkout, checkout / relative)
        raw = _read(source)
        if _digest(raw) != original["sha256"]:
            raise ValueError(f"Candidate oracle differs from its frozen bytes: {relative}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
        files[target] = original["sha256"]
    if oracle / entry.name not in files:
        raise ValueError(f"Case entry is absent from the frozen oracles: {entry}")
    return files


def _environment(ctx):
    declared = ctx["environment"]
    executable = Path(sys.executable).resolve(strict=True)
    actual = {
        "platform": sys.platform,
        "platform_detail": platform.platform(),
        "python": platform.python_version(),
        "executable": str(executable),
        "executable_sha256": _file_digest(executable),
        "purelib": str(Path(sysconfig.get_path("purelib")).resolve()),
    }
    for key in ("platform", "python"):
        if declared.get(key) != actual[key]:
            raise ValueError(f"Expected {key} {declared.get(key)!r}, got {actual[key]!r}")
    return actual


def _tool_files(root, module, distribution, version):
    if not isinstance(distribution, str) or not distribution or not isinstance(version, str) or not version:
        raise ValueError(f"Tool {module} requires a distribution and exact version")
    found = list(metadata.MetadataPathFinder.find_distributions(
        metadata.DistributionFinder.Context(name=distribution, path=[str(root)])))
    if len(found) != 1 or found[0].version != version:
        raise ValueError(f"Tool {module} requires {distribution} {version} in {root}")
    package = found[0]
    files = {Path(package.locate_file(file)).resolve() for file in package.files or ()
             if file.parts and file.parts[0].split(".", 1)[0] == module}
    if not files or any(not file.is_relative_to(root) for file in files):
        raise ValueError(f"Cannot verify the installed files of tool {module} in {root}")
    return files


def _bindings(declared, checkout, oracle, entry, files, purelib):
    bindings = {}
    suffixes = sorted(machinery.all_suffixes(), key=len, reverse=True)
    for file in files:
        suffix = next((suffix for suffix in suffixes if file.name.endswith(suffix)), None)
        if file != entry and suffix:
            relative = file.relative_to(oracle)
            name = relative.parts[0] if len(relative.parts) > 1 else file.name.removesuffix(suffix)
            if name.isidentifier():
                bindings[name] = {"kind": "oracle", "root": str(oracle)}
    products = declared.get("product_imports", {})
    tools = declared.get("tools", {})
    names = [*bindings, *products, *tools]
    if (len(set(names)) != len(names) or any(not name.isidentifier() for name in names)
            or set(names) & (sys.stdlib_module_names | {"__main__"})):
        raise ValueError("Oracle, product and tool imports must have distinct, non-standard-library names")
    for name, path in products.items():
        root = checkout if path == "." else _inside(checkout, checkout / _relative(path))
        if not root.is_dir():
            raise ValueError(f"Product import root is not a directory: {path}")
        bindings[name] = {"kind": "product", "root": str(root)}
    for name, tool in tools.items():
        distribution, version = tool["distribution"], tool["version"]
        _tool_files(purelib, name, distribution, version)
        bindings[name] = {"kind": "tool", "root": str(purelib), "distribution": distribution, "version": version}
    return bindings


def prepare(job: Path, ctx: dict) -> dict:
    """Fetch and verify the candidate without running the test."""
    actual = _environment(ctx)
    repo = Path(ctx["repo"]).resolve(strict=True)
    sha = gitops.commit(repo, ctx["sha"])
    job = job.resolve()
    job.mkdir(parents=True)
    checkout = job / "checkout"
    checkout.mkdir()
    object_format = "sha1" if len(sha) == 40 else "sha256"
    gitops.git(checkout, "init", "--quiet", "--template=", f"--object-format={object_format}", isolated=True)
    gitops.git(checkout, "config", "core.autocrlf", "false", isolated=True)
    gitops.git(checkout, "config", "core.longpaths", "true", isolated=True)
    gitops.git(checkout, "fetch", "--no-tags", "--no-recurse-submodules", "--no-auto-maintenance",
               "--", repo.as_posix(), sha, isolated=True)
    gitops.git(checkout, "checkout", "--detach", "--quiet", sha, isolated=True)
    _check_checkout(checkout, ctx)
    oracle = job / "oracle"
    files = _oracle_files(checkout, oracle, ctx)
    entry = oracle / _relative(ctx["entry"]).name
    profile = {
        "context_sha256": _digest(_json(ctx)), "sha": sha,
        "cwd": str(checkout), "script_argv": [str(entry), *ctx["args"]], "environment": actual,
        "files": {str(path): digest for path, digest in files.items()},
        "imports": _bindings(ctx["environment"], checkout, oracle, entry, files, Path(actual["purelib"])),
    }
    wrapper = _read(Path(__file__))
    profile_bytes = _json(profile)
    if len(profile_bytes) > LIMIT:
        raise ValueError("Prepared invocation exceeds 2 MiB")
    (job / "bootstrap.py").write_bytes(wrapper)
    (job / "profile.json").write_bytes(profile_bytes)
    return {"profile": profile, "wrapper_sha256": _digest(wrapper)}


def _check_checkout(checkout, ctx):
    snapshot = gitops.snapshot(checkout, isolated=True)
    if snapshot["head"] != ctx["sha"] or snapshot["branch"] is not None or snapshot["dirty"]:
        raise ValueError(f"Detached candidate checkout differs from clean {ctx['sha']}")
    return snapshot["head"]


def _stdlib_paths():
    roots = {Path(sysconfig.get_path(key)).resolve() for key in ("stdlib", "platstdlib")}
    for path in (sysconfig.get_config_var("DESTSHARED"), Path(sys.base_exec_prefix) / "DLLs"):
        if path:
            roots.add(Path(path).resolve())
    zip_name = f"python{sys.version_info.major}{sys.version_info.minor}.zip"
    roots.update((Path(sys.base_prefix) / part / zip_name).resolve() for part in ("", sys.platlibdir))
    return [path for path in sys.path if path and Path(path).resolve() in roots]


class _ExplicitImports:
    def __init__(self, profile, observed):
        self.bindings = profile["imports"]
        self.oracles = {Path(path): digest for path, digest in profile["files"].items()}
        self.observed = observed
        self.tools = {name: _tool_files(Path(binding["root"]), name, binding["distribution"], binding["version"])
                      for name, binding in self.bindings.items() if binding["kind"] == "tool"}

    def find_spec(self, fullname, path=None, target=None):
        name = fullname.split(".", 1)[0]
        if name in sys.stdlib_module_names:
            return None
        if name not in self.bindings:
            raise ModuleNotFoundError(f"Import {fullname!r} is outside the declared profile", name=fullname)
        binding = self.bindings[name]
        kind, root = binding["kind"], Path(binding["root"])
        search = [str(root)] if path is None else [str(_inside(root, Path(location))) for location in path]
        spec = machinery.PathFinder.find_spec(fullname, search, target)
        if spec is None:
            raise ModuleNotFoundError(f"Declared {kind} import {fullname!r} is missing in {root}", name=fullname)
        origin = _inside(root, Path(spec.origin)) if spec.origin is not None else None
        locations = [_inside(root, Path(location)) for location in spec.submodule_search_locations or ()]
        allowed = self.oracles if kind == "oracle" else self.tools.get(name)
        if allowed is not None:
            if origin is not None and origin not in allowed:
                raise ImportError(f"Undeclared {kind} import origin: {origin}")
            if any(not any(file.is_relative_to(location) for file in allowed) for location in locations):
                raise ImportError(f"Undeclared {kind} package location: {fullname}")
        if kind == "oracle" and origin is not None:
            digest = self.oracles[origin]
            if isinstance(spec.loader, machinery.SourceFileLoader):
                spec.loader = _FrozenSource(fullname, str(origin), digest)
            elif _digest(_read(origin)) != digest:
                raise ImportError(f"Frozen oracle import changed: {origin}")
        self.observed[fullname] = {"kind": kind, "origin": str(origin) if origin is not None else None,
                                   "locations": [str(location) for location in locations]}
        return spec


class _FrozenSource(machinery.SourceFileLoader):
    def __init__(self, fullname, path, digest):
        super().__init__(fullname, path)
        self.digest = digest

    def get_code(self, fullname):
        source = _read(Path(self.path))
        if _digest(source) != self.digest:
            raise ImportError(f"Frozen oracle import changed: {self.path}")
        return self.source_to_code(source, self.path)


class _OracleOutput:
    """Track verdict bytes emitted directly by frozen oracle source."""

    def __init__(self, stream, files):
        self.stream = stream
        self.files = files
        self.digest = sha256()
        self.buffer = _OracleBinaryOutput(stream.buffer, self)

    def _track(self, caller, raw):
        # json.dump delegates writes to the stream from the stdlib module.
        # Attribute those writes to its immediate caller, not every outer frame.
        serializer = json.dump.__code__.co_filename
        while caller is not None and caller.f_code.co_filename == serializer:
            caller = caller.f_back
        if caller is not None and caller.f_code.co_filename in self.files:
            self.digest.update(raw)

    def write(self, value):
        count = self.stream.write(value)
        self._track(sys._getframe(1), value[:count].encode("utf-8"))
        return count

    def __getattr__(self, name):
        return getattr(self.stream, name)


class _OracleBinaryOutput:
    def __init__(self, stream, output):
        self.stream = stream
        self.output = output

    def write(self, value):
        count = self.stream.write(value)
        self.output._track(sys._getframe(1), memoryview(value)[:count])
        return count

    def __getattr__(self, name):
        return getattr(self.stream, name)


def _oracle_exit(error, files):
    trace = error.__traceback__.tb_next
    if trace is None:
        return False
    while trace is not None:
        if trace.tb_frame.f_code.co_filename not in files:
            return False
        trace = trace.tb_next
    return True


def _run_oracle(profile_path):
    profile = _decode(_read(profile_path))
    sys.argv[:] = profile["script_argv"]
    executable = Path(sys.executable).resolve(strict=True)
    runtime = {
        "cwd": str(Path.cwd().resolve()), "argv": sys.orig_argv, "script_argv_sha256": _digest(_json(sys.argv)),
        "platform": sys.platform, "python": platform.python_version(), "executable": str(executable),
        "executable_sha256": _file_digest(executable), "site_loaded": "site" in sys.modules,
        "isolated": bool(sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode),
        "stdlib_paths": _stdlib_paths(), "imports": {}, "oracle_started": False,
        "oracle_completed": False, "oracle_stdout_sha256": None,
    }
    output = None
    try:
        if not _runtime_matches(profile, sys.orig_argv, runtime):
            raise ValueError("Isolated process does not match its declared interpreter or working directory")
        sys.path[:] = runtime["stdlib_paths"]
        finder = _ExplicitImports(profile, runtime["imports"])
        sys.meta_path[:] = [machinery.BuiltinImporter, machinery.FrozenImporter, finder, machinery.PathFinder]
        script = sys.argv[0]
        source = _read(Path(script))
        if _digest(source) != profile["files"][script]:
            raise ValueError(f"Frozen oracle entry changed: {script}")
        code = compile(source, script, "exec")
        main = ModuleType("__main__")
        main.__file__ = script
        sys.modules["__main__"] = main
        sys.stdout.reconfigure(encoding="utf-8", newline="\n")
        output = _OracleOutput(sys.stdout, profile["files"])
        sys.stdout = output
        runtime["oracle_started"] = True
        try:
            exec(code, main.__dict__)
        except SystemExit as error:
            runtime["oracle_completed"] = _oracle_exit(error, profile["files"])
            raise
        else:
            runtime["oracle_completed"] = True
    finally:
        if output is not None:
            output.flush()
            runtime["oracle_stdout_sha256"] = output.digest.hexdigest()
        profile_path.with_name("runtime.json").write_bytes(_json(runtime))


def _runtime_matches(profile, argv, runtime):
    if runtime is None:
        return False
    actual = profile["environment"]
    return (runtime["cwd"] == profile["cwd"] and runtime["argv"] == argv
            and runtime["script_argv_sha256"] == _digest(_json(profile["script_argv"]))
            and runtime["site_loaded"] is False and runtime["isolated"] is True
            and all(runtime[key] == actual[key] for key in ("platform", "python", "executable", "executable_sha256")))


def _drain(stream):
    retained = bytearray()
    overflow = False
    while chunk := stream.read(65536):
        remaining = LIMIT - len(retained)
        retained.extend(chunk[:remaining])
        overflow |= len(chunk) > remaining
    return bytes(retained), overflow


def _observation(stdout, case):
    try:
        result = _decode(stdout)
    except (ValueError, RecursionError):
        return None
    if not isinstance(result, dict):
        return None
    observed, destination, assessment = result.get("observed"), result.get("return_to"), result.get("assessment")
    if (result.get("case") != case or type(result.get("passed")) is not bool
            or observed in (None, [], {}) or (isinstance(observed, str) and not observed.strip())
            or destination not in RETURN_STAGES or (result["passed"] and destination is not None)
            or assessment not in (None, "blocked")
            or (assessment == "blocked" and (result["passed"] or destination != "environment"))):
        return None
    return result


def observed_screenshot(evidence, stdout, case):
    if not evidence["assertion_executed"]:
        return None
    result = _observation(stdout, case)
    if result is None or result["passed"] is not evidence["passed"]:
        return None
    encoded = result.get("screenshot")
    if not isinstance(encoded, str):
        return None
    try:
        return b64decode(encoded, validate=True)
    except ValueError:
        return None


def _judgment(receipt, stdout):
    if receipt["execution_error"] is not None:
        return False, "environment", receipt["execution_error"], False
    if receipt["stdout_overflow"] or receipt["stderr_overflow"]:
        return False, "environment", "Case output exceeded 2 MiB per stream", False
    ctx = receipt["context"]
    if receipt["head_before"] != ctx["sha"] or receipt["head_after"] != ctx["sha"] or receipt["tracked_dirty_after"] is not False:
        return False, "environment", "Candidate HEAD or tracked files drifted during execution", False
    runtime = receipt["runtime"]
    if not runtime or runtime["oracle_started"] is not True:
        return False, "environment", "Missing evidence of execution in the declared Python environment", False
    if runtime.get("oracle_completed") is not True or runtime.get("oracle_stdout_sha256") != _digest(stdout):
        return False, "environment", "Frozen oracle did not complete and emit the verdict", False
    result = _observation(stdout, ctx["case_id"])
    if result is None:
        return False, "environment", "Case stdout did not report the expected case, boolean verdict and observation", False
    if result.get("assessment") == "blocked":
        return False, "environment", "Case reported an unavailable test precondition", False
    if not result["passed"]:
        destination = result.get("return_to")
        if destination is None and ctx.get("delivery") == "configured":
            return False, "environment", "Configured case failure omitted its return stage", False
        return False, destination, "Case reported an assertion failure", True
    if receipt["returncode"] != 0:
        return False, "environment", f"Case process exited with status {receipt['returncode']}", True
    return True, None, "Case passed", True


def _atomic_write(path, raw):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(stream.name, path)


def _save(job, receipt, stdout, stderr):
    producer = job / "producer.json"
    if producer.exists():
        raise ValueError(f"Check already has committed producer evidence: {job}")
    passed, return_to, reason, asserted = _judgment(receipt, stdout)
    receipt.update(passed=passed, return_to=return_to, reason=reason, assertion_executed=asserted,
                   stdout_sha256=_digest(stdout), stderr_sha256=_digest(stderr))
    raw = _json(receipt)
    if len(raw) > LIMIT:
        raise ValueError("Producer evidence exceeds 2 MiB")
    _atomic_write(job / "stdout.bin", stdout)
    _atomic_write(job / "stderr.bin", stderr)
    _atomic_write(producer, raw)


def _context_refs(ctx):
    return {key: value for key, value in ctx.items() if key not in ("args", "environment")}


def _receipt(ctx, fingerprint, phase):
    return {
        "schema": 1, "fingerprint": fingerprint, "context": _context_refs(ctx), "phase": phase,
        "context_sha256": _digest(_json(ctx)),
        "environment": {"declared": ctx["environment"], "actual": None},
        "cwd": None, "argv": None, "script_argv_sha256": None, "pid": None, "returncode": None,
        "head_before": None, "head_after": None, "tracked_dirty_after": None,
        "runtime": None, "runtime_sha256": None, "profile_sha256": None, "wrapper_sha256": None,
        "execution_error": None, "stdout_overflow": False, "stderr_overflow": False,
    }


def save_failure(job: Path, ctx: dict, fingerprint: str, message: str) -> None:
    job.mkdir(parents=True, exist_ok=True)
    receipt = _receipt(ctx, fingerprint, "setup")
    receipt["execution_error"] = message
    _save(job, receipt, b"", b"")


def _argv(job, actual):
    return [actual["executable"], "-I", "-S", "-B", str(job / "bootstrap.py"), str(job / "profile.json")]


def execute(job: Path, ctx: dict, prepared: dict, fingerprint: str) -> None:
    """Run once after the caller durably grants launch authorization."""
    job = job.resolve(strict=True)
    if (job / "producer.json").exists() or (job / "runtime.json").exists():
        raise ValueError(f"Check already has execution evidence: {job}")
    profile = prepared["profile"]
    profile_bytes = _json(profile)
    actual = profile["environment"]
    receipt = _receipt(ctx, fingerprint, "execution")
    receipt["environment"]["actual"] = actual
    receipt.update(profile_sha256=_digest(profile_bytes), wrapper_sha256=prepared["wrapper_sha256"])
    cwd, argv = profile["cwd"], _argv(job, actual)
    stdout = stderr = b""
    try:
        if (_read(job / "profile.json") != profile_bytes
                or profile["context_sha256"] != _digest(_json(ctx)) or profile["sha"] != ctx["sha"]
                or _digest(_read(job / "bootstrap.py")) != receipt["wrapper_sha256"]
                or _file_digest(Path(argv[0])) != actual["executable_sha256"]):
            raise ValueError("Prepared invocation changed before launch")
        for path, digest in profile["files"].items():
            if _digest(_read(Path(path))) != digest:
                raise ValueError(f"Prepared oracle changed before launch: {path}")
        receipt["head_before"] = _check_checkout(Path(cwd), ctx)
        env = {key: value for key, value in os.environ.items() if not key.upper().startswith("PYTHON")}
        with subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            receipt.update(cwd=cwd, argv=argv, script_argv_sha256=_digest(_json(profile["script_argv"])),
                           pid=process.pid)
            with ThreadPoolExecutor(max_workers=2) as executor:
                out = executor.submit(_drain, process.stdout)
                err = executor.submit(_drain, process.stderr)
                stdout, receipt["stdout_overflow"] = out.result()
                stderr, receipt["stderr_overflow"] = err.result()
            receipt["returncode"] = process.wait()
        receipt["head_after"] = gitops.git(cwd, "rev-parse", "--verify", "HEAD", isolated=True).strip()
        receipt["tracked_dirty_after"] = bool(gitops.git(
            cwd, "status", "--porcelain=v1", "--untracked-files=no", "--ignore-submodules=none", isolated=True))
        runtime_path = job / "runtime.json"
        if runtime_path.is_file():
            raw = _read(runtime_path)
            runtime = _decode(raw)
            if not _runtime_matches(profile, argv, runtime):
                raise ValueError("Test process runtime differs from the prepared environment or invocation")
            receipt.update(runtime=runtime, runtime_sha256=_digest(raw))
    except (KeyError, OSError, ValueError) as error:
        receipt["execution_error"] = str(error)
    _save(job, receipt, stdout, stderr)


def _validate_execution(job, ctx, receipt):
    actual = receipt["environment"]["actual"]
    if not all(actual[key] == ctx["environment"][key] for key in ("platform", "python")):
        raise ValueError("Producer interpreter does not match the declared environment")
    if receipt["pid"] is None:
        if not receipt["execution_error"] or any(receipt[key] is not None for key in
                                                  ("cwd", "argv", "script_argv_sha256", "returncode", "runtime")):
            raise ValueError("Invalid producer evidence for a process that did not start")
        return
    expected_script = [str(job / "oracle" / _relative(ctx["entry"]).name), *ctx["args"]]
    if (receipt["cwd"] != str(job / "checkout") or receipt["argv"] != _argv(job, actual)
            or receipt["script_argv_sha256"] != _digest(_json(expected_script))
            or receipt["head_before"] != ctx["sha"]
            or type(receipt["pid"]) is not int or type(receipt["returncode"]) is not int):
        raise ValueError("Producer process invocation or starting SHA is inconsistent")
    for filename, key in (("profile.json", "profile_sha256"), ("bootstrap.py", "wrapper_sha256")):
        if _digest(_read(job / filename)) != receipt[key]:
            raise ValueError(f"Producer digest differs for {filename}")
    profile = _decode(_read(job / "profile.json"))
    entry_dir = _relative(ctx["entry"]).parent
    files = {str(job / "oracle" / _relative(file["path"]).relative_to(entry_dir)): file["sha256"]
             for file in ctx["oracles"]}
    if (profile["context_sha256"] != _digest(_json(ctx)) or profile["sha"] != ctx["sha"]
            or profile["environment"] != actual or profile["cwd"] != receipt["cwd"]
            or profile["script_argv"] != expected_script or profile["files"] != files):
        raise ValueError("Producer invocation does not match the frozen context")
    if receipt["runtime"] is not None:
        raw = _read(job / "runtime.json")
        if (_digest(raw) != receipt["runtime_sha256"] or _json(_decode(raw)) != _json(receipt["runtime"])
                or not _runtime_matches(profile, receipt["argv"], receipt["runtime"])):
            raise ValueError("Producer runtime evidence is inconsistent")


def load(job: Path, ctx: dict, fingerprint: str) -> tuple[dict, bytes, bytes]:
    """Return the original producer evidence only if its binding and logs verify."""
    try:
        job = job.resolve(strict=True)
        receipt = _decode(_read(job / "producer.json"))
        stdout = _read(job / "stdout.bin")
        stderr = _read(job / "stderr.bin")
        if (receipt["schema"] != 1 or receipt["fingerprint"] != fingerprint
                or _json(receipt["context"]) != _json(_context_refs(ctx))
                or receipt["context_sha256"] != _digest(_json(ctx))
                or _json(receipt["environment"]["declared"]) != _json(ctx["environment"])):
            raise ValueError("Producer context or request fingerprint differs")
        if _digest(stdout) != receipt["stdout_sha256"] or _digest(stderr) != receipt["stderr_sha256"]:
            raise ValueError("Producer log digests differ")
        for name, raw in (("stdout", stdout), ("stderr", stderr)):
            overflow = receipt[f"{name}_overflow"]
            if type(overflow) is not bool or (overflow and len(raw) != LIMIT):
                raise ValueError(f"Invalid producer {name} capture size")
        if receipt["phase"] == "setup":
            expected = _receipt(ctx, fingerprint, "setup")
            expected["execution_error"] = receipt["execution_error"]
            if (not receipt["execution_error"] or stdout or stderr
                    or any(receipt[key] != value for key, value in expected.items())):
                raise ValueError("Setup failure has inconsistent execution evidence")
        elif receipt["phase"] == "execution":
            _validate_execution(job, ctx, receipt)
        else:
            raise ValueError("Unknown producer phase")
        outcome = _judgment(receipt, stdout)
        keys = ("passed", "return_to", "reason", "assertion_executed")
        if _json([receipt[key] for key in keys]) != _json(outcome):
            raise ValueError("Producer verdict differs from its execution evidence")
    except (KeyError, TypeError, OSError, ValueError, RecursionError) as error:
        raise ValueError(f"Incomplete or inconsistent producer evidence: {error}") from error
    return receipt, stdout, stderr


if __name__ == "__main__":
    _run_oracle(Path(sys.argv[1]))
