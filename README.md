# ラジオ文字起こし検索

録音mp3フォルダを文字起こし(faster-whisper)し、SQLite FTS5(trigram)で検索、ブラウザで再生します。

## セットアップ
```
python3 -m venv venv && . venv/bin/activate
pip install -r requirements.txt     # ffmpeg は不要(faster-whisperがPyAV同梱)
```
SQLite 3.34以降が必要です (`python -c "import sqlite3;print(sqlite3.sqlite_version)"`)。

## 文字起こし
```
RADIO_DIR=/data/radio python indexer.py
```
GPUの場合: `WHISPER_DEVICE=cuda WHISPER_COMPUTE=float16`
CPUで遅い場合: `WHISPER_MODEL=medium` などに下げる。
更新から5分以内のファイル(録音中)はスキップされ、未処理/更新分のみ処理されます。

## 検索UI
```
python app.py                 # http://127.0.0.1:8000
HOST=0.0.0.0 python app.py    # LAN公開(認証なし。LAN/VPN内のみで使用)
```

## 自動化 (systemd)
`systemd/` 内のファイルのパス・ユーザーを編集して /etc/systemd/system/ へ配置:
```
sudo systemctl enable --now radio-web.service radio-index.timer
```

## 注意
- 3文字未満の検索は LIKE にフォールバック(遅いが少量データなら問題なし)。
- 認証・HTTPSなし。外部公開しないこと。
