"""Shared fixtures: local fixture stores on free ports, private addresses allowed, throwaway SQLite DB."""
import functools, http.server, os, socketserver, tempfile, threading
from pathlib import Path

import pytest

os.environ["ALLOW_PRIVATE"] = "1"          # fixture stores live on 127.0.0.1
os.environ.pop("LLM_API_KEY", None)        # tests never call a real model
os.environ.pop("DATABASE_URL", None)
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "test.db")

HERE = Path(__file__).parent


class _Handler(http.server.SimpleHTTPRequestHandler):
    """Static server that rewrites the placeholder host in fixture files to the real one."""
    def log_message(self, *a):
        pass

    def send_head(self):
        path = self.translate_path(self.path)
        if os.path.isdir(path):
            if not self.path.split("?")[0].endswith("/"):
                return super().send_head()  # directory redirect
            path = os.path.join(path, "index.html")
        if not os.path.isfile(path):
            return super().send_head()
        body = Path(path).read_bytes().replace(b"127.0.0.1:8765", f"127.0.0.1:{self.server.server_address[1]}".encode())
        self.send_response(200)
        self.send_header("Content-Type", self.guess_type(path) if not path.endswith(("robots.txt", "/products/mate-cup")) else
                         ("text/plain" if path.endswith("robots.txt") else "text/html"))
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        import io
        return io.BytesIO(body)


def _serve(directory: Path) -> str:
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), functools.partial(_Handler, directory=str(directory)))
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{srv.server_address[1]}"


@pytest.fixture(scope="session")
def store():
    """Simple store: GPTBot blocked, /products/ URL, Product JSON-LD without brand/sku/availability."""
    return _serve(HERE / "fixture")


@pytest.fixture(scope="session")
def odd_store():
    """Store with non-standard product URLs (/item-view?id=7) and a prompt-injection attempt on the product page."""
    return _serve(HERE / "agent_fixture")


@pytest.fixture
def make_store(tmp_path):
    """Build a one-off store from {path: content}."""
    def build(files: dict) -> str:
        for rel, content in files.items():
            p = tmp_path / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content)
        return _serve(tmp_path)
    return build
