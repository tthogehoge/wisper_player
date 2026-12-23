# 開発メモ (設計概要)

実装の意図とデータの流れ。使い方の手順は README を参照。

## プロセスとデータ

| 要素 | 役割 |
|------|------|
| `app.py` | 検索・再生 UI の HTTP サーバー。進捗・いま再生中・スピーカー・文字起こし API |
| `index.html` | ブラウザ UI（一覧・プレイヤー・文字起こし追従） |
| `indexer.py` / `remote_index.py` | 文字起こし（ローカル or リモート claim） |
| `speaker.py` | サーバー側 mpv 再生 |
| `sync_file.py` | 他端末向け再生位置 JSON |
| `RADIO_DIR` | 音声ファイルのルート（`:` 区切りで複数可） |
| `RADIO_DB` | SQLite（files / segs / progress / now_playing / summaries など） |

文字起こし結果と再生位置は同じ DB に載る。複数の `app.py` が **同じ `RADIO_DB`** を開くと、文字起こしは共有できる一方、再生位置テーブルも共有される（後述）。

## 再生位置の三層

```
[他端末: TurnPlayerAndroid 等]
         ↕ SYNC_FILE (JSON, 任意)
[app.py プロセス]
  progress     … ファイル ID ごとの最終位置
  now_playing  … プロセス（DB）全体で一つだけの「いま再生中」
         ↕ /api/progress, /api/now
[ブラウザ]
  既定: サーバー DB に保存し、他タブ・他端末と共有
  オプション: このブラウザの localStorage のみ
```

### 1. SQLite `progress` / `now_playing`

- ブラウザ再生・サーバー再生のどちらも、位置更新は `_save_progress` 経由。
- `progress`: ファイル別。一覧の「▶ 途中位置」バッジや、ファイルを選んで続きから再生するときに使う。
- `now_playing`: 行は常に 1 件。どのクライアントから見ても同じ「いま聴いているファイルと位置」。
- ブラウザは約 5 秒ごと・一時停止・タブ閉じ時などに `POST /api/progress`。サーバー出力時は `speaker` 側が同じコールバックで保存。

### 2. `SYNC_FILE`（任意・環境変数）

他プレーヤーと 1 ファイルの JSON で位置を共有する。

```json
{"version":1,"name":"...mp3","key":"20261223180000","pos":123.4,"updated":1798016400.0,"device":"wisper_player"}
```

- **書き出し**: `_save_progress` がクライアント起因の保存のとき（`updated` 未指定）→ `sync_file.record`。停止時は即時、再生中は保存が途絶えてから約 15 秒後。
- **読み込み**: `pull_sync`。`/api/now` や一覧取得、GPIO 再開などの手前で呼ばれる。
- **新旧判定**: JSON の `updated` と、**この DB の** `progress` ∪ `now_playing` の `MAX(updated)` を比較。ファイルの方が新しいときだけ取り込む。
- 無条件に読むと、古い JSON で位置が巻き戻るため、この比較を入れている。
- 「手元の記録」＝ **その `RADIO_DB` 上の** 上記 `MAX(updated)`。別プロセスでも **同じ DB** なら同じ「手元」になる。

`SYNC_FILE` 未設定なら読み書きとも no-op。

### 3. ブラウザのみ（`POSITION_STORE` / UI）

同じ文字起こし DB を使いながら、**位置だけ共有したくない**第二インスタンス向け。

| `POSITION_STORE` | サーバーの挙動 | UI |
|------------------|----------------|-----|
| `db`（既定） | 従来どおり DB / `SYNC_FILE` に書く | 「サーバー(DB)」と「このブラウザのみ」を選択可（localStorage に記憶） |
| `browser` | `_save_progress` / `pull_sync` とも何もしない。共有 DB の位置と `SYNC_FILE` を汚さない | 「このブラウザのみ」固定 |

「このブラウザのみ」のとき（クライアント）:

- 位置は `localStorage`（`radio-progress` / `radio-now`）に保存。`POST /api/progress` は送らない。
- 他端末の `GET /api/now` への追従（`syncNow`）もしない。
- 一覧の途中位置バッジは、サーバーの `pos` の代わりに localStorage を載せる。

注意: サーバーのスピーカーで再生している間の位置は、もともとサーバーが保存する。`POSITION_STORE=browser` のプロセスではその保存も行わない。

## 同じ DB・複数 `app.py` のとき

| 構成 | 文字起こし | 位置 DB | `SYNC_FILE` |
|------|------------|---------|-------------|
| 同期用: `POSITION_STORE=db` + `SYNC_FILE=...` | 共有 | 共有・更新する | 読み書き |
| 非同期用: `POSITION_STORE=browser`、`SYNC_FILE` なし | 同じ DB で可 | 書かない | 触らない |

非同期側が **`POSITION_STORE` を付けず** に同じ DB で再生すると:

1. `progress` / `now_playing` の `updated` が進む
2. 同期側の `pull_sync` が「手元の方が新しい」と判断し、`SYNC_FILE`（他端末）を無視しうる
3. 「いま再生中」も非同期側の内容に上書きされる

このため、文字起こしだけ共有して位置を分けたい場合は、非同期側で **`POSITION_STORE=browser`**（必要なら別 `PORT`）とする。

## クライアント側の追従（DB 保存時）

- 再生していないタブが focus / 可視化されたとき `syncNow` → `/api/now` が自分より進んでいれば表示位置を合わせる（自動再生はしない）。
- 再生中のタブは自分の位置を優先して保存する（他端末を不用意に巻き戻さない）。
- 再生していないタブを閉じても位置は送らない。

## 関連 API（位置）

| 経路 | 意味 |
|------|------|
| `GET /api/config` | `{ positionStore: "db" \| "browser" }`（サーバー既定） |
| `GET /api/now` | いま再生中（`pull_sync` 後） |
| `GET /api/files` | 一覧。各要素に `pos`（`pull_sync` 後の progress） |
| `POST /api/progress` | `{ id, pos, stop? }` → `_save_progress` |

## 変更するときの指針

- 位置の「どの層を更新するか」を混ぜない。ブラウザのみモードは DB にも `SYNC_FILE` にも書かない。
- `pull_sync` の比較対象を変えると、他端末との新旧判定と複数インスタンス共有の挙動が同時に変わる。
- `now_playing` は「共有された現在地」、`progress` は「ファイルごとのしおり」という役割を維持する。
