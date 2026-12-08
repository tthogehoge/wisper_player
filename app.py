#!/usr/bin/env python3
"""標準ライブラリのみの検索+再生サーバー(一人用・LAN内向け)。"""
import os, sqlite3, json, pathlib, re, mimetypes
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

DB = os.environ.get("RADIO_DB", "transcripts.db")
HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8000"))
HTML = (pathlib.Path(__file__).parent / "index.html").read_bytes()
MIME = {".m4a": "audio/mp4", ".mp4": "video/mp4", ".aac": "audio/aac",
        ".opus": "audio/ogg", ".flac": "audio/flac", ".mkv": "video/x-matroska"}

def q(sql, args=()):
    con = sqlite3.connect(DB); con.row_factory = sqlite3.Row
    try: return [dict(r) for r in con.execute(sql, args).fetchall()]
    finally: con.close()

def search(query, limit=50):
    if len(query) >= 3:
        rows = q("""SELECT f.id, f.path, s.start,
                    snippet(segs,0,'<mark>','</mark>','…',12) AS snip
                    FROM segs s JOIN files f ON f.id=s.file_id
                    WHERE segs MATCH ? ORDER BY rank LIMIT ?""",
                 ('"' + query.replace('"', '""') + '"', limit))
    else:
        rows = q("""SELECT f.id, f.path, s.start, s.text AS snip
                    FROM segs s JOIN files f ON f.id=s.file_id
                    WHERE s.text LIKE ? LIMIT ?""", (f"%{query}%", limit))
    for r in rows:
        r["name"] = pathlib.Path(r["path"]).name
        del r["path"]
    return rows

class H(BaseHTTPRequestHandler):
    def send_json(self, obj):
        b = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers(); self.wfile.write(b)

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/":
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(HTML)))
            self.end_headers(); self.wfile.write(HTML)
        elif u.path == "/api/search":
            v = parse_qs(u.query).get("query", [""])[0].strip()
            self.send_json(search(v) if v else [])
        elif m := re.fullmatch(r"/api/transcript/(\d+)", u.path):
            self.send_json(q("SELECT start, text FROM segs WHERE file_id=? ORDER BY start", (int(m[1]),)))
        elif m := re.fullmatch(r"/audio/(\d+)", u.path):
            self.audio(int(m[1]))
        else:
            self.send_error(404)

    def audio(self, fid):
        r = q("SELECT path FROM files WHERE id=?", (fid,))
        if not r: return self.send_error(404)
        p = pathlib.Path(r[0]["path"])
        if not p.exists(): return self.send_error(404)
        ctype = MIME.get(p.suffix.lower()) or mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        size = p.stat().st_size
        start, end = 0, size - 1
        rng = self.headers.get("Range")
        if rng and (m := re.fullmatch(r"bytes=(\d*)-(\d*)", rng)):
            if m[1]: start = int(m[1])
            if m[2]: end = min(int(m[2]), size - 1)
            if start > end: return self.send_error(416)
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        self.end_headers()
        try:
            with p.open("rb") as f:
                f.seek(start); left = end - start + 1
                while left > 0:
                    b = f.read(min(65536, left))
                    if not b: break
                    self.wfile.write(b); left -= len(b)
        except (BrokenPipeError, ConnectionResetError):
            pass

if __name__ == "__main__":
    print(f"http://{HOST}:{PORT}")
    ThreadingHTTPServer((HOST, PORT), H).serve_forever()
