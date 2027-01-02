#!/usr/bin/env python3
"""Local loopback (127.0.0.1) one-page human blind QC workbench supporting single & dual-human modes (ACC-05 / D011)."""
from __future__ import annotations

import argparse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
from typing import Any
from urllib.parse import urlparse

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from meddata_core.blind_qc_stats import VERDICT_CHOICES, export_rater2_blind_pack
from meddata_core.common import GateError, read_json, require, safe_path, write_json
from meddata_core import study

UI_TEMPLATE = SKILL_ROOT / "assets" / "blind_qc_ui.html"


def build_state_payload(root: Path) -> dict[str, Any]:
    r = safe_path(root)
    config = read_json(r / "config.json")
    state = read_json(r / "state.json")
    bqc = state.get("blind_qc") or {}
    sample_path = Path(bqc.get("sample_path", ""))
    verdicts_path = Path(bqc.get("verdicts_path", ""))
    require(sample_path.is_file(), "Blind QC sample not initialized; run meddata_controller.py blind-qc-init first")
    sample_doc = read_json(sample_path)
    verdicts = read_json(verdicts_path).get("verdicts", {}) if verdicts_path.is_file() else {}
    r2_path = r / "blind_qc" / "rater2_verdicts.json"
    r2_verdicts = read_json(r2_path).get("verdicts", {}) if r2_path.is_file() else {}
    rep_path = r / "blind_qc" / "blind_qc_report.json"
    report = read_json(rep_path) if rep_path.is_file() else None
    min_req = int((config.get("blind_qc") or {}).get("min_samples", 80))

    return {
        "ok": True,
        "study_id": config["study_id"],
        "mode": "dual_human" if r2_verdicts else "single_rater",
        "min_samples_required": min_req,
        "target_n": sample_doc.get("target_n", len(sample_doc.get("items", []))),
        "signed_count": len(verdicts),
        "rater2_signed_count": len(r2_verdicts),
        "verdict_choices": list(VERDICT_CHOICES),
        "sample_strata_counts": sample_doc.get("sample_strata_counts", {}),
        "items": sample_doc.get("items", []),
        "verdicts": verdicts,
        "rater2_loaded": bool(r2_verdicts),
        "report": report,
    }


def make_workbench_server(
    root: Path,
    host: str = "127.0.0.1",
    port: int = 0,
    bootstrap_iters: int = 10000,
) -> ThreadingHTTPServer:
    """Create a loopback-only HTTP server for interactive blind QC."""
    require(host in {"127.0.0.1", "localhost"}, f"Blind QC workbench must bind loopback only, got host={host!r}")
    study_root = safe_path(root)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def _send_json(self, status_code: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _send_html(self, html: str) -> None:
            raw = html.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _read_json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            require(length > 0 and length <= 10 * 1024 * 1024, "Invalid JSON request body size")
            raw = self.rfile.read(length)
            data = json.loads(raw.decode("utf-8"))
            require(isinstance(data, dict), "Request body must be a JSON object")
            return data

        def do_GET(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            try:
                if path in {"/", "/index.html"}:
                    require(UI_TEMPLATE.is_file(), f"Missing UI asset: {UI_TEMPLATE}")
                    self._send_html(UI_TEMPLATE.read_text(encoding="utf-8"))
                elif path == "/api/state":
                    self._send_json(HTTPStatus.OK, build_state_payload(study_root))
                elif path == "/api/export-rater2":
                    sample_doc = read_json(study_root / "blind_qc" / "sample.json")
                    pack = export_rater2_blind_pack(sample_doc)
                    self._send_json(HTTPStatus.OK, pack)
                else:
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"Not found: {path}"})
            except GateError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            except Exception as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})

        def do_POST(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            try:
                body = self._read_json_body()
                if path == "/api/verdict":
                    entries = body["verdicts"] if "verdicts" in body and isinstance(body["verdicts"], list) else [body]
                    res = study.blind_qc_submit(study_root, entries)
                    self._send_json(HTTPStatus.OK, res)
                elif path == "/api/import-rater2":
                    tmp_path = study_root / "blind_qc" / "_incoming_rater2.json"
                    write_json(tmp_path, body)
                    res = study.blind_qc_import_rater2(
                        study_root,
                        tmp_path,
                        reviewer_default=str(body.get("reviewer", "Rater2")),
                    )
                    self._send_json(HTTPStatus.OK, res)
                elif path == "/api/finalize":
                    allow_partial = bool(body.get("allow_partial", False))
                    iters = int(body.get("bootstrap_iters", bootstrap_iters))
                    res = study.blind_qc_finalize(
                        study_root,
                        bootstrap_iters=iters,
                        allow_partial=allow_partial,
                    )
                    self._send_json(HTTPStatus.OK, res)
                else:
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"Not found: {path}"})
            except GateError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
            except Exception as exc:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": str(exc)})

    return ThreadingHTTPServer((host, port), Handler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Local loopback one-page human blind QC workbench (ACC-05 / D011)")
    parser.add_argument("--root", required=True, help="Managed study root directory")
    parser.add_argument("--host", default="127.0.0.1", choices=("127.0.0.1", "localhost"))
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--bootstrap-iters", type=int, default=10000)
    args = parser.parse_args(argv)

    server = make_workbench_server(Path(args.root), host=args.host, port=args.port, bootstrap_iters=args.bootstrap_iters)
    bound_host, bound_port = server.server_address
    print(f"Blind QC Workbench running at http://{bound_host}:{bound_port}/ (Ctrl+C to stop)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
