#!/usr/bin/env python3
"""mp3フォルダを走査して文字起こしし、SQLite(FTS5 trigram)に保存する。"""
import os, sqlite3, time, pathlib
from faster_whisper import WhisperModel

ROOT = pathlib.Path(os.environ.get("RADIO_DIR", "/data/radio"))
DB = os.environ.get("RADIO_DB", "transcripts.db")
MODEL = os.environ.get("WHISPER_MODEL", "large-v3-turbo")
DEVICE = os.environ.get("WHISPER_DEVICE", "cpu")          # cuda も可
COMPUTE = os.environ.get("WHISPER_COMPUTE", "int8")       # GPUなら float16
SETTLE_SEC = 300  # 更新から5分以内のファイル(録音中)は無視

db = sqlite3.connect(DB)
db.executescript("""
CREATE TABLE IF NOT EXISTS files(
  id INTEGER PRIMARY KEY, path TEXT UNIQUE, mtime REAL, size INTEGER);
CREATE VIRTUAL TABLE IF NOT EXISTS segs USING fts5(
  text, file_id UNINDEXED, start UNINDEXED, tokenize='trigram');
""")

model = None
for p in sorted(ROOT.rglob("*.mp3")):
    st = p.stat()
    if time.time() - st.st_mtime < SETTLE_SEC:
        continue
    row = db.execute("SELECT mtime,size FROM files WHERE path=?", (str(p),)).fetchone()
    if row == (st.st_mtime, st.st_size):
        continue
    if model is None:
        model = WhisperModel(MODEL, device=DEVICE, compute_type=COMPUTE)
    print("transcribing:", p, flush=True)
    segments, _ = model.transcribe(str(p), language="ja", vad_filter=True)
    texts = [(s.text.strip(), s.start) for s in segments if s.text.strip()]
    db.execute("INSERT INTO files(path,mtime,size) VALUES(?,?,?) "
               "ON CONFLICT(path) DO UPDATE SET mtime=excluded.mtime, size=excluded.size",
               (str(p), st.st_mtime, st.st_size))
    fid = db.execute("SELECT id FROM files WHERE path=?", (str(p),)).fetchone()[0]
    db.execute("DELETE FROM segs WHERE file_id=?", (fid,))
    db.executemany("INSERT INTO segs(text,file_id,start) VALUES(?,?,?)",
                   [(t, fid, s) for t, s in texts])
    db.commit()
print("done")
