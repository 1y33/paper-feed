import http.server
import threading

import pytest

from paperfeed.arxiv import ArxivClient
from paperfeed.errors import UpstreamError


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    connections = 0
    requests = 0

    def setup(self):
        super().setup()
        type(self).connections += 1

    def do_GET(self):
        type(self).requests += 1
        if self.path == "/ok":
            self._reply(200, b"hello")
        elif self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/ok")
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            self._reply(404, b"missing")

    def _reply(self, status: int, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass


@pytest.fixture
def server_url():
    _Handler.connections = 0
    _Handler.requests = 0
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def test_get_reuses_one_keep_alive_connection(server_url):
    client = ArxivClient(min_interval_seconds=0)
    assert client._get(f"{server_url}/ok") == b"hello"
    assert client._get(f"{server_url}/ok") == b"hello"
    assert _Handler.requests == 2
    assert _Handler.connections == 1


def test_get_follows_redirects(server_url):
    client = ArxivClient(min_interval_seconds=0)
    assert client._get(f"{server_url}/redirect") == b"hello"


def test_http_errors_become_upstream_errors(server_url):
    client = ArxivClient(min_interval_seconds=0)
    with pytest.raises(UpstreamError, match="404"):
        client._get(f"{server_url}/missing")


def test_parse_entries_strips_version_and_normalizes_whitespace():
    xml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <entry>
        <id>http://arxiv.org/abs/2401.12345v2</id>
        <title>Fast   GPU
        kernels</title>
        <summary>  line one
          line two  </summary>
        <published>2024-01-23T18:00:00Z</published>
        <updated>2024-01-24T18:00:00Z</updated>
        <author><name>Ada Lovelace</name></author>
        <author><name>Alan Turing</name></author>
        <category term="cs.DC"/>
        <category term="cs.LG"/>
      </entry>
    </feed>"""
    entries = ArxivClient._parse_entries(xml)
    assert len(entries) == 1
    entry = entries[0]
    assert entry.id == "2401.12345"
    assert entry.title == "Fast GPU kernels"
    assert entry.summary == "line one line two"
    assert entry.authors == ("Ada Lovelace", "Alan Turing")
    assert entry.categories == ("cs.DC", "cs.LG")
