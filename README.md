# ラジオ文字起こし検索

音声/動画フォルダを文字起こし(faster-whisper)し、SQLite FTS5(trigram)で検索、ブラウザで再生します。
対象拡張子(既定): mp3, m4a, mp4, aac, wav, flac, ogg, opus, mkv, webm
変更: `RADIO_EXTS=.mp3,.m4a,.mp4 python indexer.py`

## セットアップ
```
python3 -m venv venv && . venv/bin/activate
pip install -r requirements.txt
```
SQLite 3.34以降が必要です。

## 文字起こし
```
RADIO_DIR=/data/radio python indexer.py
```
GPU: `WHISPER_DEVICE=cuda WHISPER_COMPUTE=float16` / CPUが遅い: `WHISPER_MODEL=medium`
録音中(更新5分以内)のファイルはスキップ。デコード失敗ファイルはログに出してスキップ。

## 検索UI
```
python app.py                 # http://127.0.0.1:8000
HOST=0.0.0.0 python app.py    # LAN公開(認証なし。LAN/VPN内のみ)
```
mp4は動画も再生できます(プレイヤーはvideo要素)。ブラウザ非対応コーデックのファイルは再生できない場合があります。

## 自動化 (systemd)
`systemd/` のユーザー名・パスを編集して /etc/systemd/system/ へ配置:
```
sudo systemctl enable --now radio-web.service radio-index.timer
```
