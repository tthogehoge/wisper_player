#!/usr/bin/env python3
"""サーバーから未処理1件を割当→音声をHTTP取得→ローカルで文字起こし→結果返送。

共有ストレージ不要。app.py が HOST=0.0.0.0 で待ち受けていること。

  export APP_URL=http://192.168.1.10:8000
  # export TRANSCRIPT_API_KEY=secret
  # export WHISPER_DEVICE=cuda WHISPER_COMPUTE=float16
  python remote_index.py

連続で処理。仕事が無ければ PENDING_WAIT 秒待って再試行(0 で終了)。
"""
import os, sys, json, time, pathlib, tempfile, urllib.request, urllib.error
from faster_whisper import WhisperModel

APP_URL = os.environ.get("APP_URL", "http://127.0.0.1:8000").rstrip("/")
API_KEY = os.environ.get("TRANSCRIPT_API_KEY", "").strip()
MODEL = os.environ.get("WHISPER_MODEL", "large-v3-turbo")
DEVICE = os.environ.get("WHISPER_DEVICE", "cpu")
COMPUTE = os.environ.get("WHISPER_COMPUTE", "int8")
# 仕事が無いときの待機秒。0 なら即終了
PENDING_WAIT = int(os.environ.get("PENDING_WAIT", "0"))
# 1回の実行で処理する上限(0=無制限)
MAX_JOBS = int(os.environ.get("MAX_JOBS", "0"))

def _fmt_dur(sec: float) -> str:
    sec = max(0, int(sec))
    h, r = divmod(sec, 3600)
    m, s = divmod(r, 60)
    if h:
        return f"{h}h{m:02d}m{s:02d}s"
    if m:
        return f"{m}m{s:02d}s"
    return f"{s}s"

def _headers(json_body=False):
    h = {}
    if json_body:
        h["Content-Type"] = "application/json; charset=utf-8"
    if API_KEY:
        h["X-API-Key"] = API_KEY
    return h

def _req(method, path, body=None, timeout=120):
    data = None
    headers = _headers(json_body=body is not None)
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode()
    req = urllib.request.Request(
        APP_URL + path, data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
        if not raw:
            return None
        return json.loads(raw.decode())

def claim():
    return _req("POST", "/api/claim", body={})

def release(fid: int):
    try:
        return _req("POST", "/api/release", body={"id": fid})
    except Exception as e:
        print(f"  release failed id={fid}: {e}", flush=True)
        return None

def submit(fid: int, segments):
    return _req("POST", "/api/transcript", body={
        "id": fid,
        "segments": [{"text": t, "start": s} for t, s in segments],
    }, timeout=300)

def download_audio(fid: int, dest: pathlib.Path):
    req = urllib.request.Request(
        APP_URL + f"/audio/{fid}", headers=_headers(), method="GET")
    with urllib.request.urlopen(req, timeout=600) as r:
        with dest.open("wb") as f:
            while True:
                chunk = r.read(65536)
                if not chunk:
                    break
                f.write(chunk)

def main():
    print(f"APP_URL={APP_URL}  device={DEVICE}/{COMPUTE}  model={MODEL}", flush=True)
    model = None
    durations = []
    done_n = 0
    t_batch = time.time()
    while True:
        if MAX_JOBS and done_n >= MAX_JOBS:
            print(f"MAX_JOBS={MAX_JOBS} に達したので終了", flush=True)
            break
        try:
            job = claim()
        except urllib.error.HTTPError as e:
            print(f"claim HTTP {e.code}: {e.read()[:200]}", flush=True)
            break
        except Exception as e:
            print(f"claim failed: {e}", flush=True)
            break

        if not job or not job.get("ok"):
            rem = (job or {}).get("remaining", 0)
            ip = (job or {}).get("in_progress", 0)
            if PENDING_WAIT <= 0:
                print(f"未処理なし (残り候補 {rem}, 処理中 {ip}) → 終了", flush=True)
                break
            print(f"未処理なし (残り候補 {rem}, 処理中 {ip}) → {PENDING_WAIT}s 待機",
                  flush=True)
            time.sleep(PENDING_WAIT)
            continue

        fid = job["id"]
        name = job.get("name", str(fid))
        remaining = job.get("remaining", 0)
        in_progress = job.get("in_progress", 0)
        size = job.get("size") or 0
        pri = job.get("priority")
        pri_s = f"  priority={pri}" if pri else ""
        print(f"[{done_n + 1}] claim id={fid} {name}  "
              f"({size} bytes){pri_s}  他の残り {remaining}  処理中 {in_progress}",
              flush=True)

        t0 = time.time()
        suffix = pathlib.Path(name).suffix or ".bin"
        tmp = None
        try:
            fd, tmp_path = tempfile.mkstemp(prefix="wisper_", suffix=suffix)
            os.close(fd)
            tmp = pathlib.Path(tmp_path)
            print(f"  downloading /audio/{fid} ...", flush=True)
            download_audio(fid, tmp)
            if model is None:
                print(f"  loading model {MODEL} ...", flush=True)
                model = WhisperModel(MODEL, device=DEVICE, compute_type=COMPUTE)
            print(f"  transcribing ...", flush=True)
            segments, _ = model.transcribe(str(tmp), language="ja", vad_filter=True)
            texts = [(s.text.strip(), s.start) for s in segments if s.text.strip()]
            res = submit(fid, texts)
            elapsed = time.time() - t0
            durations.append(elapsed)
            done_n += 1
            avg = sum(durations) / len(durations)
            if remaining:
                eta = time.time() + avg * remaining
                eta_s = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(eta))
                print(f"  {_fmt_dur(elapsed)}  segs={res.get('segments')}  "
                      f"残り {remaining} 件  平均 {_fmt_dur(avg)}  予測終了 {eta_s}",
                      flush=True)
            else:
                print(f"  {_fmt_dur(elapsed)}  segs={res.get('segments')}  "
                      f"完了 (合計 {_fmt_dur(time.time() - t_batch)})", flush=True)
        except Exception as e:
            elapsed = time.time() - t0
            print(f"  FAILED ({_fmt_dur(elapsed)}): {e}", flush=True)
            release(fid)
            if PENDING_WAIT > 0:
                time.sleep(min(30, PENDING_WAIT))
        finally:
            if tmp is not None:
                try:
                    tmp.unlink(missing_ok=True)
                except Exception:
                    pass
    print(f"done  processed={done_n}  total={_fmt_dur(time.time() - t_batch)}", flush=True)

if __name__ == "__main__":
    main()
