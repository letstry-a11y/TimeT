"""HTTPS facade for a disposable TimeT acceptance API. Run only for simulator tests."""
import argparse
import http.client
import json
import ssl
import subprocess
import wave
from pathlib import Path
from uuid import UUID
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

UPSTREAM = ("127.0.0.1", 18086)
IDENTITY = "TimeTracker isolated acceptance"
PAGE = """<!doctype html><html lang="en"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Platform check</title><h1>TimeT platform check</h1>
<button id="mic">Check microphone</button><p id="status" role="status"></p>
<a href="https://localhost:18486/fixture-external">External test page</a>
<a href="javascript:void(0)" id="file">Download sample</a>
<script>
mic.onclick = async () => {
  try {
    const stream = await navigator.mediaDevices.getUserMedia({audio:true});
    stream.getTracks().forEach(t=>t.stop());
    document.querySelector("#status").textContent = "Microphone permission granted";
  } catch(e) { document.querySelector("#status").textContent = "Microphone result: " + e.name; }
};
file.onclick = e => {
  e.preventDefault(); const a = document.createElement("a");
  const url=URL.createObjectURL(new Blob(["# Fixture"], {type:"text/markdown"}));
  a.href=url; a.download="test-knowledge.md"; document.body.appendChild(a); a.click(); a.remove();
  setTimeout(()=>URL.revokeObjectURL(url), 10000);
};
</script></html>"""


def is_fixture():
    client = http.client.HTTPConnection(*UPSTREAM, timeout=5)
    try:
        client.request("GET", "/health")
        response = client.getresponse()
        return response.status == 200 and json.load(response).get("app") == IDENTITY
    finally:
        client.close()


class Handler(BaseHTTPRequestHandler):
    def handle_request(self):
        try:
            url = urlsplit(self.path)
            if url.path == "/fixture-audio/status":
                data = json.dumps({"duration": self.server.duration, "transcriptions": self.server.transcriptions}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(data)
                return
            if url.path == "/fixture-audio/wave":
                if not self.server.audio:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "audio/wav")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(self.server.audio)
                return
            if url.path in ("/fixture-appearance/light", "/fixture-appearance/dark"):
                if (self.command != "POST" or self.headers.get("X-TimeT-Native-Test") != "1" or
                        not self.server.simulator or self.client_address[0] != "127.0.0.1"):
                    self.send_error(403)
                    return
                subprocess.run(["xcrun", "simctl", "ui", self.server.simulator, "appearance", url.path.rsplit("/", 1)[1]],
                               check=True, timeout=8, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.send_response(204)
                self.end_headers()
                return
            if url.path == "/fixture-external" or (url.path == "/conversation" and url.query == "platform-check=1"):
                page = (b'<!doctype html><html lang="en"><meta name="viewport" content="width=device-width,initial-scale=1">'
                        b'<title>External test page</title><p>External destination loaded</p></html>'
                        if url.path == "/fixture-external" else PAGE.encode())
                self.send_response(200)
                self.send_header("Content-Type", "text/html;charset=utf-8")
                self.end_headers()
                self.wfile.write(page)
                return
            if url.scheme or url.netloc or not self.path.startswith("/") or not is_fixture():
                self.send_error(503)
                return
            client = http.client.HTTPConnection(*UPSTREAM, timeout=30)
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 <= size <= 10 * 1024 * 1024:
                    self.send_error(413)
                    return
                headers = {k: self.headers[k] for k in ("Content-Type", "Authorization", "Accept") if k in self.headers}
                client.request(self.command, self.path, body=self.rfile.read(size) if size else None, headers=headers)
                upstream = client.getresponse()
                self.send_response(upstream.status)
                for k in ("Content-Type", "Content-Disposition", "Cache-Control", "Location"):
                    if value := upstream.getheader(k):
                        self.send_header(k, value)
                self.end_headers()
                data = upstream.read()
                if self.server.audio and url.path == "/conversation" and url.query == "fixture-audio=1":
                    data = data.replace(b"<head>", b"<head><script>" + self.server.synthetic_stream + b"</script>", 1)
                if url.path == "/api/v1/conversation/transcribe" and self.command == "POST" and upstream.status == 200:
                    self.server.transcriptions += 1
                self.wfile.write(data)
            finally:
                client.close()
        except (OSError, ValueError, subprocess.SubprocessError):
            self.send_error(502)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = handle_request

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cert", required=True)
    parser.add_argument("--key", required=True)
    parser.add_argument("--simulator", type=UUID, help="Dedicated test simulator for system appearance changes")
    parser.add_argument("--audio", type=Path, help="Synthetic Mandarin WAV for an isolated private transcription service")
    args = parser.parse_args()
    if not is_fixture():
        raise SystemExit("Missing isolated acceptance service on 127.0.0.1:18086.")
    httpd = ThreadingHTTPServer(("127.0.0.1", 18486), Handler)
    httpd.simulator = str(args.simulator) if args.simulator else None
    httpd.duration = 0
    httpd.transcriptions = 0
    httpd.audio = b""
    if args.audio:
        if args.audio.stat().st_size > 2 * 1024 * 1024:
            raise SystemExit("Use a synthetic audio sample under 2 MiB.")
        with wave.open(str(args.audio)) as sample:
            httpd.duration = sample.getnframes() / sample.getframerate()
        if not 0.3 <= httpd.duration <= 20:
            raise SystemExit("Use a sample lasting 0.3 to 20 seconds.")
        httpd.audio = args.audio.read_bytes()
        httpd.synthetic_stream = Path(__file__).with_name("synthetic-stream.js").read_bytes()
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(args.cert, args.key)
    httpd.socket = tls.wrap_socket(httpd.socket, server_side=True)
    httpd.serve_forever()
