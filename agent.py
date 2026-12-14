"""AI 环节：歌曲理解（打标签）、情境选歌、歌单自动拆分。"""

from __future__ import annotations

import json
import random
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from llm import chat_json
from netease import DATA_DIR

TAG_CACHE = DATA_DIR / "tags.json"
TAG_BATCH = 30        # 每次请求标注的歌曲数
CHUNK = 250           # 选歌 / 归类时每次请求塞入的歌曲数
WORKERS = 4

# ---------------------------------------------------------------- 1. 歌曲理解

TAG_PROMPT = """你是资深乐评人和电台 DJ。根据歌名、歌手、专辑、年份和歌词片段，为每首歌标注听感信息。
你对这些歌手和歌曲的了解优先于歌词字面意思；不认识的歌就根据歌词与歌手风格合理推断。

对每首歌输出：
- lang：语种（华语/粤语/英语/日语/韩语/纯音乐/其他）
- genre：风格，1~2 个，如 流行、民谣、摇滚、R&B、说唱、电子、爵士、City Pop、古风、后摇、古典、影视原声
- mood：情绪，1~3 个词，如 温柔、伤感、治愈、热血、慵懒、孤独、甜蜜、怀旧、释怀、燃
- energy：能量/节奏 1~5（1 极安静，5 非常激烈）
- scenes：最适合的 2~3 个收听场景，如 深夜独处、通勤、学习专注、运动、开车、雨天、睡前、聚会、旅行、失恋
- desc：一句话（20 字以内）说清这首歌的听感，像给朋友安利那样

只输出 JSON：{"songs": [{"id": 歌曲id, "lang": "", "genre": [], "mood": [], "energy": 3, "scenes": [], "desc": ""}]}"""


def _song_brief(s: dict) -> str:
    year = f"({s['year']})" if s.get("year") else ""
    return f"id={s['id']} | {s['name']} - {s['artists']} | 专辑《{s['album']}》{year} | 歌词：{s.get('lyric') or '无'}"


def _tag_batch(batch: list[dict]) -> dict[str, dict]:
    content = "\n".join(_song_brief(s) for s in batch)
    out = chat_json([{"role": "system", "content": TAG_PROMPT}, {"role": "user", "content": content}])
    valid = {str(s["id"]) for s in batch}
    return {str(t["id"]): t for t in out.get("songs", []) if str(t.get("id")) in valid}


def load_tags() -> dict[str, dict]:
    return json.loads(TAG_CACHE.read_text(encoding="utf-8")) if TAG_CACHE.exists() else {}


def tag_songs(songs: list[dict], on_progress=None) -> dict[str, dict]:
    """为未标注过的歌打标签（结果按歌曲 id 全局缓存，换歌单也能复用）。返回全部标签。"""
    tags = load_tags()
    todo = [s for s in songs if str(s["id"]) not in tags]
    batches = [todo[i:i + TAG_BATCH] for i in range(0, len(todo), TAG_BATCH)]
    done = len(songs) - len(todo)
    with ThreadPoolExecutor(WORKERS) as pool:
        for batch, result in zip(batches, pool.map(_safe(_tag_batch, {}), batches)):
            tags.update(result)
            TAG_CACHE.write_text(json.dumps(tags, ensure_ascii=False), encoding="utf-8")
            done += len(batch)
            if on_progress:
                on_progress(done, len(songs))
    return tags


def _safe(fn, default):
    """单批请求失败不影响整体：返回空结果（标签下次运行会补标）。"""
    def wrapper(arg):
        try:
            return fn(arg)
        except Exception as e:  # noqa: BLE001
            print(f"[agent] 请求失败，跳过本批：{e}")
            return default
    return wrapper


def _line(s: dict, t: dict | None) -> str:
    """选歌时给模型看的紧凑描述。"""
    head = f"{s['id']}|{s['name']} - {s['artists']}|{s.get('year') or ''}"
    if not t:
        return head
    return (f"{head}|{t.get('lang', '')}|{'/'.join(t.get('genre', []))}|{'/'.join(t.get('mood', []))}"
            f"|能量{t.get('energy', '')}|{'/'.join(t.get('scenes', []))}|{t.get('desc', '')}")


def taste_profile(songs: list[dict], tags: dict) -> dict[str, Counter]:
    """统计歌单的语种 / 风格 / 情绪 / 场景分布（纯统计，不调用 AI）。"""
    prof = {k: Counter() for k in ("lang", "genre", "mood", "scenes")}
    for s in songs:
        t = tags.get(str(s["id"]))
        if not t:
            continue
        prof["lang"][t.get("lang", "未知")] += 1
        for k in ("genre", "mood", "scenes"):
            prof[k].update(t.get(k, []))
    return prof

# ---------------------------------------------------------------- 2. 情境选歌

SCREEN_PROMPT = """你是懂用户的私人电台 DJ。用户描述了此刻想听的场景/感觉，请从下面这批歌曲（用户自己收藏的）中挑出符合的候选。
每行格式：id|歌名 - 歌手|年份|语种|风格|情绪|能量(1~5)|适合场景|一句话听感
要求：理解用户描述背后的情绪、节奏、语种等隐含需求（例如"写代码"意味着不能太吵、人声不抢戏）；用户明确排除的一律不选。
最多挑 {k} 首，宁缺毋滥，给每首 0~100 的匹配分。
只输出 JSON：{{"picks": [{{"id": 歌曲id, "score": 85}}]}}"""

FINAL_PROMPT = """你是懂用户的私人电台 DJ。用户描述了此刻想听的场景/感觉，下面是从其收藏中初筛出的候选歌曲（含歌词片段）。
请完成：
1. 从中选出最合适的 {n} 首（不足则全选合格的），宁缺毋滥；
2. 按适合连续播放的顺序排列（考虑情绪和能量的起伏过渡，像 DJ 编排一样）；
3. 为每首写一句推荐理由（30 字以内），要具体地联系用户的场景，可以引用歌词，不要空话；
4. 给这张歌单起一个有感觉的标题，并写一段 50 字以内的导语。
只输出 JSON：{{"title": "", "intro": "", "songs": [{{"id": 歌曲id, "reason": ""}}]}}"""


def recommend(songs: list[dict], tags: dict, query: str, n: int = 15, on_stage=None) -> dict:
    """两阶段：分块初筛（并行）→ 结合歌词精排、编排顺序、写理由。"""
    by_id = {s["id"]: s for s in songs}
    chunks = [songs[i:i + CHUNK] for i in range(0, len(songs), CHUNK)]
    k = max(n, round(n * 2 / len(chunks))) if len(chunks) > 1 else n * 2

    def screen(chunk):
        lines = "\n".join(_line(s, tags.get(str(s["id"]))) for s in chunk)
        out = chat_json([
            {"role": "system", "content": SCREEN_PROMPT.format(k=k)},
            {"role": "user", "content": f"用户想听：{query}\n\n歌曲：\n{lines}"},
        ])
        return [p for p in out.get("picks", []) if p.get("id") in by_id]

    if on_stage:
        on_stage(f"初筛：AI 正在浏览 {len(songs)} 首收藏…")
    with ThreadPoolExecutor(WORKERS) as pool:
        picks = [p for res in pool.map(_safe(screen, []), chunks) for p in res]
    picks.sort(key=lambda p: -p.get("score", 0))
    cand = list(dict.fromkeys(p["id"] for p in picks))[: n * 3]
    if not cand:
        return {"title": "", "intro": "收藏里没有找到符合这个场景的歌，换个描述试试？", "songs": []}

    if on_stage:
        on_stage(f"精排：从 {len(cand)} 首候选中编排歌单、撰写推荐理由…")
    lines = "\n".join(f"{_line(by_id[i], tags.get(str(i)))}|歌词：{by_id[i].get('lyric', '')}" for i in cand)
    out = chat_json([
        {"role": "system", "content": FINAL_PROMPT.format(n=n)},
        {"role": "user", "content": f"用户想听：{query}\n\n候选：\n{lines}"},
    ])
    result, seen = [], set()
    for item in out.get("songs", []):
        sid = item.get("id")
        if sid in by_id and sid not in seen:  # 丢弃模型编造的 id 和重复
            seen.add(sid)
            result.append({**by_id[sid], "reason": item.get("reason", "")})
    return {"title": out.get("title", ""), "intro": out.get("intro", ""), "songs": result[:n]}

# ---------------------------------------------------------------- 3. 歌单自动拆分

DESIGN_PROMPT = """你是歌单策划。下面是一个用户收藏歌单的标签统计和随机抽样。
请设计 {k} 个子歌单，把这个大歌单按"什么时候/什么心情听"拆开。要求：
- 子歌单之间边界清楚、尽量不重叠，合起来能覆盖大部分歌曲；
- 贴合这个用户的实际口味（依据统计），不要套模板；
- 名字有感觉（10 字以内），并用一句话写清楚收录标准。
只输出 JSON：{{"groups": [{{"name": "", "rule": ""}}]}}"""

ASSIGN_PROMPT = """把每首歌归入最合适的一个子歌单；都不合适就归入"其他"。
子歌单：
{groups}
每行歌曲格式：id|歌名 - 歌手|年份|语种|风格|情绪|能量|场景|听感
只输出 JSON：{{"assign": [{{"id": 歌曲id, "group": "子歌单名"}}]}}"""


def organize(songs: list[dict], tags: dict, k: int = 6, on_stage=None) -> list[dict]:
    """返回 [{name, rule, songs}]，最后一组为"其他"（若有）。"""
    prof = taste_profile(songs, tags)
    stats = "\n".join(f"{key}: " + "，".join(f"{w}×{c}" for w, c in cnt.most_common(15)) for key, cnt in prof.items())
    sample = random.Random(0).sample(songs, min(80, len(songs)))
    if on_stage:
        on_stage("AI 正在根据你的口味设计子歌单…")
    design = chat_json([
        {"role": "system", "content": DESIGN_PROMPT.format(k=k)},
        {"role": "user", "content": f"共 {len(songs)} 首。\n标签统计：\n{stats}\n\n抽样：\n"
                                    + "\n".join(_line(s, tags.get(str(s["id"]))) for s in sample)},
    ])
    groups = [g for g in design.get("groups", []) if g.get("name")]
    names = {g["name"] for g in groups}
    group_desc = "\n".join(f"- {g['name']}：{g['rule']}" for g in groups)

    by_id = {s["id"]: s for s in songs}
    chunks = [songs[i:i + CHUNK] for i in range(0, len(songs), CHUNK)]

    def assign(chunk):
        out = chat_json([
            {"role": "system", "content": ASSIGN_PROMPT.format(groups=group_desc)},
            {"role": "user", "content": "\n".join(_line(s, tags.get(str(s["id"]))) for s in chunk)},
        ])
        return out.get("assign", [])

    if on_stage:
        on_stage(f"AI 正在把 {len(songs)} 首歌分进 {len(groups)} 个子歌单…")
    with ThreadPoolExecutor(WORKERS) as pool:
        pairs = [a for res in pool.map(_safe(assign, []), chunks) for a in res]

    buckets = {g["name"]: [] for g in groups} | {"其他": []}
    placed = set()
    for a in pairs:
        sid = a.get("id")
        if sid in by_id and sid not in placed:
            placed.add(sid)
            buckets[a.get("group") if a.get("group") in names else "其他"].append(by_id[sid])
    buckets["其他"] += [s for s in songs if s["id"] not in placed]  # 漏分的歌兜底
    rules = {g["name"]: g["rule"] for g in groups} | {"其他": "没有明显归属的歌"}
    return [{"name": nm, "rule": rules[nm], "songs": ss} for nm, ss in buckets.items() if ss]
