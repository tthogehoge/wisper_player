#!/usr/bin/env python3
"""文字起こし済みファイルを要約して SQLite に保存する(indexer と同様のバッチ)。

OpenAI 互換 Chat Completions API を呼ぶ(追加依存なし)。
Ollama 例:
  export SUMMARY_API_BASE=http://127.0.0.1:11434/v1
  export SUMMARY_MODEL=qwen2.5:7b
  export SUMMARY_API_KEY=ollama
  python summarizer.py

OpenAI 例:
  export SUMMARY_API_BASE=https://api.openai.com/v1
  export SUMMARY_API_KEY=sk-...
  export SUMMARY_MODEL=gpt-4o-mini
  python summarizer.py
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
import urllib.error
import urllib.request

DB = os.environ.get("RADIO_DB", "transcripts.db")
API_BASE = os.environ.get("SUMMARY_API_BASE", "http://127.0.0.1:11434/v1").rstrip("/")
API_KEY = os.environ.get("SUMMARY_API_KEY", "ollama")
MODEL = os.environ.get("SUMMARY_MODEL", "qwen2.5:7b")
MAX_CHARS = int(os.environ.get("SUMMARY_MAX_CHARS", "24000"))
TIMEOUT = int(os.environ.get("SUMMARY_TIMEOUT", "300"))

SYSTEM = (
    "あなたは日本語のラジオ・ポッドキャスト文字起こしの要約者です。"
    "番組の内容を、箇条書き中心で簡潔にまとめてください。"
    "事実と話題の流れを残し、冗長な相槌や繰り返しは省略します。"
    "出力は日本語のみ。前置きや「要約すると」などの枕詞は不要です。"
)


def ensure_schema(con: sqlite3.Connection) -> None:
    con.executescript("""
    CREATE TABLE IF NOT EXISTS files(
      id INTEGER PRIMARY KEY, path TEXT UNIQUE, mtime REAL, size INTEGER);
    CREATE VIRTUAL TABLE IF NOT EXISTS segs USING fts5(
      text, file_id UNINDEXED, start UNINDEXED, tokenize='trigram');
    CREATE TABLE IF NOT EXISTS progress(
      file_id INTEGER PRIMARY KEY, pos REAL, updated REAL);
    CREATE TABLE IF NOT EXISTS summaries(
      file_id INTEGER PRIMARY KEY,
      text TEXT NOT NULL,
      src_hash TEXT NOT NULL,
      updated REAL NOT NULL);
    """)
    cols = [r[1] for r in con.execute("PRAGMA table_info(files)")]
    if "done" not in cols:
        con.execute("ALTER TABLE files ADD COLUMN done INTEGER NOT NULL DEFAULT 0")
        con.execute("UPDATE files SET done=1")
    con.commit()


def transcript_blob(con: sqlite3.Connection, fid: int) -> tuple[str, str]:
    rows = con.execute(
        "SELECT text FROM segs WHERE file_id=? ORDER BY start", (fid,)
    ).fetchall()
    texts = [r[0].strip() for r in rows if r[0] and r[0].strip()]
    full = "\n".join(texts)
    h = hashlib.sha1(full.encode("utf-8")).hexdigest()
    return full, h


def clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    head = limit // 2
    tail = limit - head - 40
    return text[:head] + "\n\n…(中略)…\n\n" + text[-tail:]


def chat(text: str) -> str:
    body = {
        "model": MODEL,
        "temperature": 0.3,
        "messages": [
            {"role": "system", "content": SYSTEM},
            {
                "role": "user",
                "content": "次の文字起こしを要約してください。\n\n" + clip(text, MAX_CHARS),
            },
        ],
    }
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        API_BASE + "/chat/completions",
        data=data,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {API_KEY}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        resp = json.loads(r.read().decode("utf-8"))
    try:
        out = resp["choices"][0]["message"]["content"].strip()
    except (KeyError, IndexError, TypeError) as e:
        raise RuntimeError(f"unexpected API response: {resp!r}") from e
    if not out:
        raise RuntimeError("empty summary")
    return out


def main() -> None:
    db = sqlite3.connect(DB)
    ensure_schema(db)
    rows = db.execute(
        "SELECT id, path FROM files WHERE done=1 ORDER BY id"
    ).fetchall()
    n_ok = n_skip = n_fail = 0
    for fid, path in rows:
        full, h = transcript_blob(db, fid)
        if not full:
            n_skip += 1
            continue
        prev = db.execute(
            "SELECT src_hash FROM summaries WHERE file_id=?", (fid,)
        ).fetchone()
        if prev and prev[0] == h:
            n_skip += 1
            continue
        print(f"summarizing: {path}", flush=True)
        try:
            summary = chat(full)
        except Exception as e:
            print(f"FAILED: {path} {e}", flush=True)
            n_fail += 1
            continue
        db.execute(
            """INSERT INTO summaries(file_id, text, src_hash, updated)
               VALUES(?,?,?,strftime('%s','now'))
               ON CONFLICT(file_id) DO UPDATE SET
                 text=excluded.text, src_hash=excluded.src_hash, updated=excluded.updated""",
            (fid, summary, h),
        )
        db.commit()
        n_ok += 1
    print(f"done summarized={n_ok} skipped={n_skip} failed={n_fail}", flush=True)
    if n_fail:
        sys.exit(1)


if __name__ == "__main__":
    main()
