"""Static assets for the integrated read-only workspace."""


ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/trace": ("trace.html", "text/html; charset=utf-8"),
    "/assets/trace-facts.json": ("trace-facts.json", "application/json; charset=utf-8"),
}
for name in ("theme", "app", "canvas", "reading", "zh", "trace", "trace-summary", "ac-coverage",
             "coverage-workspace", "coverage-map", "coverage-tree-layout", "coverage-evidence",
             "coverage-activity", "coverage-starlight"):
    ASSETS[f"/assets/{name}.js"] = (f"{name}.js", "text/javascript; charset=utf-8")
for name in ("tokens", "style", "trace", "coverage-workspace", "coverage-map"):
    ASSETS[f"/assets/{name}.css"] = (f"{name}.css", "text/css; charset=utf-8")
