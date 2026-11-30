from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socket import create_connection
from threading import Lock
from urllib.parse import urlsplit

requests = Counter()
lock = Lock()


def redis_ready() -> bool:
    try:
        with create_connection(("redis", 6379), timeout=1) as connection:
            connection.sendall(b"*1\r\n$4\r\nPING\r\n")
            with connection.makefile("rb") as response:
                return response.readline(16) == b"+PONG\r\n"
    except OSError:
        return False


class LabTarget(BaseHTTPRequestHandler):
    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/metrics":
            with lock:
                counters = {**requests}
            body = "# TYPE testpilot_lab_requests_total counter\n"
            body += "".join(f'testpilot_lab_requests_total{{status="{status}"}} {total}\n'
                            for status, total in sorted(counters.items()))
            self.reply(200, "text/plain; version=0.0.4", body)
            return
        if path == "/readiness":
            status, body = (200, '{"redis":"ready"}') if redis_ready() else (503, '{"redis":"unavailable"}')
        else:
            status, body = {
                "/health": (200, '{"status":"healthy"}'),
                "/unavailable": (503, '{"status":"unavailable"}'),
            }.get(path, (404, '{"status":"not_found"}'))
        with lock:
            requests[status] += 1
        self.reply(status, "application/json", body)

    def reply(self, status, content_type, body):
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    with ThreadingHTTPServer(("0.0.0.0", 8080), LabTarget) as server:
        server.serve_forever()
