#!/usr/bin/env python3
"""orchcompare Lane G — static server for the leaderboard SPA.

Serves the ui/ directory. Maps /leaderboard.json to the repo-root
leaderboard.json if it exists (so the production aggregate output is picked up
without copying). The UI itself falls back to sample_leaderboard.json when the
real file is absent.

Usage:
    python serve.py [--port 8090]
"""
import argparse
import os
import sys
from functools import partial
from http.server import HTTPServer, SimpleHTTPRequestHandler

REPO_ROOT = os.path.dirname(os.path.abspath(__file__))
UI_DIR = os.path.join(REPO_ROOT, "ui")
ROOT_LEADERBOARD = os.path.join(REPO_ROOT, "leaderboard.json")


class Handler(SimpleHTTPRequestHandler):
    """Serves ui/ but routes /leaderboard.json to the repo-root file."""

    def translate_path(self, path):
        # strip query/fragment for matching
        clean = path.split("?", 1)[0].split("#", 1)[0]
        if clean in ("/leaderboard.json", "/leaderboard.json/"):
            if os.path.isfile(ROOT_LEADERBOARD):
                return ROOT_LEADERBOARD
            # fall through to ui/ (likely 404 -> UI uses sample fallback)
        return super().translate_path(path)

    def end_headers(self):
        # dev convenience: never cache JSON/JS during iteration
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, fmt, *args):
        sys.stderr.write("[serve] " + (fmt % args) + "\n")


def main():
    ap = argparse.ArgumentParser(description="orchcompare leaderboard UI server")
    ap.add_argument("--port", type=int, default=8090, help="port (default 8090)")
    ap.add_argument("--host", default="127.0.0.1", help="bind host (default 127.0.0.1)")
    args = ap.parse_args()

    if not os.path.isdir(UI_DIR):
        sys.exit("ui/ directory not found at %s" % UI_DIR)

    handler = partial(Handler, directory=UI_DIR)
    httpd = HTTPServer((args.host, args.port), handler)
    url = "http://%s:%d/" % (args.host, args.port)
    src = "leaderboard.json (repo root)" if os.path.isfile(ROOT_LEADERBOARD) \
        else "sample_leaderboard.json (root leaderboard.json absent)"
    print("orchcompare UI serving %s" % UI_DIR)
    print("  -> %s" % url)
    print("  -> data source: %s" % src)
    print("Press Ctrl+C to stop.")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped.")
        httpd.server_close()


if __name__ == "__main__":
    main()
