import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from recommender import MOOD_QUERIES, MoodRecommender

ROOT = Path(__file__).parent
TMDB_API_KEY = os.getenv("TMDB_API_KEY", "504809a61415de1640476a36c52c0d72")
recommender = MoodRecommender(TMDB_API_KEY)


def render_index() -> bytes:
    template = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
    mood_buttons = "\n".join(
        [f'<button class="mood-btn" data-mood="{mood}">{mood}</button>' for mood in sorted(MOOD_QUERIES.keys())]
    )
    html = template.replace("{{MOOD_BUTTONS}}", mood_buttons)
    return html.encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        parsed = urlparse(self.path)
        path = unquote(parsed.path)

        if path == "/":
            body = render_index()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/api/recommendations":
            params = parse_qs(parsed.query)
            mood = (params.get("mood", [""])[0] or "").strip().lower()
            if not mood:
                return self._json({"error": "mood is required"}, 400)
            try:
                payload = recommender.get_recommendations(mood)
            except ValueError:
                return self._json({"error": "unsupported mood"}, 400)
            except Exception as exc:
                return self._json({"error": f"recommendation failure: {exc}"}, 500)
            return self._json(payload, 200)

        if path.startswith("/static/"):
            target = (ROOT / path.lstrip("/")).resolve()
            static_root = (ROOT / "static").resolve()
            if static_root in target.parents and target.exists():
                mime = "text/plain"
                if target.suffix == ".css":
                    mime = "text/css"
                elif target.suffix == ".js":
                    mime = "application/javascript"
                body = target.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

        self._json({"error": "not found"}, 404)

    def _json(self, data: dict, code: int):
        body = json.dumps(data).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    server = ThreadingHTTPServer(("0.0.0.0", 8000), Handler)
    print("Serving on http://0.0.0.0:8000")
    server.serve_forever()
