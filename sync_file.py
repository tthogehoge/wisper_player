"""再生位置を他のプレーヤー(TurnPlayerAndroid など)とファイルで共有する。標準ライブラリのみ。

SYNC_FILE に JSON ファイルのパスを指定したときだけ有効。
  {"version":1, "name":"20261223180000_title.mp3", "key":"20261223180000",
   "pos":123.4, "updated":1798016400.0, "device":"wisper_player"}
  name    ファイル名      key  名前中の14桁日時(端末間で同じ回を特定する)
  pos     再生位置(秒)    updated  その位置を記録した時刻(UNIX秒)。新しい方を採用する
"""
import atexit, json, math, os, pathlib, re, threading

PATH = os.environ.get("SYNC_FILE", "").strip()
# 位置の保存がこの秒数途絶えたら停止とみなして書き出す(保存間隔の5秒より長くする)
IDLE_SEC = 15.0

_lock = threading.RLock()
_pending = None
_timer = None


def key_of(name: str) -> str:
    m = re.search(r"(?<!\d)(20\d{12})(?!\d)", name)
    return m[1] if m else ""


def load():
    """同期ファイルを読む。無効・未作成・壊れている場合は None。"""
    if not PATH:
        return None
    try:
        d = json.loads(pathlib.Path(PATH).read_text(encoding="utf-8"))
        e = {"name": str(d.get("name") or ""), "key": str(d.get("key") or ""),
             "pos": float(d["pos"]), "updated": float(d["updated"])}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    if not (math.isfinite(e["pos"]) and math.isfinite(e["updated"])):
        return None
    return e


def _write(name, pos, updated):
    cur = load()
    if cur and cur["updated"] > updated:  # 他の端末の方が新しければ上書きしない
        return
    data = {"version": 1, "name": name, "key": key_of(name), "pos": round(pos, 3),
            "updated": updated, "device": "wisper_player"}
    p = pathlib.Path(PATH)
    tmp = p.with_name(f".{p.name}.tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, p)
    except OSError as e:
        print("sync: 書き込みに失敗:", e, flush=True)


def flush():
    """保留中の位置があれば書き出す。"""
    global _pending, _timer
    with _lock:
        if _timer:
            _timer.cancel()
            _timer = None
        if _pending:
            _write(*_pending)
            _pending = None


def record(name, pos, updated, stopped=False):
    """再生位置を受け取る。stopped なら即時、そうでなければ保存が途絶えてから書き出す。"""
    global _pending, _timer
    if not PATH:
        return
    with _lock:
        _pending = (name, pos, updated)
        if stopped:
            flush()
            return
        if _timer:
            _timer.cancel()
        _timer = threading.Timer(IDLE_SEC, flush)
        _timer.daemon = True
        _timer.start()


atexit.register(flush)
