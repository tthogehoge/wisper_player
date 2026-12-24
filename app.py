#!/usr/bin/env python3
"""標準ライブラリのみの検索+再生サーバー(一人用・LAN内向け)。"""
import os, sqlite3, json, pathlib, re, mimetypes, time, signal, sys
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
import speaker, gpio_button, sync_file

def _parse_roots(env_val: str):
    """RADIO_DIR を : 区切りで複数ルートに。空要素は無視。後方互換で単一パスも可。"""
    parts = [p.strip() for p in env_val.replace(";", ":").split(":") if p.strip()]
    return [pathlib.Path(p) for p in (parts or ["/data/radio"])]

ROOTS = _parse_roots(os.environ.get("RADIO_DIR", "/data/radio"))  # indexer.py と同じ値にすること
DB = os.environ.get("RADIO_DB", "transcripts.db")
HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8000"))
# 再生位置の既定の保存先: db=サーバー(SQLite/SYNC_FILE) / browser=ブラウザのみ(localStorage)
# ブラウザ側でも切り替え可。browser のときこのプロセスは DB/SYNC_FILE に位置を書かない
_ps = os.environ.get("POSITION_STORE", "db").strip().lower()
POSITION_STORE = _ps if _ps in ("db", "browser") else "db"
# POSITION_STORE=browser のときのスピーカーの位置 (file_id, pos, updated)。このプロセス内だけで保持
_local_now = None
# 設定時のみ POST /api/transcript で X-API-Key を要求(空なら認証なし)
TRANSCRIPT_API_KEY = os.environ.get("TRANSCRIPT_API_KEY", "").strip()
# リモート文字起こしの割当リース秒(期限切れで再割当可)
CLAIM_LEASE_SEC = int(os.environ.get("CLAIM_LEASE_SEC", "18000"))
# 割当優先: パス/ファイル名に含まれる文字列。先に書いたほど優先。区切りは , ; |
# 例: CLAIM_PRIORITY=ハライチ,ターン,ニュース
CLAIM_PRIORITY = [p.strip() for p in re.split(r"[,;|]", os.environ.get("CLAIM_PRIORITY", "")) if p.strip()]
EXTS = {e.strip().lower() for e in os.environ.get(
    "RADIO_EXTS", ".mp3,.m4a,.mp4,.aac,.wav,.flac,.ogg,.opus,.mkv,.webm").split(",")}
RECORDING_SEC = 300
HTML = (pathlib.Path(__file__).parent / "index.html").read_bytes()
MIME = {".m4a": "audio/mp4", ".mp4": "video/mp4", ".aac": "audio/aac",
        ".opus": "audio/ogg", ".flac": "audio/flac", ".mkv": "video/x-matroska"}

def ensure_schema(con):
    con.executescript("""
    CREATE TABLE IF NOT EXISTS files(
      id INTEGER PRIMARY KEY, path TEXT UNIQUE, mtime REAL, size INTEGER);
    CREATE VIRTUAL TABLE IF NOT EXISTS segs USING fts5(
      text, file_id UNINDEXED, start UNINDEXED, tokenize='trigram');
    CREATE TABLE IF NOT EXISTS progress(
      file_id INTEGER PRIMARY KEY, pos REAL, updated REAL);
    CREATE TABLE IF NOT EXISTS now_playing(
      id INTEGER PRIMARY KEY CHECK(id=1),
      file_id INTEGER NOT NULL,
      pos REAL NOT NULL,
      updated REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS summaries(
      file_id INTEGER PRIMARY KEY,
      text TEXT NOT NULL,
      src_hash TEXT NOT NULL,
      updated REAL NOT NULL);
    """)
    cols = [r[1] for r in con.execute("PRAGMA table_info(files)")]
    if "done" not in cols:  # 旧版DBは文字起こし済みのものだけ登録されていた
        con.execute("ALTER TABLE files ADD COLUMN done INTEGER NOT NULL DEFAULT 0")
        con.execute("UPDATE files SET done=1")
    if "claim_until" not in cols:
        con.execute("ALTER TABLE files ADD COLUMN claim_until REAL")
    con.commit()

def q(sql, args=()):
    con = sqlite3.connect(DB); con.row_factory = sqlite3.Row
    try: return [dict(r) for r in con.execute(sql, args).fetchall()]
    finally: con.close()

def w(sql, args=()):
    con = sqlite3.connect(DB)
    try:
        con.execute(sql, args); con.commit()
    finally:
        con.close()

_c = sqlite3.connect(DB); ensure_schema(_c); _c.close()

_last_scan = 0.0
def scan():
    """各ルートフォルダ内の新規/変更ファイルを一覧用に登録する(文字起こし前でもOK)。"""
    global _last_scan
    if time.time() - _last_scan < 10:
        return
    roots = [r for r in ROOTS if r.is_dir()]
    if not roots:
        return
    _last_scan = time.time()
    con = sqlite3.connect(DB)
    try:
        ex = {r[0]: (r[1], r[2]) for r in con.execute("SELECT path,mtime,size FROM files")}
        for root in roots:
            for p in root.rglob("*"):
                if not (p.is_file() and p.suffix.lower() in EXTS):
                    continue
                st = p.stat(); k = str(p)
                if k not in ex:
                    con.execute("INSERT INTO files(path,mtime,size,done) VALUES(?,?,?,0)",
                                (k, st.st_mtime, st.st_size))
                elif ex[k] != (st.st_mtime, st.st_size):
                    con.execute("UPDATE files SET mtime=?, size=?, done=0 WHERE path=?",
                                (st.st_mtime, st.st_size, k))
        con.commit()
    finally:
        con.close()

def order_key(path, mtime):
    name = pathlib.Path(path).name
    m = re.search(r"(?<!\d)(20\d{12})(?!\d)", name)
    ts = m[1] if m else time.strftime("%Y%m%d%H%M%S", time.localtime(mtime))
    return (ts, name)

def fmt_ts(ts):
    return f"{ts[0:4]}-{ts[4:6]}-{ts[6:8]} {ts[8:10]}:{ts[10:12]}"

def rel_under_roots(path):
    """RADIO_DIR 配下の表示用パス(posix)。

    複数ルート(例: radio:podcast)でもルート名を残す。
    podcast/ep.mp3 → relative_to(podcast)=ep.mp3 だと
    フィルタ podcast/ が効かないため、常に root 名を前置する。
    """
    p = pathlib.Path(path)
    candidates = [p]
    if not p.is_absolute():
        for root in ROOTS:
            candidates.append(root / p)

    def try_rel(rp, root):
        try:
            root_r = root.resolve()
        except OSError:
            root_r = root
        try:
            rp_r = rp.resolve() if rp.exists() else rp
        except OSError:
            rp_r = rp
        try:
            inner = rp_r.relative_to(root_r).as_posix()
        except ValueError:
            try:
                inner = rp.relative_to(root).as_posix()
            except ValueError:
                return None
        # RADIO_DIR に書いた成分(最後の名前)を先頭に付ける
        label = root.name or root.as_posix().rstrip("/") or "root"
        if inner in (".", ""):
            return label
        return f"{label}/{inner}"

    for cand in candidates:
        for root in ROOTS:
            got = try_rel(cand, root)
            if got is not None:
                return got
        try:
            s = (cand.resolve() if cand.exists() else cand).as_posix()
        except OSError:
            s = cand.as_posix()
        if "/" in s:
            return s
    return p.as_posix()

def file_list():
    scan()
    pull_sync()
    rows = q("""SELECT f.id, f.path, f.mtime, f.done, p.pos FROM files f
                LEFT JOIN progress p ON p.file_id=f.id""")
    rows = [r for r in rows if pathlib.Path(r["path"]).exists()]
    rows.sort(key=lambda r: order_key(r["path"], r["mtime"]), reverse=True)
    out = []
    for r in rows:
        ts, name = order_key(r["path"], r["mtime"])
        out.append({"id": r["id"], "name": name, "rel": rel_under_roots(r["path"]),
                    "ts": fmt_ts(ts), "pos": 0 if POSITION_STORE == "browser" else r["pos"] or 0,
                    "done": bool(r["done"]),
                    "recording": time.time() - r["mtime"] < RECORDING_SEC})
    return out

def next_file(fid):
    scan()
    rows = [r for r in q("SELECT id, path, mtime FROM files")
            if pathlib.Path(r["path"]).exists() and time.time() - r["mtime"] >= RECORDING_SEC]
    rows.sort(key=lambda r: order_key(r["path"], r["mtime"]))
    ids = [r["id"] for r in rows]
    if fid in ids:
        i = ids.index(fid)
        return None if i + 1 >= len(ids) else {"id": rows[i+1]["id"], "name": pathlib.Path(rows[i+1]["path"]).name}
    cur = q("SELECT path, mtime FROM files WHERE id=?", (fid,))
    if not cur: return None
    k = order_key(cur[0]["path"], cur[0]["mtime"])
    for r in rows:
        if order_key(r["path"], r["mtime"]) > k:
            return {"id": r["id"], "name": pathlib.Path(r["path"]).name}
    return None

def parse_name_filter(s):
    """ファイル名/パスフィルタ。クライアント(index.html)の parseNameFilter と同等。

    & = AND、| = OR、空白 = 語の AND。括弧は無視。
    戻り値: andClauses（各要素は orAlts、各 orAlt は小文字の語リスト）or None。
    """
    s = (s or "").strip()
    if not s:
        return None
    s = re.sub(r"[()（）]", " ", s)
    and_clauses = []
    for part in re.split(r"&+", s):
        part = part.strip()
        if not part:
            continue
        or_alts = []
        for g in part.split("|"):
            words = [t.lower() for t in g.strip().split() if t]
            if words:
                or_alts.append(words)
        if or_alts:
            and_clauses.append(or_alts)
    return and_clauses or None


def match_name_filter(haystack, and_clauses):
    """haystack(小文字の path/name) が and_clauses を満たすか。"""
    if not and_clauses:
        return True
    n = haystack.lower()
    return all(
        any(all(t in n for t in words) for words in or_alts)
        for or_alts in and_clauses
    )


def search(query, limit=500, name_filter=None):
    """本文検索。ヒットは日時の古い順(同一ファイル内は再生位置順)で返す。

    ORDER BY rank のままだと関連度順、LIKE 側は ORDER BY 無しで登録順(ファイル検索順)になり、
    連続再生キュー(listQueue)も古い順にならないため、最後に order_key で並べ替える。

    name_filter があるときは「先にファイルを絞り、その中だけ本文検索」する。
    （本文ヒット上位から後段フィルタすると、絞り込み対象のファイルが上位に居ないとき0件になる）
    """
    groups = parse_name_filter(name_filter)
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    try:
        file_clause = ""
        if groups:
            ids = []
            for f in con.execute("SELECT id, path FROM files"):
                name = pathlib.Path(f["path"]).name
                rel = rel_under_roots(f["path"])
                hay = (str(rel or "") + "/" + name).replace("\\", "/").lower()
                if match_name_filter(hay, groups):
                    ids.append(f["id"])
            if not ids:
                return []
            # ホスト変数上限(既定999)を避けるため TEMP に載せて JOIN
            con.execute("CREATE TEMP TABLE _nf_ids(id INTEGER PRIMARY KEY)")
            con.executemany("INSERT INTO _nf_ids(id) VALUES (?)", [(i,) for i in ids])
            file_clause = " AND f.id IN (SELECT id FROM _nf_ids)"

        if len(query) >= 3:
            sql = f"""SELECT f.id, f.path, f.mtime, s.start,
                        snippet(segs,0,'<mark>','</mark>','…',12) AS snip
                        FROM segs s JOIN files f ON f.id=s.file_id
                        WHERE segs MATCH ?{file_clause}
                        ORDER BY rank LIMIT ?"""
            rows = [dict(r) for r in con.execute(
                sql, ('"' + query.replace('"', '""') + '"', limit)).fetchall()]
        else:
            # LIKE は rank が無いので多めに取ってから日時順で切る
            sql = f"""SELECT f.id, f.path, f.mtime, s.start, s.text AS snip
                        FROM segs s JOIN files f ON f.id=s.file_id
                        WHERE s.text LIKE ?{file_clause}
                        LIMIT 5000"""
            rows = [dict(r) for r in con.execute(sql, (f"%{query}%",)).fetchall()]
    finally:
        con.close()

    rows.sort(key=lambda r: (order_key(r["path"], r["mtime"]), r["start"] or 0))
    rows = rows[:limit]
    for r in rows:
        r["name"] = pathlib.Path(r["path"]).name
        r["rel"] = rel_under_roots(r["path"])
        del r["path"], r["mtime"]
    return rows


def _audio_path(fid):
    """id → 実在する音声ファイルの絶対パス(無ければ None)。"""
    r = q("SELECT path FROM files WHERE id=?", (fid,))
    if not r:
        return None
    p = pathlib.Path(r[0]["path"])
    return str(p.resolve()) if p.is_file() else None

def _save_progress(fid, pos, stopped=False, updated=None):
    """ファイル別の再生位置(progress)と、全クライアント共通の「いま再生中」(now_playing)を同時に保存。

    updated を指定するのは同期ファイルから取り込むときだけ(そのときは書き戻さない)。
    POSITION_STORE=browser のときは DB・SYNC_FILE に書かず、プロセス内にだけ保持する。
    """
    global _local_now
    if POSITION_STORE == "browser":
        _local_now = (int(fid), float(pos), time.time())
        return
    fid, pos = int(fid), float(pos)
    ts = time.time() if updated is None else updated
    con = sqlite3.connect(DB, timeout=30)
    try:
        con.execute("""INSERT INTO progress(file_id,pos,updated) VALUES(?,?,?)
                       ON CONFLICT(file_id) DO UPDATE SET pos=excluded.pos, updated=excluded.updated""",
                    (fid, pos, ts))
        con.execute("""INSERT INTO now_playing(id,file_id,pos,updated) VALUES(1,?,?,?)
                       ON CONFLICT(id) DO UPDATE SET file_id=excluded.file_id, pos=excluded.pos,
                                                     updated=excluded.updated""", (fid, pos, ts))
        con.commit()
    finally:
        con.close()
    if updated is None:
        r = q("SELECT path FROM files WHERE id=?", (fid,))
        if r:
            sync_file.record(pathlib.Path(r[0]["path"]).name, pos, ts, stopped)

def pull_sync():
    """同期ファイルの位置がこちらの記録より新しければ取り込む。"""
    if POSITION_STORE == "browser":
        return
    e = sync_file.load()
    if not e:
        return
    last = q("""SELECT MAX(updated) AS u FROM
                (SELECT updated FROM progress UNION ALL SELECT updated FROM now_playing)""")
    if e["updated"] <= (last[0]["u"] or 0):
        return
    scan()
    files = [(r["id"], pathlib.Path(r["path"])) for r in q("SELECT id, path FROM files")]
    files = [(i, p.name) for i, p in files if p.exists()]
    # ファイル名の一致を優先し、無ければ14桁日時が一致するもの(端末間で名前が違う場合)
    hit = next((i for i, n in files if n == e["name"]), None)
    if hit is None and e["key"]:
        hit = next((i for i, n in files if sync_file.key_of(n) == e["key"]), None)
    if hit is not None:
        _save_progress(hit, max(0.0, e["pos"]), updated=e["updated"])

def _newer_than(since):
    """since より後に他の端末で更新された「いま再生中」(無ければ None)。"""
    if POSITION_STORE == "browser":  # 共有 DB の位置には追従しない
        return None
    pull_sync()
    r = q("SELECT file_id AS id, pos, updated FROM now_playing")
    return r[0] if r and r[0]["updated"] > since else None

def now_playing():
    """サーバーが保持する「いま再生中のファイルと位置」。どのブラウザからでも同じ値を返す。
    未記録(旧DB)のときは、最後に位置を保存したファイルで代用する。
    POSITION_STORE=browser のときは DB を読まず、このプロセスのスピーカーの位置だけを返す。"""
    if POSITION_STORE == "browser":
        if not _local_now:
            return None
        fid, pos, updated = _local_now
        path = _audio_path(fid)
        return {"id": fid, "name": pathlib.Path(path).name, "pos": pos,
                "updated": updated} if path else None
    pull_sync()
    rows = q("""SELECT f.id, f.path, n.pos, n.updated FROM now_playing n
                JOIN files f ON f.id=n.file_id""")
    if not rows:
        rows = q("""SELECT f.id, f.path, p.pos, p.updated FROM progress p
                    JOIN files f ON f.id=p.file_id ORDER BY p.updated DESC LIMIT 1""")
    if not rows or not pathlib.Path(rows[0]["path"]).exists():
        return None
    r = rows[0]
    return {"id": r["id"], "name": pathlib.Path(r["path"]).name,
            "pos": r["pos"] or 0, "updated": r["updated"]}

def _speaker_next(fid):
    n = next_file(fid)
    return {"id": n["id"], "start": 0.0} if n else None

# サーバー側スピーカー出力(mpv)。mpv が無い/SPEAKER_ENABLE=0 のときは UI に出ない
SPEAKER = speaker.Speaker(_audio_path, _save_progress, _speaker_next, _newer_than)

def toggle_play():
    """GPIO ボタン等から呼ぶ再生/一時停止。再生中(一時停止中を含む)なら切替、
    停止中なら「いま再生中」として保持されているファイルを保存位置から再生する。"""
    try:
        if SPEAKER.status()["id"] is not None:
            SPEAKER.pause()
            return
        n = now_playing()
        if n:
            SPEAKER.play(n["id"], n["pos"] or 0)
    except speaker.SpeakerError as e:
        print("speaker:", e, flush=True)

def _api_key_ok(headers) -> bool:
    if not TRANSCRIPT_API_KEY:
        return True
    return headers.get("X-API-Key", "") == TRANSCRIPT_API_KEY

def _claim_priority_rank(path: str):
    """CLAIM_PRIORITY の何番目にヒットするか。未ヒットは末尾。小さいほど優先。"""
    if not CLAIM_PRIORITY:
        return 0, None
    s = path.casefold()
    name = pathlib.Path(path).name.casefold()
    for i, key in enumerate(CLAIM_PRIORITY):
        k = key.casefold()
        if k in s or k in name:
            return i, key
    return len(CLAIM_PRIORITY), None

def claim_one():
    """未処理ファイルを1件リースして返す。無い場合 (None, remaining)。
    CLAIM_PRIORITY に書かれた文字列をパス/名前に含むものを先に割当(左ほど優先)。
    同一優先度内は mtime 昇順(古い順)。
    """
    scan()
    now = time.time()
    settle = now - RECORDING_SEC
    lease_until = now + CLAIM_LEASE_SEC
    con = sqlite3.connect(DB, timeout=60)
    try:
        ensure_schema(con)
        con.isolation_level = None
        con.execute("BEGIN IMMEDIATE")
        rows = con.execute(
            """SELECT id, path, mtime, size FROM files
               WHERE done=0 AND mtime<=?
                 AND (claim_until IS NULL OR claim_until<?)
               ORDER BY mtime ASC""",
            (settle, now)).fetchall()
        candidates = []
        for rid, path, mtime, size in rows:
            if pathlib.Path(path).is_file():
                rank, key = _claim_priority_rank(path)
                candidates.append((rank, mtime, rid, path, size, key))
        candidates.sort(key=lambda t: (t[0], t[1], t[2]))
        if not candidates:
            remaining = con.execute(
                "SELECT COUNT(*) FROM files WHERE done=0 AND mtime<=?",
                (settle,)).fetchone()[0]
            con.execute("COMMIT")
            return None, int(remaining)
        rank, mtime, rid, path, size, pkey = candidates[0]
        con.execute("UPDATE files SET claim_until=? WHERE id=?", (lease_until, rid))
        remaining = con.execute(
            """SELECT COUNT(*) FROM files
               WHERE done=0 AND mtime<=? AND id!=?
                 AND (claim_until IS NULL OR claim_until<?)""",
            (settle, rid, now)).fetchone()[0]
        in_progress = con.execute(
            """SELECT COUNT(*) FROM files
               WHERE done=0 AND mtime<=? AND id!=? AND claim_until>=?""",
            (settle, rid, now)).fetchone()[0]
        con.execute("COMMIT")
        return {
            "id": rid,
            "name": pathlib.Path(path).name,
            "mtime": mtime,
            "size": size,
            "audio": f"/audio/{rid}",
            "claim_until": lease_until,
            "remaining": int(remaining),
            "in_progress": int(in_progress),
            "priority": pkey,
        }, int(remaining)
    except Exception:
        try:
            con.execute("ROLLBACK")
        except Exception:
            pass
        raise
    finally:
        con.close()

def release_claim(fid: int) -> bool:
    """失敗時など、割当を解除して他ワーカーが取れるようにする。"""
    con = sqlite3.connect(DB, timeout=30)
    try:
        ensure_schema(con)
        cur = con.execute(
            "UPDATE files SET claim_until=NULL WHERE id=? AND done=0", (fid,))
        con.commit()
        return cur.rowcount > 0
    finally:
        con.close()

class H(BaseHTTPRequestHandler):
    def _safe_write(self, body: bytes = b""):
        """クライアント切断は無視(Broken pipe のトレースを出さない)。"""
        try:
            if body:
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def send_json(self, obj, code=200):
        b = json.dumps(obj, ensure_ascii=False).encode()
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self._safe_write(b)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/":
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(HTML)))
                self.end_headers()
                self._safe_write(HTML)
            except (BrokenPipeError, ConnectionResetError):
                pass
        elif u.path == "/api/config":
            self.send_json({"positionStore": POSITION_STORE})
        elif u.path == "/api/search":
            qs = parse_qs(u.query)
            v = qs.get("query", [""])[0].strip()
            nf = qs.get("nf", [""])[0]
            self.send_json(search(v, name_filter=nf) if v else [])
        elif u.path == "/api/files":
            self.send_json(file_list())
        elif u.path == "/api/now":
            self.send_json(now_playing())
        elif u.path == "/api/recent":
            rows = q("""SELECT f.id, f.path, p.pos FROM progress p
                        JOIN files f ON f.id=p.file_id
                        ORDER BY p.updated DESC LIMIT 10""") if POSITION_STORE != "browser" else []
            for r in rows:
                r["name"] = pathlib.Path(r["path"]).name; del r["path"]
            self.send_json(rows)
        elif u.path == "/api/speaker/status":
            st = SPEAKER.status()
            if st["id"] is None:
                st["now"] = now_playing()  # 停止中は、サーバーが保持している「いま再生中」(ファイルと位置)も返す
            self.send_json(st)
        elif u.path == "/api/speaker/devices":
            self.speaker_call(SPEAKER.devices)
        elif m := re.fullmatch(r"/api/next/(\d+)", u.path):
            self.send_json(next_file(int(m[1])))
        elif m := re.fullmatch(r"/api/transcript/(\d+)", u.path):
            self.send_json(q("SELECT start, text FROM segs WHERE file_id=? ORDER BY start", (int(m[1]),)))
        elif m := re.fullmatch(r"/api/summary/(\d+)", u.path):
            rows = q("SELECT text, updated FROM summaries WHERE file_id=?", (int(m[1]),))
            self.send_json(rows[0] if rows else None)
        elif m := re.fullmatch(r"/audio/(\d+)", u.path):
            self.audio(int(m[1]))
        else:
            self.send_error(404)

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/api/progress":
            try:
                n = int(self.headers.get("Content-Length", 0))
                d = json.loads(self.rfile.read(n))
                _save_progress(d["id"], d["pos"], bool(d.get("stop")))
            except Exception:
                return self.send_error(400)
            try:
                self.send_response(204); self.end_headers()
            except (BrokenPipeError, ConnectionResetError):
                pass
        elif path.startswith("/api/speaker/"):
            self.handle_speaker(path[len("/api/speaker/"):])
        elif path == "/api/claim":
            self.handle_claim()
        elif path == "/api/release":
            self.handle_release()
        elif path == "/api/transcript":
            self.ingest_transcript()
        else:
            self.send_error(404)

    def speaker_call(self, fn, *args, **kw):
        try:
            res = fn(*args, **kw)
        except speaker.SpeakerError as e:
            return self.send_json({"ok": False, "error": str(e)}, 503)
        self.send_json(res if isinstance(res, dict) else {"ok": True})

    def handle_speaker(self, action):
        """サーバーのスピーカー操作。play/pause/seek/stop/set(volume,device,compress,auto)。"""
        try:
            n = int(self.headers.get("Content-Length", 0))
            d = json.loads(self.rfile.read(n)) if n else {}
            if not isinstance(d, dict):
                raise ValueError
        except Exception:
            return self.send_error(400)
        try:
            if action == "play":
                queue = d.get("queue")
                if queue is not None:
                    queue = [{"id": int(x["id"]), "start": float(x.get("start") or 0)} for x in queue]
                args = (int(d["id"]), float(d.get("start") or 0))
                kw = {"queue": queue, "compress": d.get("compress"), "auto": d.get("auto")}
            elif action == "pause":
                args, kw = (), {"paused": d.get("paused")}
            elif action == "seek":
                args, kw = (float(d["pos"]),), {}
            elif action == "stop":
                args, kw = (), {}
            elif action == "set":
                args, kw = (), {k: d[k] for k in ("volume", "device", "compress", "auto") if k in d}
            else:
                return self.send_error(404)
        except (KeyError, TypeError, ValueError):
            return self.send_error(400)
        fn = {"play": SPEAKER.play, "pause": SPEAKER.pause, "seek": SPEAKER.seek,
              "stop": SPEAKER.stop, "set": SPEAKER.configure}[action]
        self.speaker_call(fn, *args, **kw)

    def handle_claim(self):
        """未処理1件を割当。JSON: {id,name,mtime,size,audio,claim_until,remaining,in_progress}
        無い場合は {ok:false, remaining, in_progress}。
        """
        if not _api_key_ok(self.headers):
            return self.send_error(401)
        try:
            job, remaining = claim_one()
        except Exception as e:
            print("claim error:", e, flush=True)
            return self.send_error(500)
        if not job:
            now = time.time()
            settle = now - RECORDING_SEC
            in_prog = q(
                """SELECT COUNT(*) AS c FROM files
                   WHERE done=0 AND mtime<=? AND claim_until>=?""",
                (settle, now))
            self.send_json({
                "ok": False,
                "remaining": remaining,
                "in_progress": int(in_prog[0]["c"]) if in_prog else 0,
            })
            return
        job["ok"] = True
        self.send_json(job)

    def handle_release(self):
        if not _api_key_ok(self.headers):
            return self.send_error(401)
        try:
            n = int(self.headers.get("Content-Length", 0))
            d = json.loads(self.rfile.read(n)) if n else {}
            fid = int(d["id"])
        except Exception:
            return self.send_error(400)
        ok = release_claim(fid)
        self.send_json({"ok": ok, "id": fid})

    def ingest_transcript(self):
        """文字起こし結果の取込。
        JSON: {id, segments:[{text,start},...]} 推奨
        互換: {path, mtime?, size?, segments:[...]}
        TRANSCRIPT_API_KEY 設定時は X-API-Key 必須。
        """
        if not _api_key_ok(self.headers):
            return self.send_error(401)
        try:
            n = int(self.headers.get("Content-Length", 0))
            if n <= 0 or n > 50 * 1024 * 1024:
                return self.send_error(400)
            d = json.loads(self.rfile.read(n))
            segs = d.get("segments") or []
            if not isinstance(segs, list):
                return self.send_error(400)
            texts = []
            for s in segs:
                t = (s.get("text") or "").strip()
                if not t:
                    continue
                texts.append((t, float(s.get("start", 0))))
            fid = d.get("id")
            path = None
            mtime = float(d["mtime"]) if d.get("mtime") is not None else None
            size = int(d["size"]) if d.get("size") is not None else None
            if fid is not None:
                fid = int(fid)
            elif d.get("path"):
                path = str(d["path"]).strip()
                if not path:
                    return self.send_error(400)
            else:
                return self.send_error(400)
        except Exception:
            return self.send_error(400)
        con = sqlite3.connect(DB, timeout=60)
        try:
            ensure_schema(con)
            if fid is not None:
                row = con.execute(
                    "SELECT path, mtime, size FROM files WHERE id=?", (fid,)).fetchone()
                if not row:
                    return self.send_error(404)
                path, db_mtime, db_size = row[0], row[1], row[2]
                if mtime is None:
                    mtime = db_mtime
                if size is None:
                    size = db_size or 0
                con.execute(
                    "UPDATE files SET mtime=?, size=?, done=1, claim_until=NULL WHERE id=?",
                    (mtime, size, fid))
            else:
                if mtime is None or size is None:
                    p = pathlib.Path(path)
                    if p.is_file():
                        st = p.stat()
                        if mtime is None:
                            mtime = st.st_mtime
                        if size is None:
                            size = st.st_size
                if mtime is None:
                    mtime = time.time()
                if size is None:
                    size = 0
                con.execute(
                    "INSERT INTO files(path,mtime,size,done) VALUES(?,?,?,1) "
                    "ON CONFLICT(path) DO UPDATE SET mtime=excluded.mtime, "
                    "size=excluded.size, done=1, claim_until=NULL",
                    (path, mtime, size))
                fid = con.execute("SELECT id FROM files WHERE path=?", (path,)).fetchone()[0]
            con.execute("DELETE FROM segs WHERE file_id=?", (fid,))
            con.executemany(
                "INSERT INTO segs(text,file_id,start) VALUES(?,?,?)",
                [(t, fid, s) for t, s in texts])
            con.commit()
        finally:
            con.close()
        self.send_json({"ok": True, "id": fid, "segments": len(texts)})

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
    roots_s = ":".join(str(r) for r in ROOTS)
    print(f"http://{HOST}:{PORT}  (RADIO_DIR={roots_s}, DB={DB})")
    if speaker.available():
        print("speaker: mpv 出力を利用可能")
    # SIGTERM でも atexit を走らせ、常駐 mpv を確実に終了させる
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    gpio_button.setup(toggle_play)
    ThreadingHTTPServer((HOST, PORT), H).serve_forever()
