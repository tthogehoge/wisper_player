# ラジオ文字起こし検索

音声/動画フォルダを文字起こし(faster-whisper)し、SQLite FTS5(trigram)で全文検索、ブラウザで再生します。

## 画面(左右2ペイン)
- 左: ファイル一覧(文字起こし前のファイルも表示。「文字起こし済/未」「▶ 途中位置」バッジ付き)。
  検索ボックスに入力すると、同じペインが検索結果に切り替わり、空にすると一覧に戻ります。
- 右: プレイヤーと文字起こし(済のファイルのみ。再生位置に追従、行クリックでシーク)。
  文字起こし待ちのファイルを開いていると、完了後に自動で表示されます。
- 音の出力先はブラウザ、またはサーバーのスピーカー(下記「サーバーのスピーカーで再生」)を選べます。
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

## サーバーのスピーカーで再生
ブラウザではなく、`app.py` を動かしているマシンのスピーカー(デバイス)から音を出せます。
プレイヤー下の「出力」で「サーバーのスピーカー」を選ぶと切り替わり、ブラウザを閉じても再生が続きます。
再生中にブラウザ⇄サーバーを切り替えると、その位置から引き継ぎます。

- 再生には [mpv](https://mpv.io/) が必要です(`sudo apt install mpv`)。無い場合や `SPEAKER_ENABLE=0` のときは「出力」自体が表示されません。
- 操作は再生/一時停止・シーク・音量・出力デバイス選択。文字起こしの追従、行クリックでのシーク、
  「終わったら次を連続再生」(一覧の表示順)、「音量差を抑える」(mpv の acompressor で近似)も同様に使えます。
- 再生位置は5秒ごとにサーバーが DB へ保存します(ブラウザ再生と共通)。
- 出力先の選択はブラウザごとに記憶されます。

環境変数(すべて任意):
```
SPEAKER_DEVICE=alsa/plughw:CARD=Device,DEV=0   # 既定の出力デバイス。UIの一覧(mpv --audio-device=help)の名前
SPEAKER_AO=alsa                                # ao ドライバ(alsa / pulse / pipewire)
SPEAKER_MPV=/usr/bin/mpv                       # mpv のパス
SPEAKER_COMPRESS_AF='lavfi=[acompressor=threshold=0.04:ratio=8:attack=5:release=200:knee=8:makeup=3]'
SPEAKER_ENABLE=0                               # 無効化
```
注意:
- API(`/api/speaker/*`)も他と同様に認証なしです。`HOST=0.0.0.0` で公開する場合は LAN/VPN 内に限ってください(誰でも再生できます)。
- systemd のシステムサービスから PulseAudio/PipeWire を使う場合は、そのユーザーの `XDG_RUNTIME_DIR`
  (例: `Environment=XDG_RUNTIME_DIR=/run/user/1000`)が必要です。ALSA 直なら実行ユーザーが `audio` グループに入っていれば動きます。
- サーバー再生中の連続再生キューは、再生開始時点の一覧の表示順で確定します(その後に一覧を絞り込んでも変わりません)。

## Raspberry Pi の GPIO ボタンで再生/一時停止
サーバーのスピーカー出力(上の節)を、GPIO に繋いだボタンで操作できます。`GPIO_PLAY_PIN` を設定したときだけ有効です。

- 再生中なら再生/一時停止を切り替えます(一時停止時は位置を保存)。停止中なら、保持されている「いま再生中」のファイルを保存位置から再生します。
- 配線(既定): ボタンの片側を GPIO(BCM 番号)、もう片側を GND へ。内蔵プルアップを使うので抵抗は不要です。
- `gpiozero` が必要です: `sudo apt install python3-gpiozero`(venv なら `--system-site-packages`、または `pip install gpiozero lgpio`)。
- 実行ユーザーは `gpio` グループ(と音を出すなら `audio` グループ)に入れてください。

```
GPIO_PLAY_PIN=17      # ボタンの BCM 番号。未設定なら無効
GPIO_PULL=up          # up(既定。ボタン=GND) / down(ボタン=3.3V)
GPIO_BOUNCE_MS=50     # チャタリング除去(ミリ秒)
```
systemd の場合は `Environment=GPIO_PLAY_PIN=17` と `SupplementaryGroups=gpio audio` を `radio-web.service` に足します。

## 再生ファイルと位置の共有(どのブラウザでも続きから)
「いま再生中のファイルと位置」はサーバー(SQLite の `now_playing`)が1つだけ保持し、全ブラウザで共通です。
サーバーを再起動しても残ります(ファイル別の位置は従来どおり `progress`)。

- 別のブラウザ/端末で開くと、保持されたファイル・位置が表示され、▶ でその続きから再生できます(自動再生はしません)。
- サーバーのスピーカーで再生中に別のブラウザで開くと、自動的にサーバー出力の操作画面になり、そのまま一時停止やシークができます。
- 開きっぱなしのタブも、再生していなければ、タブに戻ったときに他端末で進んだ位置へ追従します。
- 再生していないタブを閉じても位置は保存しません(他端末の位置を上書きしないため)。
- 取得: `GET /api/now` → `{id,name,pos,updated}`(未記録なら `null`)

注意: サーバー再起動後は再生は止まった状態で、位置だけが残ります(自動では再開しません)。

## 再生位置の保存先(サーバー DB / このブラウザのみ)

既定では再生位置はサーバー(SQLite の `progress` / `now_playing`)に保存し、全ブラウザで共有します。
同じ `RADIO_DB`(文字起こし)を使う別用途のインスタンスでは、位置だけブラウザ(localStorage)に逃がせます。

- UI: プレイヤー下の「位置の保存」で **サーバー(DB)** / **このブラウザのみ** を切り替え(ブラウザごとに記憶)。
- サーバー既定: `POSITION_STORE=db`(既定) または `browser`。
  - `browser` のとき、このプロセスは DB にも `SYNC_FILE` にも位置を書かず、DB の位置も読みません(同期している側と完全に分離)。UI の選択も `browser` 固定になります。
- 「このブラウザのみ」のとき:
  - 位置は localStorage に保存。他端末・`SYNC_FILE`・他ブラウザとは共有しません。
  - 他端末の「いま再生中」への追従もしません。
- サーバーのスピーカー出力で再生中の位置は、従来どおりサーバー側が保存します。`POSITION_STORE=browser` のプロセスではスピーカーの位置をメモリにだけ保持します(再起動で消えます)。

同じ文字起こし DB を共有しつつ、同期用と非同期用を分ける例:
```
# 同期する方(TurnPlayerAndroid 等と共有)
export RADIO_DB=/data/radio/transcripts.db
export SYNC_FILE=/data/sync/position.json
export POSITION_STORE=db   # 省略可
python app.py

# 同期しない方(同じ DB、位置はブラウザのみ)
export RADIO_DB=/data/radio/transcripts.db
export POSITION_STORE=browser
# SYNC_FILE は設定しない
PORT=8001 python app.py
```

## 他のプレーヤーと再生位置を同期する(ファイル)
[TurnPlayerAndroid](https://github.com/tthogehoge/TurnPlayerAndroid) などと、1つの JSON ファイルを介して再生位置を引き継げます。
`SYNC_FILE` を指定したときだけ有効です。
```
export SYNC_FILE=/data/sync/position.json
```
- ファイルは Syncthing や rclone mount など、各端末から読み書きできる場所に置きます(フォルダは先に作成してください)。
- 読み込み: 画面を開く/戻る、GPIO ボタンやサーバー出力の再開時に、ファイルの方が新しければその位置にします。
- 書き出し: 一時停止・停止したとき。タブを閉じた場合などは、位置の保存が15秒途絶えた時点で書き出します。
- 回の特定はファイル名、無ければファイル名中の14桁日時(YYYYMMDDhhmmss、JST)です。
- 新旧は記録時刻で判定するため、端末の時計は合わせておいてください。

## 他PCで文字起こしして API で送る
`indexer.py` が重い場合、別マシンがサーバーから仕事を受け取り、音声を HTTP で取得して文字起こしし、結果だけ返します(共有ストレージ不要)。

流れ:
1. `POST /api/claim` … 未処理1件を割当(リース)
2. `GET /audio/{id}` … 音声をダウンロード
3. ローカルで Whisper
4. `POST /api/transcript` … `{id, segments}` を返送

サーバー側 (`app.py`):
```
export HOST=0.0.0.0 TRANSCRIPT_API_KEY=secret
# 任意: 割当の有効秒(既定 18000)。期限切れで他ワーカーが再取得可
# export CLAIM_LEASE_SEC=18000
# 任意: パス/ファイル名に含まれると優先して割当(左ほど優先。区切り , ; |)
# export CLAIM_PRIORITY=ハライチ,ニュース,対談
python app.py
```

クライアント側 (`remote_index.py`、faster-whisper が必要):
```
export APP_URL=http://192.168.1.10:8000
export TRANSCRIPT_API_KEY=secret
# export WHISPER_DEVICE=cuda WHISPER_COMPUTE=float16
# 仕事が無いとき N 秒待って再試行(既定 0=終了)
# export PENDING_WAIT=60
python remote_index.py
```

手動例:
```
# 1件割当
curl -X POST "$APP_URL/api/claim" -H "Content-Type: application/json" \
  -H "X-API-Key: secret" -d '{}'
# → {"ok":true,"id":12,"name":"...","audio":"/audio/12","remaining":3,...}

# 音声取得
curl -o /tmp/a.mp3 -H "X-API-Key: secret" "$APP_URL/audio/12"

# 結果返送
curl -X POST "$APP_URL/api/transcript" \
  -H "Content-Type: application/json" -H "X-API-Key: secret" \
  -d '{"id":12,"segments":[{"text":"こんにちは","start":0.5}]}'

# 失敗時に割当解除
curl -X POST "$APP_URL/api/release" -H "Content-Type: application/json" \
  -H "X-API-Key: secret" -d '{"id":12}'
```
複数台の `remote_index.py` を並行起動しても、claim のリースで同じファイルは取り合いません。

## 長時間ファイルの分割処理
`indexer.py` と `remote_index.py` は、音声を少しずつデコードしながら約30分ごとに区切って文字起こしし、
結果をつなげます(時刻はファイル先頭からの秒)。区切りは目安の前後15分(15〜45分の位置)で一番静かな位置です。
`remote_index.py` を別PCにコピーする場合は `chunked_transcribe.py` も一緒に置いてください。
```
# export CHUNK_SEC=1800        # 1区間の目安(秒)。まだメモリが足りなければ 600 などに下げる。0 なら区切らない
# export CHUNK_SEARCH_SEC=900  # 区切り位置を探す幅(目安の前後、秒。上限は CHUNK_SEC の半分)
```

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
