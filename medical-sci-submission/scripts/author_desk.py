"""Local-only Author Desk. Files are selected at startup, never by HTTP clients."""
import argparse
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import threading
from uuid import uuid4
import webbrowser

from author_model import DEFAULT_PAPER, ROLES, parse_batch, parse_paste, require, resolve, validate_registry
from author_package import REVIEW, dump, generate, preview, private_path

SHARED = "orca-research-company-config/shared/private-data/authors_registry.json"


def discover(args, cwd):
    project = (args.paper or args.source).resolve().parent if args.paper or args.source else cwd
    registry = args.registry or os.environ.get("MEDPAPER_AUTHOR_REGISTRY")
    if not registry:
        registry = next((base / SHARED for base in (project, *project.parents)
                         if (base / SHARED).is_file()), None)
    if not args.paper and not args.source and (
            project == Path(__file__).resolve().parents[1]
            or (project / "medical-sci-submission/SKILL.md").exists()):
        return (private_path(registry) if registry else None, None, None)
    paper = args.paper or project / "paper_authors.json"
    out = args.out or paper.resolve().parent / "author_drafts"
    return (private_path(registry) if registry else None, private_path(paper), private_path(out))


def read(path, default):
    if path and path.exists():
        raw = path.read_bytes()
        return json.loads(raw.decode("utf-8-sig")), sha256(raw).hexdigest()
    return default, None


class Desk:
    def __init__(self, args):
        self.registry, self.paper, self.out = discover(args, Path.cwd())
        self.source = args.source
        self.lock = threading.Lock()

    def state(self):
        registry, r = read(self.registry, dict(schema_version=1, authors=[], affiliations=[], grants=[]))
        paper, p = read(self.paper, DEFAULT_PAPER)
        validate_registry(registry)
        require(isinstance(paper, dict) and isinstance(paper.get("authors"), list)
                and isinstance(paper.get("journal_preset"), dict), "Invalid paper structure")
        return dict(registry=registry, paper=paper, revisions=[r, p], roles=ROLES,
                    registry_available=bool(self.registry), source=self.source.name if self.source else "")

    def action(self, action, body):
        with self.lock:
            state = self.state()
            if action == "/state":
                return state
            require(state["revisions"] == body["revisions"], "Files changed. Reload before editing")
            registry = state["registry"]
            if action == "/parse-batch":
                return parse_batch(body["text"], registry)
            if action == "/parse":
                return parse_paste(body["text"], registry)
            if action == "/registry":
                require(self.registry, "Specify --registry to create a registry")
                value, path = body["registry"], self.registry
                resolve(value, body.get("paper", state["paper"]))
                resolve(value, state["paper"])
            elif action in ("/paper", "/generate", "/preview"):
                value, path = body["paper"], self.paper
                result = resolve(registry, value)
                if action == "/preview":
                    return preview(result)
                if action == "/generate":
                    version = generate(registry, value, self.source, self.out)
                    return dict(version=str(version), review=REVIEW)
            else:
                raise ValueError("Unknown action")
            require(path, "Restart with --paper or --source outside the skill")
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
            dump(temp, value)
            temp.replace(path)
            return self.state()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, status, data, mime="application/json"):
        raw = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        assets = {"/": ("author_desk.html", "text/html"), "/desk.js": ("author_desk.js", "text/javascript")}
        if self.path not in assets:
            return self.respond(404, {})
        name, mime = assets[self.path]
        self.respond(200, Path(__file__).with_name(name).read_bytes(), mime)

    def do_POST(self):
        addr = f"127.0.0.1:{self.server.server_port}"
        if (self.headers.get("Host") != addr or self.headers.get("Origin") != "http://" + addr
                or self.headers.get_content_type() != "application/json"):
            return self.respond(403, {})
        try:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            result = self.server.desk.action(self.path, body)
        except ValueError as exc:
            return self.respond(400, dict(error=str(exc)))
        except Exception:
            return self.respond(400, dict(error="Check private files, JSON structure and DOCX format"))
        self.respond(200, result)


def server(args):
    desk = Desk(args)
    require((not desk.registry or desk.registry != desk.paper) and
            all(not p or p.suffix.lower() == ".json" for p in (desk.registry, desk.paper)),
            "Use separate registry and paper JSON files")
    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    http.desk = desk
    return http


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["serve"])
    for option in ("registry", "paper", "source", "out"):
        parser.add_argument("--" + option, type=Path)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    try:
        with server(args) as http:
            url = f"http://127.0.0.1:{http.server_port}/"
            print(url, flush=True)
            if not args.no_browser:
                webbrowser.open(url)
            http.serve_forever()
    except KeyboardInterrupt:
        pass
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
