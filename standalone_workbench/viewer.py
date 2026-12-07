"""Serve an isolated, read-only browser preview on the IPv4 loopback."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import socket
import sqlite3
from urllib.parse import parse_qsl, urlsplit

from .command import dispatch
from .ac_coverage import read_coverage
from .activity import read_activity

from .proj import Timeline, project_label
from .store import Rejected, Store, ensure, key, sha256, text
from .wire import MAX_REQUEST_BYTES, decode_json, json_text
from .web_assets import ASSETS


PROJECT_ROUTE = re.compile(r"/api/project/([^/]+)(?:/(received|late-documents|document|artifact/([^/]+)))?")
TRACE_FIELDS = ("project", "spec", "ac", "stage", "role", "actor", "task", "at",
                "limit", "after", "versions_after")
TRACE_READS = {
    "/api/trace": ("trace", TRACE_FIELDS),
    "/api/trace/sample-artifact": ("sample_artifact", ("project", "spec", "root_evidence", "sample", "sha256")),
}


def query_fields(query, allowed, max_fields=4):
    pairs = parse_qsl(query, keep_blank_values=True, strict_parsing=True, max_num_fields=max_fields)
    values = dict(pairs)
    ensure(len(values) == len(pairs) and values.keys() <= set(allowed),
           "unsupported or repeated query field")
    return values


def positive(values, name):
    if name not in values:
        return None
    value = values[name]
    ensure(re.fullmatch(r"[1-9][0-9]{0,18}", value), f"{name} must be a positive event ID")
    return int(value)


def read_project_titles(path):
    if path is None:
        return {}
    with path.open("rb") as source:
        titles = decode_json(source.read(MAX_REQUEST_BYTES + 1))
    ensure(isinstance(titles, dict), "project titles must be a JSON object keyed by project ID")
    return {key(project, "project"): text(title, "project title") for project, title in titles.items()}


class PreviewServer(ThreadingHTTPServer):
    allow_reuse_address = False
    request_queue_size = 64

    def __init__(self, directory, port, project_titles=None):
        self.directory = directory
        self.project_titles = read_project_titles(project_titles)
        super().__init__(("127.0.0.1", port), PreviewHandler)

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class PreviewHandler(BaseHTTPRequestHandler):
    server_version = "StandaloneWorkbench"
    sys_version = ""

    def log_message(self, *args):
        pass

    def _send(self, status, content, media, headers=()):
        self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Type", media)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Connection", "close")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; "
                         "style-src 'self'; connect-src 'self'; img-src 'self' data:; "
                         "base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(content)

    def _json(self, status, data, headers=()):
        self._send(status, json_text(data).encode("utf-8"), "application/json; charset=utf-8", headers)

    def _host_allowed(self):
        expected = f"127.0.0.1:{self.server.server_port}"
        if self.headers.get_all("Host") != [expected]:
            self._json(400, {"error": "请使用预览打印的本机地址。"})
            return False
        return True

    def send_error(self, code, message=None, explain=None):
        if code == 501:
            return self._disallowed()
        return super().send_error(code, message, explain)

    def _disallowed(self):
        if self._host_allowed():
            self._json(405, {"error": "页面只读。请通过 CLI 或 MCP 接手。"}, (("Allow", "GET, HEAD"),))

    do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_CONNECT = do_TRACE = _disallowed

    def do_GET(self):
        if not self._host_allowed():
            return
        try:
            target = urlsplit(self.path)
            ensure(not target.scheme and not target.netloc and not target.fragment, "invalid preview path")
            if target.path in ASSETS:
                if target.path == "/":
                    query_fields(target.query, ("project", "spec", "ac", "feature"), 4)
                elif target.path == "/trace":
                    query_fields(target.query, TRACE_FIELDS, len(TRACE_FIELDS))
                else:
                    query_fields(target.query, ())
                name, media = ASSETS[target.path]
                self._send(200, (Path(__file__).with_name("web") / name).read_bytes(), media)
            elif target.path in TRACE_READS:
                self._trace(*TRACE_READS[target.path], target.query)
            elif target.path == "/api/coverage":
                fields = query_fields(target.query, ("project", "spec"), 2)
                ensure(fields.keys() == {"project", "spec"}, "coverage requires a project and a Spec")
                self._json(200, read_coverage(self.server.directory, fields["project"], fields["spec"]))
            elif target.path == "/api/activity":
                fields = query_fields(target.query, ("project", "spec", "since"), 3)
                ensure({"project", "spec"} <= fields.keys(), "activity requires a project and a Spec")
                self._json(200, read_activity(self.server.directory, fields["project"], fields["spec"], fields.get("since")))
            elif target.path == "/api/projects":
                query_fields(target.query, ())
                self._json(200, {"projects": self._projects()})
            elif target.path == "/favicon.ico":
                query_fields(target.query, ())
                self._send(204, b"", "image/x-icon")
            else:
                match = PROJECT_ROUTE.fullmatch(target.path)
                ensure(match is not None, "preview path not found", "reference")
                self._json(200, self._project(match, target.query))
        except Rejected as error:
            self._json(404 if error.code in ("reference", "scope") else 400, {"error": str(error)})
        except ValueError:
            self._json(400, {"error": "读取参数无效。"})
        except ConnectionError:
            pass
        except (sqlite3.Error, OSError):
            self._json(503, {"error": "暂时无法读取工作台记录。"})

    do_HEAD = do_GET

    def _trace(self, action, allowed, query):
        fields = query_fields(query, allowed, len(allowed))
        for name in ("limit", "root_evidence"):
            if name in fields:
                fields[name] = positive(fields, name)
        if "at" in fields and fields["at"].isascii() and fields["at"].isdigit():
            fields["at"] = positive(fields, "at")
        reply = dispatch(self.server.directory, {"action": action, **fields})
        if reply["ok"]:
            self._json(200, reply["data"])
            return
        code = reply["code"]
        if code in ("reference", "scope"):
            status = 404
        elif code in ("unavailable", "source_unavailable", "sample_source_unavailable", "store_unavailable"):
            self._json(503, {"code": code, "error": "暂时无法读取工作台记录。"})
            return
        else:
            status = 400
        self._json(status, {"code": code, "error": reply["message"]})

    def _projects(self):
        directory = self.server.directory
        if not (directory / "workbench.sqlite3").is_file():
            return []
        with Store(directory) as store, store.transaction():
            return [project_label(project, self.server.project_titles.get(project["id"]))
                    for project in store.projects()]

    def _project(self, match, query):
        scope, action, digest = match.groups()
        key(scope, "project")
        directory = self.server.directory
        ensure((directory / "workbench.sqlite3").is_file(), "no project is registered", "reference")
        with Store(directory) as store, store.transaction():
            timeline = Timeline(store, store.project(scope), self.server.project_titles.get(scope))
            if action == "received":
                filters = query_fields(query, ("spec", "candidate", "case"))
                return timeline.received(filters.get("spec"), positive(filters, "candidate"), positive(filters, "case"))
            if action == "document":
                fields = query_fields(query, ("iteration", "event", "sha", "after"))
                iteration, event = positive(fields, "iteration"), positive(fields, "event")
                ensure(iteration is not None and event is not None and "sha" in fields
                       and fields.get("after", "0") in ("0", "1"), "invalid document scope")
                return timeline.document(store, iteration, event, fields["sha"], fields.get("after") == "1")
            selection = query_fields(query, ("iteration",))
            iteration = positive(selection, "iteration")
            if action == "late-documents":
                ensure(iteration is not None, "historical iteration required")
                selected, end = timeline.selection(iteration)
                return timeline.documents(selected, end, after=True)
            return timeline.artifact(store, sha256(digest), iteration) if digest else timeline.tree(iteration)


def serve(directory, port, project_titles=None):
    ensure(0 <= port <= 65535, "port must be between 0 and 65535")
    with PreviewServer(directory, port, project_titles) as server:
        print(json_text({"url": f"http://127.0.0.1:{server.server_port}/", "read_only": True}), flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
