#!/usr/bin/env python3
"""長時間の音声を無音位置で区切り、少しずつ文字起こしする。

faster-whisper にファイルパスを渡すと全体をメモリに展開して処理するため、
長いファイルではメモリが足りなくなる。ここではストリームでデコードし、
CHUNK_SEC 前後で一番静かな位置を区切りにして、1区間ずつ処理する。
"""
import os
import av
import numpy as np

SAMPLE_RATE = 16000
# 1区間の目安(秒)。0 なら区切らない
CHUNK_SEC = float(os.environ.get("CHUNK_SEC", "1800"))
# 目安の前後この秒数の範囲から区切り位置(無音)を探す(上限は CHUNK_SEC の半分)
CHUNK_SEARCH_SEC = float(os.environ.get("CHUNK_SEARCH_SEC", "900"))

def _decode(path):
    """16kHz モノラル int16 の配列を少しずつ返す。"""
    resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
    with av.open(path, mode="r", metadata_errors="ignore") as container:
        frames = container.decode(audio=0)
        while True:
            try:
                frame = next(frames)
            except StopIteration:
                break
            except av.error.InvalidDataError:
                continue  # 壊れたフレームは飛ばす
            frame.pts = None
            for out in resampler.resample(frame):
                yield out.to_ndarray().reshape(-1)
        for out in resampler.resample(None):
            yield out.to_ndarray().reshape(-1)

def _quietest_pos(audio, lo, hi):
    """audio[lo:hi] の中で一番静かな 0.5 秒間の中央(サンプル位置)を返す。"""
    hop = SAMPLE_RATE // 20  # 50ms
    width = 10               # 50ms x 10 = 0.5s
    n = (hi - lo) // hop
    if n < width:
        return (lo + hi) // 2
    x = audio[lo:lo + n * hop].astype(np.float32).reshape(n, hop)
    power = np.mean(x * x, axis=1)
    smooth = np.convolve(power, np.ones(width) / width, mode="valid")
    # 同じ静かさ(完全な無音など)が複数あれば、範囲の中央に近いものを選ぶ
    best = np.flatnonzero(smooth <= smooth.min() * 1.05 + 1.0)
    i = best[np.argmin(np.abs(best - (len(smooth) - 1) / 2))]
    return lo + int(i) * hop + width * hop // 2

def iter_chunks(path, chunk_sec=None, search_sec=None):
    """(開始秒, float32 音声) を順に返す。メモリに持つのはほぼ1区間分だけ。"""
    chunk_sec = CHUNK_SEC if chunk_sec is None else chunk_sec
    search_sec = CHUNK_SEARCH_SEC if search_sec is None else search_sec
    if chunk_sec <= 0:
        raise ValueError("CHUNK_SEC は正の値にしてください")
    search_sec = max(0.0, min(search_sec, chunk_sec / 2))
    target = int(chunk_sec * SAMPLE_RATE)
    margin = int(search_sec * SAMPLE_RATE)
    limit = max(1, target + margin)

    buf = np.empty(limit, dtype=np.int16)
    size = 0    # buf に入っているサンプル数
    offset = 0  # buf 先頭のファイル内サンプル位置
    for block in _decode(path):
        while len(block):
            # バッファが満杯で、まだ続きがあるときだけ区切る
            if size == limit:
                cut = _quietest_pos(buf, target - margin, limit) if margin else limit
                yield offset / SAMPLE_RATE, buf[:cut].astype(np.float32) / 32768.0
                rest = size - cut
                buf[:rest] = buf[cut:size].copy()
                size = rest
                offset += cut
            n = min(limit - size, len(block))
            buf[size:size + n] = block[:n]
            size += n
            block = block[n:]
    if size:
        yield offset / SAMPLE_RATE, buf[:size].astype(np.float32) / 32768.0

def _hms(sec):
    m, s = divmod(int(sec), 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}"

def transcribe_file(model, path):
    """ファイル全体を区間ごとに文字起こしし、[(text, ファイル先頭からの秒)] を返す。"""
    if CHUNK_SEC == 0:
        chunks = [(0.0, str(path))]  # ファイル全体を faster-whisper に任せる
    else:
        chunks = iter_chunks(str(path))
    texts = []
    for i, (offset, audio) in enumerate(chunks, 1):
        if CHUNK_SEC != 0:
            end = offset + len(audio) / SAMPLE_RATE
            print(f"  chunk {i}: {_hms(offset)} - {_hms(end)}", flush=True)
        segments, _ = model.transcribe(audio, language="ja", vad_filter=True)
        # segments は遅延評価。次の区間を読む前にここで処理しきる
        texts.extend((s.text.strip(), offset + s.start)
                     for s in segments if s.text.strip())
        del audio, segments
    return texts
