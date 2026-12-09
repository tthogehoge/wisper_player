#!/usr/bin/env python3
"""他PCで文字起こしし、結果を app.py の POST /api/transcript へ送る。

app.py 側と同じ RADIO_DIR パス文字列でファイルを参照できること
(NFS/SMB 共有、または PATH_MAP で置換)。

  export APP_URL=http://192.168.1.10:8000
  export RADIO_DIR=/data/radio          # このPCから見えるパス
  # export PATH_MAP=/mnt/radio:/data/radio   # 送る path を置換する場合
  # export TRANSCRIPT_API_KEY=secret
  python remote_index.py
"""
import os, sys, json, time, pathlib, urllib.request, urllib.error
from faster_whisper import WhisperModel

def _parse_roots(env_val: str):
    parts = [p.strip() for p in env_val.replace(";", ":").split(":") if p.strip()]
    return [pathlib.Path(p) for p in (parts or ["/data/radio"])]

ROOTS = _parse_roots(os.environ.get("RADIO_DIR", "/data/radio"))
APP_URL = os.environ.get("APP_URL", "http://127.0.0.1:8000").rstrip("/")
API_KEY = os.environ.get("TRANSCRIPT_API_KEY", "").strip()
MODEL = os.environ.get("WHISPER_MODEL", "large-v3-turbo")
DEVICE = os.environ.get("WHISPER_DEVICE", "cpu")
COMPUTE = os.environ.get("WHISPER_COMPUTE", "int8")
EXTS = {e.strip().lower() for e in os.environ.get(
    "RADIO_EXTS", ".mp3,.m4a,.mp4,.aac,.wav,.flac,.ogg,.opus,.mkv,.webm").split(",")}
SETTLE_SEC = 300
# 送る path の接頭辞置換。複数は ; 区切り。例: /mnt/radio=/data/radio;/home/x/a=/data/a
PATH_MAP = os.environ.get("PATH_MAP", "")

def map_path(local: str) -> str:
    if not PATH_MAP:
        return local
    for pair in PATH_MAP.split(";"):
        pair = pair.strip()
        if not pair:
            continue
        if "->" in pair:
            a, b = pair.split("->", 1)
        elif "=" in pair:
            a, b = pair.split("=", 1)
        else:
            continue
        a, b = a.strip(), b.strip()
        if local.startswith(a):
            return b + local[len(a):]
    return local

def post(path: str, mtime: float, size: int, segments):
    body = json.dumps({
        "path": path,
        "mtime": mtime,
        "size": size,
        "segments": [{"text": t, "start": s} for t, s in segments],
    }, ensure_ascii=False).encode()
    req = urllib.request.Request(
        APP_URL + "/api/transcript", data=body, method="POST",
        headers={"Content-Type": "application/json; charset=utf-8",
                 **({"X-API-Key": API_KEY} if API_KEY else {})})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read().decode())

def already_done(server_path: str) -> bool:
    """サーバー上で done=1 ならスキップ(一覧APIで判定)。失敗時は再処理。"""
    try:
        with urllib.request.urlopen(APP_URL + "/api/files", timeout=30) as r:
            files = json.loads(r.read().decode())
        name = pathlib.Path(server_path).name
        for f in files:
            if f.get("name") == name and f.get("done"):
                return True
    except Exception:
        pass
    return False

def main():
    targets = sorted(
        p for root in ROOTS if root.is_dir()
        for p in root.rglob("*") if p.is_file() and p.suffix.lower() in EXTS
    )
    model = None
    for p in targets:
        st = p.stat()
        if time.time() - st.st_mtime < SETTLE_SEC:
            continue
        server_path = map_path(str(p))
        if already_done(server_path):
            continue
        try:
            if model is None:
                model = WhisperModel(MODEL, device=DEVICE, compute_type=COMPUTE)
            print("transcribing:", p, "->", server_path, flush=True)
            segments, _ = model.transcribe(str(p), language="ja", vad_filter=True)
            texts = [(s.text.strip(), s.start) for s in segments if s.text.strip()]
            res = post(server_path, st.st_mtime, st.st_size, texts)
            print("  ok id=", res.get("id"), "segs=", res.get("segments"), flush=True)
        except urllib.error.HTTPError as e:
            print("FAILED post:", p, e.code, e.read()[:200], flush=True)
        except Exception as e:
            print("FAILED:", p, e, flush=True)
    print("done")

if __name__ == "__main__":
    main()
