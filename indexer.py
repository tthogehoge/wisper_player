#!/usr/bin/env python3
"""音声/動画フォルダを走査して文字起こしし、SQLite(FTS5 trigram)に保存する。"""
import os, sqlite3, time, pathlib
from faster_whisper import WhisperModel

def _parse_roots(env_val: str):
    parts = [p.strip() for p in env_val.replace(";", ":").split(":") if p.strip()]
    return [pathlib.Path(p) for p in (parts or ["/data/radio"])]

ROOTS = _parse_roots(os.environ.get("RADIO_DIR", "/data/radio"))
DB = os.environ.get("RADIO_DB", "transcripts.db")
MODEL = os.environ.get("WHISPER_MODEL", "large-v3-turbo")
DEVICE = os.environ.get("WHISPER_DEVICE", "cpu")
COMPUTE = os.environ.get("WHISPER_COMPUTE", "int8")
EXTS = {e.strip().lower() for e in os.environ.get(
    "RADIO_EXTS", ".mp3,.m4a,.mp4,.aac,.wav,.flac,.ogg,.opus,.mkv,.webm").split(",")}
SETTLE_SEC = 300

def ensure_schema(con):
    con.executescript("""
    CREATE TABLE IF NOT EXISTS files(
      id INTEGER PRIMARY KEY, path TEXT UNIQUE, mtime REAL, size INTEGER);
    CREATE VIRTUAL TABLE IF NOT EXISTS segs USING fts5(
      text, file_id UNINDEXED, start UNINDEXED, tokenize='trigram');
    CREATE TABLE IF NOT EXISTS progress(
      file_id INTEGER PRIMARY KEY, pos REAL, updated REAL);
    """)
    cols = [r[1] for r in con.execute("PRAGMA table_info(files)")]
    if "done" not in cols:  # 旧版DBは文字起こし済みのものだけ登録されていた
        con.execute("ALTER TABLE files ADD COLUMN done INTEGER NOT NULL DEFAULT 0")
        con.execute("UPDATE files SET done=1")
    con.commit()

db = sqlite3.connect(DB)
ensure_schema(db)

targets = sorted(
    p for root in ROOTS if root.is_dir()
    for p in root.rglob("*") if p.is_file() and p.suffix.lower() in EXTS
)
model = None
for p in targets:
    st = p.stat()
    if time.time() - st.st_mtime < SETTLE_SEC:
        continue
    row = db.execute("SELECT mtime,size,done FROM files WHERE path=?", (str(p),)).fetchone()
    if row and row[0] == st.st_mtime and row[1] == st.st_size and row[2] == 1:
        continue
    try:
        if model is None:
            model = WhisperModel(MODEL, device=DEVICE, compute_type=COMPUTE)
        print("transcribing:", p, flush=True)
        segments, _ = model.transcribe(str(p), language="ja", vad_filter=True)
        texts = [(s.text.strip(), s.start) for s in segments if s.text.strip()]
    except Exception as e:
        print("FAILED:", p, e, flush=True)
        continue
    db.execute("INSERT INTO files(path,mtime,size,done) VALUES(?,?,?,1) "
               "ON CONFLICT(path) DO UPDATE SET mtime=excluded.mtime, size=excluded.size, done=1",
               (str(p), st.st_mtime, st.st_size))
    fid = db.execute("SELECT id FROM files WHERE path=?", (str(p),)).fetchone()[0]
    db.execute("DELETE FROM segs WHERE file_id=?", (fid,))
    db.executemany("INSERT INTO segs(text,file_id,start) VALUES(?,?,?)",
                   [(t, fid, s) for t, s in texts])
    db.commit()
print("done")
