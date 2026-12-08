#!/usr/bin/env python3
"""ポッドキャスト RSS を日付時刻付きファイル名で RADIO_DIR にダウンロードする。

ファイル名: YYYYMMDDhhmmss_タイトル.ext  (日時は常に JST=UTC+9)
  例: 20261204030000_「ムーチャスパエリアスチャーハン」.mp3
  → app.py の日時順ソート(ファイル名中の14桁)にそのまま乗る。

使い方:
  export RADIO_DIR=/data/radio
  # RSS または Apple Podcasts の番組 URL
  python podcast_dl.py https://feeds.example.com/feed.xml
  python podcast_dl.py "https://podcasts.apple.com/us/podcast/.../id1651797006"
  # 複数フィード(1行1URL。# コメント可。任意で "名前 URL")
  python podcast_dl.py --feeds feeds.txt
  # 最新 N 件だけ(未所持のみ)
  python podcast_dl.py --max 5 https://example.com/feed.xml

既に持っている回はスキップ:
  - GUID を .podcast_dl_seen に記録
  - 同じ YYYYMMDDhhmmss で始まるファイルが RADIO_DIR にあればスキップ
  - 保存先ファイル名が既にあればスキップ

環境変数:
  RADIO_DIR   保存先(複数は : 区切り。先頭の存在するディレクトリを使う)
  PODCAST_UA  User-Agent (既定: wisper_player/podcast_dl)
"""
from __future__ import annotations

import argparse
import email.utils
import hashlib
import json
import os
import pathlib
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from urllib.parse import urlparse, unquote

UA = os.environ.get("PODCAST_UA", "wisper_player/podcast_dl")
EXTS = {".mp3", ".m4a", ".mp4", ".aac", ".ogg", ".opus", ".wav", ".flac", ".webm"}

# ファイル名の日時は常に日本時間(JST)。実行マシンの TZ に依存しない。
JST = timezone(timedelta(hours=9), name="JST")


def resolve_feed(url: str) -> str:
    """Apple Podcasts の番組 URL なら iTunes Lookup で feedUrl を解決する。"""
    m = re.search(r"podcasts\.apple\.com/[^?]*?(?:/id|/podcast/)(\d+)", url) or re.search(r"[?&]id=(\d+)", url)
    if not m and "podcasts.apple.com" in url:
        m = re.search(r"/id(\d+)", url)
    if not m:
        return url
    pid = m.group(1)
    api = f"https://itunes.apple.com/lookup?id={pid}&entity=podcast"
    req = urllib.request.Request(api, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.loads(r.read().decode())
    results = data.get("results") or []
    for row in results:
        if row.get("feedUrl"):
            print(f"  apple id={pid} → {row['feedUrl']}", flush=True)
            return row["feedUrl"]
    raise SystemExit(f"Apple Podcasts id={pid} の feedUrl が取れませんでした")



def parse_roots(env_val: str) -> list[pathlib.Path]:
    parts = [p.strip() for p in env_val.replace(";", ":").split(":") if p.strip()]
    return [pathlib.Path(p) for p in (parts or ["/data/radio"])]


def out_dir() -> pathlib.Path:
    for r in parse_roots(os.environ.get("RADIO_DIR", "/data/radio")):
        if r.is_dir() or not r.exists():
            r.mkdir(parents=True, exist_ok=True)
            return r
    raise SystemExit("RADIO_DIR が使えません")


def sanitize(name: str, max_len: int = 80) -> str:
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name)
    name = re.sub(r"\s+", " ", name).strip(" ._")
    if len(name) > max_len:
        name = name[:max_len].rstrip(" ._")
    return name or "episode"


def url_path(url: str) -> str:
    return unquote(urlparse(url).path)


def parse_pub(entry: ET.Element) -> datetime:
    for tag in ("pubDate", "published", "updated", "{http://purl.org/dc/elements/1.1/}date"):
        el = entry.find(tag)
        if el is None or not (el.text or "").strip():
            continue
        raw = el.text.strip()
        try:
            t = email.utils.parsedate_to_datetime(raw)
            if t.tzinfo is None:
                t = t.replace(tzinfo=timezone.utc)
            return t.astimezone(JST)
        except (TypeError, ValueError, IndexError):
            pass
        for fmt in (
            "%Y-%m-%dT%H:%M:%S%z",
            "%Y-%m-%dT%H:%M:%SZ",
            "%Y-%m-%dT%H:%M:%S",
            "%Y-%m-%d %H:%M:%S",
            "%Y-%m-%d",
        ):
            try:
                s = raw.replace("Z", "+0000")
                if fmt.endswith("%z") and re.search(r"[+-]\d{2}:\d{2}$", s):
                    s = s[:-3] + s[-2:]
                t = datetime.strptime(s[:26], fmt) if "%z" in fmt else datetime.strptime(s[:19], fmt) if ":" in fmt else datetime.strptime(s[:10], fmt)
                if t.tzinfo is None:
                    t = t.replace(tzinfo=timezone.utc)
                return t.astimezone(JST)
            except ValueError:
                continue
    return datetime.now(JST)


def localname(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if tag else tag


def find_enclosure(entry: ET.Element) -> tuple[str, str] | None:
    """(url, ext) or None"""
    for child in entry:
        ln = localname(child.tag).lower()
        if ln == "enclosure":
            url = child.get("url") or child.get("href")
            if not url:
                continue
            typ = (child.get("type") or "").lower()
            ext = pathlib.PurePosixPath(url_path(url)).suffix.lower()
            if ext not in EXTS:
                if "mpeg" in typ or "mp3" in typ:
                    ext = ".mp3"
                elif "mp4" in typ or "m4a" in typ or "aac" in typ:
                    ext = ".m4a"
                elif "ogg" in typ or "opus" in typ:
                    ext = ".ogg"
                else:
                    ext = ".mp3"
            return url, ext
        if ln == "content" and (child.get("type") or "").startswith("audio"):
            url = child.get("url") or child.get("src")
            if url:
                ext = pathlib.PurePosixPath(url_path(url)).suffix.lower() or ".mp3"
                return url, ext if ext in EXTS else ".mp3"
    for child in entry.iter():
        if localname(child.tag).lower() == "content" and child.get("url"):
            mid = (child.get("medium") or child.get("type") or "").lower()
            if "audio" in mid or "video" in mid or not mid:
                url = child.get("url")
                ext = pathlib.PurePosixPath(url_path(url)).suffix.lower() or ".mp3"
                return url, ext if ext in EXTS else ".mp3"
    return None


def entry_title(entry: ET.Element) -> str:
    for tag in ("title", "{http://purl.org/dc/elements/1.1/}title"):
        el = entry.find(tag)
        if el is not None and (el.text or "").strip():
            return el.text.strip()
    return "untitled"


def entry_guid(entry: ET.Element, url: str) -> str:
    for tag in ("guid", "id"):
        el = entry.find(tag)
        if el is not None and (el.text or "").strip():
            return el.text.strip()
    return url


def fetch_feed(url: str) -> ET.Element:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = r.read()
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    try:
        return ET.fromstring(data)
    except ET.ParseError:
        text = data.decode("utf-8", errors="replace")
        return ET.fromstring(text.encode("utf-8"))


def iter_entries(root: ET.Element):
    channel = root.find("channel")
    if channel is not None:
        for item in channel.findall("item"):
            yield item
        return
    for entry in root:
        if localname(entry.tag).lower() == "entry":
            yield entry


def download(url: str, dest: pathlib.Path) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    tmp = dest.with_suffix(dest.suffix + ".part")
    try:
        with urllib.request.urlopen(req, timeout=300) as r, tmp.open("wb") as f:
            while True:
                chunk = r.read(65536)
                if not chunk:
                    break
                f.write(chunk)
        tmp.replace(dest)
    except Exception:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
        raise


def seen_path(out: pathlib.Path) -> pathlib.Path:
    return out / ".podcast_dl_seen"


def load_seen(out: pathlib.Path) -> set[str]:
    p = seen_path(out)
    if not p.exists():
        return set()
    return {ln.strip() for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()}


def save_seen(out: pathlib.Path, seen: set[str]) -> None:
    p = seen_path(out)
    p.write_text("\n".join(sorted(seen)) + "\n", encoding="utf-8")


def existing_ts_prefixes(out: pathlib.Path) -> set[str]:
    """RADIO_DIR 内の既存ファイル名先頭14桁(日時)を集める。"""
    found: set[str] = set()
    for p in out.iterdir():
        if not p.is_file():
            continue
        m = re.match(r"(20\d{12})", p.name)
        if m:
            found.add(m.group(1))
    return found


def process_feed(feed_url: str, out: pathlib.Path, max_n: int | None, prefix: str) -> int:
    feed_url = resolve_feed(feed_url)
    print(f"feed: {feed_url}", flush=True)
    try:
        root = fetch_feed(feed_url)
    except Exception as e:
        print(f"  FEED ERROR: {e}", flush=True)
        return 0
    seen = load_seen(out)
    have_ts = existing_ts_prefixes(out)
    n = 0
    skipped = 0
    for entry in iter_entries(root):
        if max_n is not None and n >= max_n:
            break
        enc = find_enclosure(entry)
        if not enc:
            continue
        url, ext = enc
        guid = entry_guid(entry, url)
        key = hashlib.sha1(guid.encode()).hexdigest()
        title = entry_title(entry)
        pub = parse_pub(entry)
        ts = pub.strftime("%Y%m%d%H%M%S")
        label = sanitize(f"{prefix}{title}" if prefix else title)
        name = f"{ts}_{label}{ext}"
        dest = out / name
        if key in seen or ts in have_ts or dest.exists():
            if key not in seen:
                seen.add(key)
                save_seen(out, seen)
            skipped += 1
            continue
        print(f"  get: {name}", flush=True)
        try:
            download(url, dest)
        except Exception as e:
            print(f"  FAIL: {e}", flush=True)
            continue
        try:
            os.utime(dest, (pub.timestamp(), pub.timestamp()))
        except OSError:
            pass
        seen.add(key)
        save_seen(out, seen)
        have_ts.add(ts)
        n += 1
    print(f"  downloaded: {n}, skipped: {skipped}", flush=True)
    return n


def load_feeds_file(path: pathlib.Path) -> list[tuple[str, str]]:
    items = []
    for ln in path.read_text(encoding="utf-8").splitlines():
        ln = ln.strip()
        if not ln or ln.startswith("#"):
            continue
        parts = ln.split(None, 1)
        if len(parts) == 1:
            items.append(("", parts[0]))
        else:
            if parts[1].startswith("http://") or parts[1].startswith("https://"):
                items.append((sanitize(parts[0]) + "_", parts[1]))
            else:
                items.append(("", parts[0]))
    return items


def main() -> None:
    ap = argparse.ArgumentParser(description="Podcast RSS → RADIO_DIR (YYYYMMDDhhmmss_title.ext)")
    ap.add_argument("urls", nargs="*", help="RSS feed URL(s)")
    ap.add_argument("--feeds", "-f", type=pathlib.Path, help="feeds file (one URL per line)")
    ap.add_argument("--max", "-n", type=int, default=None, help="各フィード最新 N 件まで(未DLのみ)")
    ap.add_argument("--dir", type=pathlib.Path, default=None, help="保存先(既定: RADIO_DIR)")
    args = ap.parse_args()

    out = args.dir if args.dir else out_dir()
    out.mkdir(parents=True, exist_ok=True)

    jobs: list[tuple[str, str]] = []
    if args.feeds:
        jobs.extend(load_feeds_file(args.feeds))
    for u in args.urls:
        jobs.append(("", u))
    if not jobs:
        ap.error("URL か --feeds を指定してください")

    total = 0
    for prefix, url in jobs:
        total += process_feed(url, out, args.max, prefix)
    print(f"total: {total}", flush=True)


if __name__ == "__main__":
    main()
