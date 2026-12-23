#!/usr/bin/env python3
"""サーバー側スピーカー出力。mpv を常駐させ、JSON IPC(UNIXソケット)で制御する。標準ライブラリのみ。

環境変数:
  SPEAKER_ENABLE      0 で無効化(既定 1)
  SPEAKER_MPV         mpv 実行ファイル(既定 mpv)
  SPEAKER_DEVICE      出力デバイス名(例 alsa/plughw:CARD=Device,DEV=0)。空なら mpv の既定
  SPEAKER_AO          ao ドライバ(例 alsa, pulse, pipewire)。空なら mpv の既定
  SPEAKER_COMPRESS_AF 「音量差を抑える」ON時の mpv --af 値
"""
import atexit, json, os, shutil, socket, subprocess, tempfile, threading, time

MPV_BIN = os.environ.get("SPEAKER_MPV", "mpv")
ENABLED = os.environ.get("SPEAKER_ENABLE", "1").strip() != "0"
DEFAULT_DEVICE = os.environ.get("SPEAKER_DEVICE", "").strip()
DEFAULT_AO = os.environ.get("SPEAKER_AO", "").strip()
# ブラウザ側 DynamicsCompressor(threshold -28dB / ratio 8 / attack 5ms / release 200ms)に近い設定
COMPRESS_AF = os.environ.get(
    "SPEAKER_COMPRESS_AF",
    "lavfi=[acompressor=threshold=0.04:ratio=8:attack=5:release=200:knee=8:makeup=3]")
SAVE_INTERVAL = 5.0  # 再生位置の保存間隔(秒)


class SpeakerError(Exception):
    pass


def available() -> bool:
    return ENABLED and shutil.which(MPV_BIN) is not None


class Speaker:
    """resolve(fid)->path|None / save_pos(fid,pos,stopped) / next_file(fid)->{id,start}|None /
    newer(since)->{id,pos}|None (他の端末で更新された再生位置) を外から渡す。"""

    def __init__(self, resolve, save_pos, next_file, newer=None):
        self.resolve, self.save_pos, self.next_file = resolve, save_pos, next_file
        self.newer = newer
        self._paused_at = 0.0
        self._io = threading.Lock()        # IPC 1往復ずつ直列化
        self._state = threading.RLock()    # 再生状態の更新
        self._proc = None
        self._sock = os.path.join(tempfile.gettempdir(), f"wisper-mpv-{os.getpid()}.sock")
        self._log = os.path.join(tempfile.gettempdir(), f"wisper-mpv-{os.getpid()}.log")
        self._rid = 0
        self._thread = None
        self._last_save = 0.0
        self.fid = None
        self.queue = None   # 次に再生する [{id,start}]。None=日時順の次ファイル
        self.auto = True
        self.compress = True
        self.volume = 100
        self.device = DEFAULT_DEVICE
        self.error = None
        atexit.register(self.close)

    # ---------- mpv プロセス / IPC ----------
    def _running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _tail_log(self) -> str:
        try:
            with open(self._log, "rb") as f:
                return f.read()[-600:].decode("utf-8", "replace").strip()
        except OSError:
            return ""

    def _ensure(self):
        if self._running():
            return
        if not available():
            raise SpeakerError(f"{MPV_BIN} が見つかりません(SPEAKER_MPV で指定可)")
        try:
            os.unlink(self._sock)
        except OSError:
            pass
        args = [MPV_BIN, "--no-video", "--idle=yes", "--force-window=no",
                "--msg-level=all=warn", f"--input-ipc-server={self._sock}",
                f"--volume={self.volume}"]
        if DEFAULT_AO:
            args.append(f"--ao={DEFAULT_AO}")
        if self.device:
            args.append(f"--audio-device={self.device}")
        if self.compress:
            args.append(f"--af={COMPRESS_AF}")
        logf = open(self._log, "wb")
        try:
            self._proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=logf, stderr=logf)
        except OSError as e:
            raise SpeakerError(f"mpv を起動できません: {e}")
        finally:
            logf.close()
        deadline = time.time() + 8
        while time.time() < deadline:
            if self._proc.poll() is not None:
                raise SpeakerError(f"mpv が終了しました(code {self._proc.returncode}): {self._tail_log()}")
            if os.path.exists(self._sock):
                try:
                    s = socket.socket(socket.AF_UNIX); s.connect(self._sock); s.close()
                    break
                except OSError:
                    pass
            time.sleep(0.05)
        else:
            raise SpeakerError("mpv のIPCソケットに接続できません")
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._loop, daemon=True)
            self._thread.start()

    def _ipc(self, cmd, ensure=True, timeout=3.0):
        with self._io:
            if ensure:
                self._ensure()
            elif not self._running():
                raise SpeakerError("mpv は起動していません")
            self._rid += 1
            rid = self._rid
            s = socket.socket(socket.AF_UNIX)
            s.settimeout(timeout)
            try:
                s.connect(self._sock)
                s.sendall(json.dumps({"command": cmd, "request_id": rid}).encode() + b"\n")
                buf = b""
                while True:
                    chunk = s.recv(65536)
                    if not chunk:
                        raise SpeakerError("mpv との接続が切れました")
                    buf += chunk
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        try:
                            j = json.loads(line)
                        except ValueError:
                            continue
                        if j.get("request_id") == rid:
                            if j.get("error") != "success":
                                raise SpeakerError(f"mpv: {j.get('error')}")
                            return j.get("data")
            except (OSError, socket.timeout) as e:
                raise SpeakerError(f"mpv IPC エラー: {e}")
            finally:
                s.close()

    def _get(self, prop, default=None):
        try:
            v = self._ipc(["get_property", prop], ensure=False)
        except SpeakerError:
            return default
        return default if v is None else v

    # ---------- イベント監視(曲の終わり検出・位置の定期保存) ----------
    def _loop(self):
        while not self._quit():
            if not self._running():
                with self._state:
                    self.fid = None
                time.sleep(1)
                continue
            s = socket.socket(socket.AF_UNIX)
            s.settimeout(1.0)
            try:
                s.connect(self._sock)
                buf = b""
                while self._running():
                    try:
                        chunk = s.recv(65536)
                        if not chunk:
                            break
                        buf += chunk
                    except socket.timeout:
                        pass
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        try:
                            ev = json.loads(line)
                        except ValueError:
                            continue
                        if ev.get("event") == "end-file":
                            self._on_end(ev.get("reason"), ev.get("file_error"))
                    self._tick()
            except OSError:
                time.sleep(1)
            finally:
                s.close()

    def _quit(self) -> bool:
        return getattr(self, "_closed", False)

    def _tick(self):
        if time.time() - self._last_save < SAVE_INTERVAL:
            return
        self._last_save = time.time()
        with self._state:
            fid = self.fid
        if fid is None or self._get("pause", False):  # 一時停止中は位置が変わらないので保存しない
            return
        pos = self._get("time-pos")
        if isinstance(pos, (int, float)):
            self.save_pos(fid, float(pos))

    def _on_end(self, reason, file_error):
        # "stop" は loadfile による置換/停止なので無視。eof=最後まで再生、error=再生失敗
        if reason not in ("eof", "error"):
            return
        with self._state:
            fid = self.fid
            if fid is None:
                return
            if reason == "error":
                self.error = f"再生できません: {file_error or 'error'}"
                self.fid = None
                return
            self.save_pos(fid, 0.0)
            nxt = None
            if self.auto:
                if self.queue is None:
                    nxt = self.next_file(fid)
                else:
                    while self.queue and nxt is None:
                        cand = self.queue.pop(0)
                        if self.resolve(cand["id"]):
                            nxt = cand
            if not nxt:
                self.fid = None
                return
            try:
                self._start(nxt["id"], nxt.get("start", 0.0))
            except SpeakerError as e:
                self.error = str(e)
                self.fid = None

    # ---------- 操作 ----------
    def _start(self, fid, start):
        path = self.resolve(fid)
        if not path:
            raise SpeakerError("ファイルが見つかりません")
        self._ipc(["set_property", "pause", False])
        self._ipc(["set_property", "start", f"{max(0.0, float(start)):.3f}"])
        self._ipc(["loadfile", path, "replace"])
        self.fid = fid
        self.error = None
        self._last_save = time.time()
        self.save_pos(fid, float(start))  # 「いま再生中」を即座にサーバーへ記録

    def _save_current(self, stopped=False):
        if self.fid is None:
            return
        pos = self._get("time-pos")
        if isinstance(pos, (int, float)):
            self.save_pos(self.fid, float(pos), stopped)

    def play(self, fid, start=0.0, queue=None, compress=None, auto=None):
        with self._state:
            if auto is not None:
                self.auto = bool(auto)
            if compress is not None:
                self.compress = bool(compress)
            with self._io:
                self._ensure()
            self._ipc(["set_property", "af", COMPRESS_AF if self.compress else ""])
            if self.fid is not None and self.fid != fid:
                self._save_current()
            self.queue = list(queue) if queue is not None else None
            self._start(fid, start)

    def pause(self, paused=None):
        with self._state:
            if self.fid is None:
                return
            if paused is None:
                paused = not bool(self._get("pause", False))
            if not paused and self.newer and self._get("pause", False):
                # 一時停止中に他の端末で聴き進めていたら、その位置から再開する
                n = self.newer(self._paused_at)
                if n:
                    if n["id"] != self.fid:
                        self.queue = None
                    self._start(n["id"], n["pos"])
                    return
            self._ipc(["set_property", "pause", bool(paused)], ensure=False)
            if paused:
                self._save_current(stopped=True)
                self._paused_at = time.time()

    def seek(self, pos):
        with self._state:
            if self.fid is None:
                raise SpeakerError("再生していません")
            self._ipc(["seek", max(0.0, float(pos)), "absolute"], ensure=False)

    def stop(self):
        with self._state:
            if self._running() and self.fid is not None:
                self._save_current(stopped=True)
                self.fid = None   # 先に外して end-file(stop) で次へ進まないようにする
                self._ipc(["stop"], ensure=False)
            self.fid = None

    def configure(self, volume=None, device=None, compress=None, auto=None):
        with self._state:
            if auto is not None:
                self.auto = bool(auto)
            if volume is not None:
                self.volume = max(0, min(130, int(volume)))
                if self._running():
                    self._ipc(["set_property", "volume", self.volume], ensure=False)
            if compress is not None:
                self.compress = bool(compress)
                if self._running():
                    self._ipc(["set_property", "af", COMPRESS_AF if self.compress else ""], ensure=False)
            if device is not None:
                self._ipc(["set_property", "audio-device", str(device) or "auto"])
                self.device = str(device)

    def devices(self):
        with self._io:
            self._ensure()
        cur = self._get("audio-device", "auto")
        lst = self._get("audio-device-list", []) or []
        return {"current": cur,
                "devices": [{"name": d.get("name", ""), "description": d.get("description", "")} for d in lst]}

    def status(self):
        st = {"available": available(), "id": None, "pos": 0, "duration": 0, "paused": False,
              "volume": self.volume, "device": self.device, "compress": self.compress,
              "auto": self.auto, "error": self.error}
        if not self._running():
            return st
        with self._state:
            fid = self.fid
        if fid is None:
            return st
        st["id"] = fid
        st["pos"] = self._get("time-pos", 0) or 0
        st["duration"] = self._get("duration", 0) or 0
        st["paused"] = bool(self._get("pause", False))
        return st

    def close(self):
        self._closed = True
        if self._running():
            try:
                self._save_current(stopped=True)
            except Exception:
                pass
            self._proc.terminate()
            try:
                self._proc.wait(2)
            except subprocess.TimeoutExpired:
                self._proc.kill()
        for p in (self._sock, self._log):
            try:
                os.unlink(p)
            except OSError:
                pass
