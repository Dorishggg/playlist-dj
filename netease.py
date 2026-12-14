"""网易云音乐数据层：解析歌单链接、拉取歌曲与歌词、本地缓存。不涉及 AI。

只用网易云网页端的公开接口，无需登录；歌单需为公开状态（含"我喜欢的音乐"）。
"""

from __future__ import annotations

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

DATA_DIR = Path(__file__).parent / "data"
DATA_DIR.mkdir(exist_ok=True)

HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://music.163.com"}
API = "https://music.163.com/api"


def _get(url: str, **params) -> dict:
    for attempt in range(3):
        try:
            resp = requests.get(url, params=params, headers=HEADERS, timeout=15)
            resp.raise_for_status()
            return resp.json()
        except (requests.RequestException, ValueError):
            if attempt == 2:
                raise
            time.sleep(1 + attempt)


def parse_playlist_id(text: str) -> int:
    """支持纯数字 id、网页/客户端链接、App 分享文案（含 163cn.tv 短链）。"""
    text = text.strip()
    if text.isdigit():
        return int(text)
    m = re.search(r"playlist(?:\?id=|/)(\d+)", text) or re.search(r"[?&]id=(\d+)", text)
    if m:
        return int(m.group(1))
    m = re.search(r"https?://163cn\.tv/\w+", text)
    if m:  # 短链：跟随跳转拿到真实地址
        real = requests.head(m.group(0), allow_redirects=True, timeout=10).url
        return parse_playlist_id(real)
    raise ValueError("无法从输入中识别歌单 id，请粘贴歌单链接或分享文案")


def _clean_lyric(lrc: str, max_chars: int = 160) -> str:
    """去掉时间轴、制作人员行和重复句，只保留开头一段歌词给 AI 参考。"""
    lines, seen = [], set()
    for line in lrc.splitlines():
        line = re.sub(r"\[[^\]]*\]", "", line).strip()
        if not line or re.match(r"^[^:：]{1,12}[:：]", line) or line in seen:
            continue
        seen.add(line)
        lines.append(line)
    return " / ".join(lines)[:max_chars]


def fetch_lyric(song_id: int) -> str:
    try:
        data = _get(f"{API}/song/lyric", id=song_id, lv=1, tv=-1)
    except Exception:
        return ""
    if data.get("nolyric") or data.get("pureMusic"):
        return "（纯音乐）"
    return _clean_lyric(data.get("lrc", {}).get("lyric", ""))


def fetch_playlist(pid: int, on_progress=None, refresh: bool = False) -> dict:
    """返回 {id, name, creator, songs: [{id, name, artists, album, year, lyric}]}，结果缓存到 data/。"""
    cache = DATA_DIR / f"playlist_{pid}.json"
    if cache.exists() and not refresh:
        return json.loads(cache.read_text(encoding="utf-8"))

    pl = _get(f"{API}/v6/playlist/detail", id=pid, n=100000).get("playlist")
    if not pl:
        raise ValueError("歌单不存在或未公开（请在网易云里把歌单设为公开）")
    ids = [t["id"] for t in pl["trackIds"]]

    songs = []
    for i in range(0, len(ids), 200):  # 歌曲详情接口分批查
        batch = ids[i:i + 200]
        c = json.dumps([{"id": x} for x in batch])
        for s in _get(f"{API}/v3/song/detail", c=c)["songs"]:
            year = time.localtime(s["publishTime"] / 1000).tm_year if s.get("publishTime") else None
            songs.append({
                "id": s["id"],
                "name": s["name"],
                "artists": " / ".join(a["name"] for a in s["ar"] if a.get("name")),
                "album": s["al"].get("name") or "",
                "year": year,
            })

    with ThreadPoolExecutor(8) as pool:
        for k, (song, lyric) in enumerate(zip(songs, pool.map(fetch_lyric, [s["id"] for s in songs])), 1):
            song["lyric"] = lyric
            if on_progress:
                on_progress(k, len(songs))

    result = {"id": pid, "name": pl["name"], "creator": pl["creator"]["nickname"], "songs": songs}
    cache.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    return result


def song_url(song_id: int) -> str:
    return f"https://music.163.com/#/song?id={song_id}"


def player_url(song_id: int) -> str:
    """网易云官方外链播放器（版权受限的歌曲可能无法播放）。"""
    return f"https://music.163.com/outchain/player?type=2&id={song_id}&auto=0&height=66"
