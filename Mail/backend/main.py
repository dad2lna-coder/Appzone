from __future__ import annotations
















"""
MailOps Local HTTP Server & API Router (Phase 6).
Uses only Python's standard library so portable Python runs with zero external installs.
"""


import json
import mimetypes
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from backend.ai_handoff import (
    commit_ai_import,
    export_ai_package,
    generate_demo_ai_sample,
    get_handoff_status,
    validate_ai_import,
)
from backend.classifier import (
    bulk_approve_classifications,
    create_rule,
    delete_rule,
    get_classification_summary,
    list_rules,
    override_message_classification,
    query_classification_queue,
    run_classification_analysis,
    toggle_rule,
)
from backend.config import PROJECT_ROOT, configure_logging, load_config, resolve_project_path
from backend.database import Database
from backend.folder_manager import (
    approve_all_proposed_folders,
    assign_classifications_to_folder,
    create_proposed_folder,
    delete_proposed_folder,
    export_folder_structure,
    get_folder_architect_state,
    get_folder_messages_preview,
    move_proposed_folder,
    rename_proposed_folder,
    set_folder_approval,
)
from backend.mailbox_analyzer import (
    bulk_update_message_status,
    get_dashboard_metrics,
    get_explorer_filter_options,
    get_message_detail,
    query_messages,
)
from backend.migration_engine import build_batch, dry_run, migration_status, run_batch
from backend.verification import export_manifest, verify_batch
from backend import graph_client as _graph_client
from backend import outlook_connector as _outlook_connector
from backend import outlook_client as _outlook_client
from backend import outlook_scanner as _outlook_scanner

mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("image/svg+xml", ".svg")
mimetypes.add_type("image/png", ".png")

ALLOWED_STATIC_PREFIXES = ("/css/", "/js/", "/assets/")


class MailOpsHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True

    def __init__(self, server_address: tuple[str, int], config: dict[str, Any], db: Database, logger: Any):
        self.config = config
        self.db = db
        self.logger = logger
        super().__init__(server_address, MailOpsRequestHandler)


class MailOpsRequestHandler(BaseHTTPRequestHandler):
    server: MailOpsHTTPServer

    def log_message(self, format: str, *args: Any) -> None:
        self.server.logger.info("%s - %s", self.address_string(), format % args)

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_error_json(self, status: int, code: str, message: str) -> None:
        self._send_json(status, {"ok": False, "error": {"code": code, "message": message}})

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8")
        return json.loads(raw) if raw.strip() else {}

    def _serve_file(self, file_path: Path) -> None:
        resolved = file_path.resolve()
        if PROJECT_ROOT not in resolved.parents and resolved != PROJECT_ROOT:
            self._send_error_json(HTTPStatus.FORBIDDEN, "FORBIDDEN", "Access denied.")
            return
        if not resolved.is_file():
            self.send_error(HTTPStatus.NOT_FOUND, "File not found")
            return
        content_type, _ = mimetypes.guess_type(str(resolved))
        data = resolved.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        _ols_res = _outlook_scanner.handle_api_get(self.path)
        if _ols_res is not None:
            _body = json.dumps(_ols_res[1]).encode('utf-8')
            self.send_response(_ols_res[0])
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(_body)))
            self.end_headers()
            self.wfile.write(_body)
            return
        _ol_res = _outlook_client.handle_api_get(self.path)
        if _ol_res is not None:
            _body = json.dumps(_ol_res[1]).encode('utf-8')
            self.send_response(_ol_res[0])
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(_body)))
            self.end_headers()
            self.wfile.write(_body)
            return
        _ol_res = _outlook_connector.handle_api_get(self.path)
        if _ol_res is not None:
            _body = json.dumps(_ol_res[1]).encode('utf-8')
            self.send_response(_ol_res[0])
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(_body)))
            self.end_headers()
            self.wfile.write(_body)
            return
        _p7_res = _graph_client.handle_api_get(self.path)
        if _p7_res is not None:
            _body = json.dumps(_p7_res[1]).encode('utf-8')
            self.send_response(_p7_res[0])
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(_body)))
            self.end_headers()
            self.wfile.write(_body)
            return
        parsed = urlparse(self.path)
        path = parsed.path
        query_params = {k: v[0] for k, v in parse_qs(parsed.query).items() if v}

        if path.startswith("/api/v1/"):
            self._handle_api_get(path, query_params)
            return
        if path in ("/", "/index.html"):
            self._serve_file(PROJECT_ROOT / "index.html")
            return
        if any(path.startswith(prefix) for prefix in ALLOWED_STATIC_PREFIXES):
            self._serve_file(PROJECT_ROOT / path.lstrip("/"))
            return
        self.send_error(HTTPStatus.NOT_FOUND, "Resource not found")

    def _dispatch_plugin_post(self, clean_path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]] | None:
        if clean_path.startswith("/api/v1/outlook/scanner/"):
            res = _outlook_scanner.handle_api_post(self.path, payload)
            if res is not None:
                return res
        if clean_path.startswith("/api/v1/outlook/"):
            res = _outlook_client.handle_api_post(self.path, payload)
            if res is not None:
                return res
            res = _outlook_connector.handle_api_post(self.path, payload)
            if res is not None:
                return res
        if clean_path in (
            "/api/v1/settings",
            "/api/v1/graph/device-code",
            "/api/v1/graph/poll",
            "/api/v1/graph/sign-out",
            "/api/v1/graph/test",
            "/api/v1/backups",
        ):
            res = _graph_client.handle_api_post(self.path, payload)
            if res is not None:
                return res
        return None

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        clean_path = parsed.path.rstrip("/")
        if not parsed.path.startswith("/api/v1/"):
            self._send_error_json(HTTPStatus.NOT_FOUND, "NOT_FOUND", "Unknown endpoint.")
            return
        try:
            payload = self._read_json_body()
        except ValueError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "INVALID_PAYLOAD", str(exc))
            return
        plugin_res = self._dispatch_plugin_post(clean_path, payload)
        if plugin_res is not None:
            self._send_json(plugin_res[0], plugin_res[1])
            return
        self._handle_api_post(parsed.path, payload)

    def _handle_api_get(self, path: str, query_params: dict[str, str]) -> None:
        try:
            if path == "/api/v1/health":
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "data": {
                            "status": "healthy",
                            "app_name": self.server.config.get("app_name", "MailOps"),
                            "version": "0.6.0",
                            "python_version": sys.version.split()[0],
                            "operating_mode": self.server.config["mode"]["operating_mode"],
                            "read_only_enforced": self.server.config["mode"]["read_only_enforced"],
                        },
                    },
                )
                return
            if path == "/api/v1/status":
                self._send_json(HTTPStatus.OK, {"ok": True, "data": self.server.db.get_system_status()})
                return
            if path == "/api/v1/dashboard":
                self._send_json(HTTPStatus.OK, {"ok": True, "data": get_dashboard_metrics(self.server.db)})
                return
            if path == "/api/v1/messages/filters":
                self._send_json(HTTPStatus.OK, {"ok": True, "data": get_explorer_filter_options(self.server.db)})
                return
            if path == "/api/v1/messages":
                self._send_json(HTTPStatus.OK, {"ok": True, "data": query_messages(self.server.db, query_params)})
                return
            if path.startswith("/api/v1/messages/"):
                raw_id = path.removeprefix("/api/v1/messages/").strip("/")
                if raw_id.isdigit():
                    detail = get_message_detail(self.server.db, int(raw_id))
                    if detail is None:
                        self._send_error_json(HTTPStatus.NOT_FOUND, "NOT_FOUND", "Message not found.")
                        return
                    self._send_json(HTTPStatus.OK, {"ok": True, "data": detail})
                    return
            if path == "/api/v1/folders":
                self._send_json(HTTPStatus.OK, {"ok": True, "data": get_folder_architect_state(self.server.db)})
                return
            if path == "/api/v1/folders/export":
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": True, "data": export_folder_structure(self.server.db, self.server.config)},
                )
                return
            if path.startswith("/api/v1/folders/") and path.endswith("/messages"):
                parts = path.strip("/").split("/")
                if len(parts) == 5 and parts[3].isdigit():
                    items = get_folder_messages_preview(self.server.db, int(parts[3]))
                    self._send_json(HTTPStatus.OK, {"ok": True, "data": {"items": items}})
                    return
            if path == "/api/v1/classification/summary":
                self._send_json(HTTPStatus.OK, {"ok": True, "data": get_classification_summary(self.server.db)})
                return
            if path == "/api/v1/classification/queue":
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": True, "data": query_classification_queue(self.server.db, query_params)},
                )
                return
            if path == "/api/v1/classification/rules":
                self._send_json(HTTPStatus.OK, {"ok": True, "data": {"items": list_rules(self.server.db)}})
                return
            if path == "/api/v1/ai/status":
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": True, "data": get_handoff_status(self.server.db, self.server.config)},
                )
                return
            if path == "/api/v1/migration/status":
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": True, "data": migration_status(self.server.db, self.server.config)},
                )
                return
            if path == "/api/v1/migration/manifest":
                batch_id = int(query_params.get("batch_id") or 0)
                self._send_json(HTTPStatus.OK, {"ok": True, "data": export_manifest(self.server.db, batch_id)})
                return
            if path == "/api/v1/settings":
                self._send_json(HTTPStatus.OK, {"ok": True, "data": self.server.config})
                return
            self._send_error_json(HTTPStatus.NOT_FOUND, "NOT_FOUND", f"Endpoint not implemented: {path}")
        except ValueError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "INVALID_QUERY", str(exc))
        except Exception as exc:
            self.server.logger.exception("API GET error on %s", path)
            self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, "SERVER_ERROR", str(exc))

    def _handle_api_post(self, path: str, payload: dict[str, Any] | None = None) -> None:
        try:
            if payload is None:
                payload = self._read_json_body()
            if path == "/api/v1/messages/bulk-status":
                result = bulk_update_message_status(
                    self.server.db,
                    payload.get("message_ids", []),
                    str(payload.get("status", "")).strip(),
                )
                self._send_json(HTTPStatus.OK, {"ok": True, "data": result})
                return
            if path == "/api/v1/folders":
                parent_raw = payload.get("parent_folder_id")
                parent_id = int(parent_raw) if parent_raw not in (None, "") else None
                result = create_proposed_folder(
                    self.server.db, str(payload.get("display_name", "")), parent_id
                )
                self._send_json(HTTPStatus.CREATED, {"ok": True, "data": result})
                return
            if path == "/api/v1/folders/approve-all":
                self._send_json(HTTPStatus.OK, {"ok": True, "data": approve_all_proposed_folders(self.server.db)})
                return
            if path.startswith("/api/v1/folders/"):
                parts = path.strip("/").split("/")
                if len(parts) == 5 and parts[3].isdigit():
                    fid = int(parts[3])
                    action = parts[4]
                    if action == "rename":
                        res = rename_proposed_folder(self.server.db, fid, str(payload.get("display_name", "")))
                        self._send_json(HTTPStatus.OK, {"ok": True, "data": res})
                        return
                    if action == "move":
                        p_raw = payload.get("parent_folder_id")
                        new_pid = int(p_raw) if p_raw not in (None, "") else None
                        res = move_proposed_folder(self.server.db, fid, new_pid)
                        self._send_json(HTTPStatus.OK, {"ok": True, "data": res})
                        return
                    if action == "delete":
                        res = delete_proposed_folder(self.server.db, fid)
                        self._send_json(HTTPStatus.OK, {"ok": True, "data": res})
                        return
                    if action == "classifications":
                        res = assign_classifications_to_folder(
                            self.server.db,
                            fid,
                            list(payload.get("categories", [])),
                            bool(payload.get("apply_to_messages", True)),
                        )
                        self._send_json(HTTPStatus.OK, {"ok": True, "data": res})
                        return
                    if action == "approve":
                        res = set_folder_approval(self.server.db, fid, bool(payload.get("is_approved", True)))
                        self._send_json(HTTPStatus.OK, {"ok": True, "data": res})
                        return
            if path == "/api/v1/classification/analyze":
                res = run_classification_analysis(
                    self.server.db,
                    scope=str(payload.get("scope", "unclassified")),
                    allow_body=bool(payload.get("allow_body", False)),
                )
                self._send_json(HTTPStatus.OK, {"ok": True, "data": res})
                return
            if path == "/api/v1/classification/rules":
                res = create_rule(self.server.db, payload)
                self._send_json(HTTPStatus.CREATED, {"ok": True, "data": res})
                return
            if path.startswith("/api/v1/classification/rules/"):
                parts = path.strip("/").split("/")
                if len(parts) == 6 and parts[4].isdigit():
                    rid = int(parts[4])
                    action = parts[5]
                    if action == "toggle":
                        res = toggle_rule(self.server.db, rid, bool(payload.get("is_enabled", True)))
                        self._send_json(HTTPStatus.OK, {"ok": True, "data": res})
                        return
                    if action == "delete":
                        res = delete_rule(self.server.db, rid)
                        self._send_json(HTTPStatus.OK, {"ok": True, "data": res})
                        return
            if path.startswith("/api/v1/classification/messages/") and path.endswith("/override"):
                parts = path.strip("/").split("/")
                if len(parts) == 6 and parts[4].isdigit():
                    mid = int(parts[4])
                    pf_raw = payload.get("proposed_folder_id")
                    pf_id = int(pf_raw) if pf_raw not in (None, "") else None
                    res = override_message_classification(
                        self.server.db,
                        mid,
                        str(payload.get("category", "")),
                        pf_id,
                        str(payload.get("rationale", "")),
                        bool(payload.get("approve_for_migration", False)),
                    )
                    self._send_json(HTTPStatus.OK, {"ok": True, "data": res})
                    return
            if path == "/api/v1/classification/bulk-approve":
                res = bulk_approve_classifications(
                    self.server.db,
                    list(payload.get("message_ids", [])),
                    bool(payload.get("also_approve_for_migration", False)),
                )
                self._send_json(HTTPStatus.OK, {"ok": True, "data": res})
                return
            if path == "/api/v1/ai/export":
                res = export_ai_package(
                    self.server.db,
                    self.server.config,
                    scope=str(payload.get("scope", "unclassified")),
                    limit=int(payload.get("limit", 250)),
                    redact_addresses=bool(payload.get("redact_addresses", True)),
                    include_body_preview=bool(payload.get("include_body_preview", False)),
                )
                self._send_json(HTTPStatus.OK, {"ok": True, "data": res})
                return
            if path == "/api/v1/ai/import/validate":
                res = validate_ai_import(
                    self.server.db,
                    payload.get("import_data"),
                    protect_approved=bool(payload.get("protect_approved", True)),
                )
                self._send_json(HTTPStatus.OK, {"ok": True, "data": res})
                return
            if path == "/api/v1/ai/import/commit":
                res = commit_ai_import(
                    self.server.db,
                    payload.get("import_data"),
                    protect_approved=bool(payload.get("protect_approved", True)),
                    source_filename=str(payload.get("source_filename", "pasted.json")),
                )
                self._send_json(HTTPStatus.OK, {"ok": True, "data": res})
                return
            if path == "/api/v1/ai/demo-sample":
                if self.server.config["mode"]["operating_mode"] != "demo":
                    self._send_error_json(HTTPStatus.CONFLICT, "NOT_IN_DEMO_MODE", "Demo sample disabled.")
                    return
                res = generate_demo_ai_sample(self.server.db, limit=int(payload.get("limit", 15)))
                self._send_json(HTTPStatus.OK, {"ok": True, "data": res})
                return
            if path == "/api/v1/demo/seed":
                if self.server.config["mode"]["operating_mode"] != "demo":
                    self._send_error_json(HTTPStatus.CONFLICT, "NOT_IN_DEMO_MODE", "Demo seeding disabled.")
                    return
                count = max(50, min(int(payload.get("message_count", 500)), 50_000))
                self._send_json(HTTPStatus.OK, {"ok": True, "data": self.server.db.seed_demo_dataset(count)})
                return
            if path == "/api/v1/demo/reset":
                if self.server.config["mode"]["operating_mode"] != "demo":
                    self._send_error_json(HTTPStatus.CONFLICT, "NOT_IN_DEMO_MODE", "Demo reset disabled.")
                    return
                self.server.db.reset_demo_data()
                self._send_json(HTTPStatus.OK, {"ok": True, "data": self.server.db.get_system_status()})
                return
            if path == "/api/v1/migration/batch":
                self._send_json(HTTPStatus.OK, {"ok": True, "data": build_batch(
                    self.server.db,
                    str(payload.get("source_store") or ""),
                    str(payload.get("dest_store") or ""),
                )})
                return
            if path == "/api/v1/migration/dry-run":
                self._send_json(HTTPStatus.OK, {"ok": True, "data": dry_run(
                    self.server.db, int(payload.get("batch_id") or 0)
                )})
                return
            if path == "/api/v1/migration/run":
                self._send_json(HTTPStatus.OK, {"ok": True, "data": run_batch(
                    self.server.db,
                    int(payload.get("batch_id") or 0),
                    str(payload.get("source_store") or ""),
                    str(payload.get("dest_store") or ""),
                )})
                return
            if path == "/api/v1/migration/verify":
                self._send_json(HTTPStatus.OK, {"ok": True, "data": verify_batch(
                    self.server.db,
                    int(payload.get("batch_id") or 0),
                    str(payload.get("dest_store") or payload.get("source_store") or ""),
                )})
                return
            self._send_error_json(HTTPStatus.NOT_FOUND, "NOT_FOUND", f"Endpoint not implemented: {path}")
        except ValueError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "INVALID_PAYLOAD", str(exc))
        except Exception as exc:
            self.server.logger.exception("API POST error on %s", path)
            self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, "SERVER_ERROR", str(exc))


def run_server() -> None:
    config = load_config()
    logger = configure_logging(config)
    db = Database(resolve_project_path(config["database"]["path"]))
    db.initialize()
    live_flag = PROJECT_ROOT / "data" / ".live_mode"
    if config["mode"]["operating_mode"] != "demo":
        live_flag.parent.mkdir(parents=True, exist_ok=True)
        if not live_flag.exists():
            live_flag.write_text("live_mode_enabled=1\n", encoding="utf-8")
    elif db.get_system_status()["counts"]["messages"] == 0:
        logger.info("Empty database detected in demo mode. Seeding initial 500-message demo dataset...")
        db.seed_demo_dataset(message_count=500)

    host = config["server"]["host"]
    port = int(config["server"]["port"])
    httpd = MailOpsHTTPServer((host, port), config=config, db=db, logger=logger)
    logger.info("MailOps server running at http://%s:%d (mode=%s)", host, port, config["mode"]["operating_mode"])
    print(f"\n  MailOps is running at: http://{host}:{port}\n  Press Ctrl+C to stop.\n")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        logger.info("Shutting down MailOps server.")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    run_server()
