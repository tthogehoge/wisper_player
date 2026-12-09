# ラジオ文字起こし検索

音声/動画フォルダを文字起こし(faster-whisper)し、SQLite FTS5(trigram)で全文検索、ブラウザで再生します。

## 画面(左右2ペイン)
- 左: ファイル一覧(文字起こし前のファイルも表示。「文字起こし済/未」「▶ 途中位置」バッジ付き)。
  検索ボックスに入力すると、同じペインが検索結果に切り替わり、空にすると一覧に戻ります。
- 右: プレイヤーと文字起こし(済のファイルのみ。再生位置に追従、行クリックでシーク)。
  文字起こし待ちのファイルを開いていると、完了後に自動で表示されます。
- 再生位置はサーバー(SQLite)に保存。聴き終わると日時順で次のファイルを自動再生(ON/OFF可)。
- 日時順: ファイル名中の14桁(YYYYMMDDhhmmss)、無ければ更新時刻。
- 更新から5分以内のファイルは「録音中?」と表示し、再生・文字起こしの対象外にします。

対象拡張子(既定): mp3, m4a, mp4, aac, wav, flac, ogg, opus, mkv, webm
変更: `RADIO_EXTS=.mp3,.m4a,.mp4`

## セットアップ
```
python3 -m venv venv && . venv/bin/activate
pip install -r requirements.txt
```
SQLite 3.34以降が必要です。requirements.txt は PyAV 19 非互換(metadata_errors エラー)回避のため av<19 に固定。

## 起動
indexer.py と app.py は **同じ RADIO_DIR / RADIO_DB を、同じカレントディレクトリから** 指定してください
(パスを文字列で照合するため、相対パスと絶対パスが混在すると別ファイル扱いになります)。

`RADIO_DIR` は単一フォルダ、または `:` 区切りで複数フォルダを指定できます
(例: `/data/radio:/data/archive`)。
```
export RADIO_DIR=/data/radio RADIO_DB=$PWD/transcripts.db
python app.py                 # http://127.0.0.1:8000  (一覧は文字起こし前でも表示される)
python indexer.py             # 文字起こし(別ターミナル/cron/systemd timer)
HOST=0.0.0.0 python app.py    # LAN公開(認証なし。LAN/VPN内のみ)

# 複数フォルダ
export RADIO_DIR=/data/radio:/data/archive
python app.py
python indexer.py
```
GPU: `WHISPER_DEVICE=cuda WHISPER_COMPUTE=float16` / CPUが遅い: `WHISPER_MODEL=medium`
HFトークン警告は無視可(`HF_TOKEN` 設定で解消、取得後は `HF_HUB_OFFLINE=1` も可)。

## 他PCで文字起こしして API で送る
`indexer.py` が重い場合、別マシンで Whisper を回し結果だけを `app.py` に投入できます。

サーバー側 (`app.py`):
```
# LAN 公開。任意で API キー
export HOST=0.0.0.0 TRANSCRIPT_API_KEY=secret
python app.py
```

クライアント側 (`remote_index.py`、faster-whisper が必要):
```
export APP_URL=http://192.168.1.10:8000
export RADIO_DIR=/data/radio          # このPCから見える音声パス
export TRANSCRIPT_API_KEY=secret      # サーバーと同じなら
# パスがサーバーと違うとき: ローカル接頭辞=サーバー接頭辞 (; 区切りで複数可)
# export PATH_MAP=/mnt/radio=/data/radio
python remote_index.py
```

手動で 1 件だけ送る例 (curl):
```
curl -X POST "$APP_URL/api/transcript" \
  -H "Content-Type: application/json" \
  -H "X-API-Key: secret" \
  -d '{"path":"/data/radio/20240101120000_ep.mp3","mtime":1704067200,"size":12345,
       "segments":[{"text":"こんにちは","start":0.5},{"text":"今日は","start":2.1}]}'
```
`path` はサーバーの `files.path` と同一文字列であること(音声ファイルもサーバーから読めるパス)。

## DBの移行
旧版のDB(文字起こし済みだけ登録)はそのまま使えます。起動時に `done` 列を追加し、既存の行を「済」にします。

## 自動化 (systemd)
`systemd/` のユーザー名・パスを編集して /etc/systemd/system/ へ配置:
```
sudo systemctl enable --now radio-web.service radio-index.timer
```


## ポッドキャスト取得
RSS から日付時刻付きファイル名で `RADIO_DIR` に保存します(追加依存なし)。

```
export RADIO_DIR=/data/radio
python podcast_dl.py --max 3 https://example.com/feed.xml
# Apple Podcasts の番組ページ URL も可
python podcast_dl.py "https://podcasts.apple.com/us/podcast/id1651797006"
# 複数: feeds.txt に 1行1URL (#コメント可)。先頭に名前を付けるとプレフィックスになる
#   ハライチのターン https://podcasts.apple.com/us/podcast/id1651797006
python podcast_dl.py --feeds feeds.txt
```

ファイル名は `YYYYMMDDhhmmss_タイトル.ext`（日時は常に JST）。
既所持はスキップ(`.podcast_dl_seen` の GUID、または同じ日時14桁で始まる既存ファイル)。
systemd 例: `systemd/radio-podcast.*` を配置して timer を有効化。


## 要約 (summarizer.py)
文字起こし済みファイルを OpenAI 互換 API で要約し DB に保存します(indexer と同様のバッチ)。

```
# Ollama 例
export RADIO_DB=$PWD/transcripts.db
export SUMMARY_API_BASE=http://127.0.0.1:11434/v1
export SUMMARY_MODEL=qwen2.5:7b
export SUMMARY_API_KEY=ollama
python summarizer.py

# OpenAI 例
export SUMMARY_API_BASE=https://api.openai.com/v1
export SUMMARY_API_KEY=sk-...
export SUMMARY_MODEL=gpt-4o-mini
python summarizer.py
```

文字起こし本文のハッシュが変わったときだけ再要約します。UI の文字起こし上部に表示されます。
systemd 例: `systemd/radio-summary.*`

## 注意
- ファイル一覧は10秒に1回までフォルダを走査して更新します。
- スマホのバックグラウンドでは、ブラウザの制限で連続再生が止まることがあります。
