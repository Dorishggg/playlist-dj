"""QQ 音乐数据层：解析歌单链接、拉取歌曲与歌词。不涉及 AI。

只用网页端公开接口，无需登录；歌单需为公开状态。返回结构与 netease.fetch_playlist 相同，
歌曲 id 加上 ID_OFFSET，避免与网易云的 id 撞车（AI 标签缓存按 id 共享）。
"""

from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor

import requests

from netease import CN_IP, _clean_lyric

HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://y.qq.com/",
           "X-Real-IP": CN_IP, "X-Forwarded-For": CN_IP}  # 同网易云，应对海外服务器的地区限制
ID_OFFSET = 10 ** 11
PAGE = 500


def _musicu(module: str, method: str, param: dict) -> dict:
    body = {"comm": {"ct": 24, "cv": 0}, "req": {"module": module, "method": method, "param": param}}
    for attempt in range(3):
        try:
            resp = requests.post("https://u.y.qq.com/cgi-bin/musicu.fcg", json=body, headers=HEADERS, timeout=15)
            resp.raise_for_status()
            return resp.json()["req"]
        except (requests.RequestException, ValueError, KeyError):
            if attempt == 2:
                raise
            time.sleep(1 + attempt)


def parse_playlist_id(text: str) -> int:
    """支持网页链接（y.qq.com/n/ryqq/playlist/123）、App 分享链接（含 c6.y.qq.com 短链）。"""
    m = re.search(r"playlist/(\d+)", text) or re.search(r"[?&](?:id|disstid)=(\d+)", text)
    if m:
        return int(m.group(1))
    m = re.search(r"https?://\S*y\.qq\.com/\S+", text)
    if m:  # 短链：跟随跳转，从最终地址或页面里找歌单 id
        resp = requests.get(m.group(0), headers=HEADERS, timeout=10, allow_redirects=True)
        m2 = re.search(r"playlist/(\d+)", resp.url) or re.search(r"[?&](?:id|disstid)=(\d+)", resp.url) \
            or re.search(r"(?:disstid|playlist/)[\"'=:/\s]*(\d{6,})", resp.text)
        if m2:
            return int(m2.group(1))
    raise ValueError("无法从输入中识别 QQ 音乐歌单 id，请粘贴歌单链接或分享文案")


def fetch_lyric(mid: str) -> str:
    try:
        resp = requests.get("https://c.y.qq.com/lyric/fcgi-bin/fcg_query_lyric_new.fcg",
                            params={"songmid": mid, "format": "json", "nobase64": 1}, headers=HEADERS, timeout=15)
        lrc = resp.json().get("lyric", "")
    except Exception:  # noqa: BLE001
        return ""
    if "此歌曲为没有填词的纯音乐" in lrc:
        return "（纯音乐）"
    lrc = "\n".join(l for l in lrc.splitlines() if not re.match(r"\[(ti|ar|al|by|offset):", l))
    lines = _clean_lyric(lrc, max_chars=400).split(" / ")
    return " / ".join(lines[1:] if lines and " - " in lines[0] else lines)[:160]  # 首行是「歌名 - 歌手」


def song_url(mid: str) -> str:
    return f"https://y.qq.com/n/ryqq/songDetail/{mid}"


def fetch_playlist(pid: int, on_progress=None) -> dict:
    """返回 {id, name, creator, platform, songs: [{id, mid, url, name, artists, album, year, added, lyric}]}。不落盘。"""

    raw, info, added_ts, begin = [], None, [], 0
    while True:
        data = _musicu("music.srfDissInfo.aiDissInfo", "uniform_get_Dissinfo", {
            "disstid": pid, "userinfo": 1, "tag": 1, "orderlist": 1,
            "song_begin": begin, "song_num": PAGE, "onlysonglist": 0, "enc_host_uin": ""}).get("data") or {}
        if not data.get("dirinfo") or data.get("code", 0) != 0:
            raise ValueError("歌单不存在或未公开（请在 QQ 音乐里把歌单设为公开）")
        info = info or data["dirinfo"]
        raw += data.get("songlist") or []
        added_ts += data.get("vec_songid_newtime") or []  # 收藏时间，部分歌单为空
        begin += PAGE
        if not data.get("hasmore") or begin >= data.get("total_song_num", 0):
            break

    songs = []
    for k, s in enumerate(raw):
        pub = s.get("time_public") or ""
        ts = added_ts[k] if k < len(added_ts) and added_ts[k] else None
        songs.append({
            "id": ID_OFFSET + s["id"],
            "mid": s["mid"],
            "url": song_url(s["mid"]),
            "name": s.get("name") or s.get("title", ""),
            "artists": " / ".join(a["name"] for a in s.get("singer", []) if a.get("name")),
            "album": (s.get("album") or {}).get("name") or "",
            "cover": f"https://y.gtimg.cn/music/photo_new/T002R150x150M000{s['album']['mid']}.jpg"
                     if (s.get("album") or {}).get("mid") else "",
            "year": int(pub[:4]) if pub[:4].isdigit() and pub[:4] != "0000" else None,
            "added": time.strftime("%Y-%m-%d", time.localtime(ts)) if ts else None,
        })

    with ThreadPoolExecutor(8) as pool:
        for k, (song, lyric) in enumerate(zip(songs, pool.map(fetch_lyric, [s["mid"] for s in songs])), 1):
            song["lyric"] = lyric
            if on_progress:
                on_progress(k, len(songs))

    return {"id": pid, "name": info.get("title", ""), "creator": info.get("host_nick", ""),
            "platform": "QQ音乐", "songs": songs}


def user_playlists(qq: str) -> tuple[str, list[dict]]:
    """按 QQ 号列出用户创建的公开歌单，返回 (昵称, [{id, name, count, cover}])。

    「我喜欢」不在公开接口里，需要用分享链接导入。
    """
    resp = requests.get("https://c.y.qq.com/rsc/fcgi-bin/fcg_user_created_diss",
                        params={"hostuin": qq, "sin": 0, "size": 100, "r": 1, "format": "json"},
                        headers=HEADERS, timeout=15)
    resp.encoding = "utf-8"
    data = resp.json().get("data") or {}
    lists = [{"id": d["tid"], "name": d["diss_name"], "count": d["song_cnt"], "cover": d.get("diss_cover") or "",
              "liked": False}
             for d in data.get("disslist") or [] if d.get("tid") and d.get("song_cnt") and d.get("dir_show")]
    return data.get("hostname") or "", lists
