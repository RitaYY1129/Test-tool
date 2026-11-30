from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
import json
import re


def _sample(schema: dict, depth: int = 0):
    if not isinstance(schema, dict) or depth > 12:
        return None
    for key in ("example", "default", "const"):
        if key in schema:
            return schema[key]
    if schema.get("enum"):
        return schema["enum"][0]
    kind = schema.get("type")
    if kind == "object" or "properties" in schema:
        return {name: _sample(child, depth + 1) for name, child in (schema.get("properties") or {}).items()}
    if kind == "array":
        return [_sample(schema.get("items", {}), depth + 1)]
    if kind in ("number", "integer"):
        return schema.get("minimum", 0)
    return {"string": "sample", "boolean": True}.get(kind) if isinstance(kind, str) else None


class OpenApiMock:
    def __init__(self, endpoints: list[dict]):
        self.routes = []
        for item in endpoints:
            if item.get("source_kind") not in {"openapi", "swagger"}:
                continue
            segments = re.split(r"\{[^{}]+\}", item["path"])
            response = json.loads(item["definition_json"]).get("responses") or {}
            self.routes.append((item["method"], len(segments), item["path"],
                                re.compile("[^/]+".join(map(re.escape, segments))), response))
        self.routes.sort(key=lambda route: (route[1], -len(route[2])))

    def response(self, method: str, path: str) -> tuple[int, object]:
        for verb, _, _, pattern, responses in self.routes:
            if verb != method or not pattern.fullmatch(path):
                continue
            statuses = sorted(int(code) for code in map(str, responses) if re.fullmatch(r"[2-5]\d\d", code))
            status = next((code for code in statuses if code < 300), statuses[0] if statuses else 200)
            definition = responses.get(str(status)) or responses.get(status) or responses.get("default") or {}
            if not isinstance(definition, dict) or status in {204, 304}:
                return status, None
            media = (definition.get("content") or {}).get("application/json") or {}
            if "example" in media:
                return status, media["example"]
            for example in (media.get("examples") or {}).values():
                if isinstance(example, dict) and "value" in example:
                    return status, example["value"]
            swagger_example = (definition.get("examples") or {}).get("application/json")
            if swagger_example is not None:
                return status, swagger_example
            return status, _sample(media.get("schema", definition.get("schema", {})))
        return 404, {"error": "OpenAPI 未定义该方法和路径。"}


def serve_mock(mock: OpenApiMock, port: int) -> None:
    if not mock.routes:
        raise ValueError("项目没有可用于 Mock 的 OpenAPI 接口。")

    class Handler(BaseHTTPRequestHandler):
        def reply(self):
            origin = f"127.0.0.1:{self.server.server_port}"
            if self.headers.get("Host") not in {origin, f"localhost:{self.server.server_port}"}:
                self.send_error(403)
                return
            method = "GET" if self.command == "HEAD" else self.command
            status, value = mock.response(method, urlsplit(self.path).path)
            body = b"" if status in {204, 304} else json.dumps(value, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = reply

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        print(json.dumps({"url": f"http://127.0.0.1:{server.server_port}"}), flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
