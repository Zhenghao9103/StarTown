"""Loopback-only ComfyUI stand-in for the startup console tests."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Thread


VERSION = "0.3.65"


class ComfyUIHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/":
            body = b"<!doctype html><title>Isolated ComfyUI test page</title>"
        elif self.path == "/system_stats":
            body = json.dumps({
                "system": {"comfyui_version": VERSION}, "devices": [{"name": "NVIDIA L4"}],
            }).encode()
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html" if self.path == "/" else "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_request(self, code="-", size="-"):
        pass

    def log_error(self, format, *args):
        pass


def serve_comfyui(test):
    server = test.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), ComfyUIHandler))
    Thread(target=server.serve_forever, daemon=True).start()
    test.addCleanup(server.shutdown)
    return server
