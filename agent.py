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
WORKERS = 6

# 固定的两级风格体系：主风格（每首歌唯一）→ 细分风格。标签只能从这里选，避免同义词泛滥。
TAXONOMY = {
    "流行": ["华语流行", "欧美流行", "K-Pop", "J-Pop", "抒情流行", "合成器流行", "独立流行", "City Pop"],
    "R&B": ["当代 R&B", "新灵魂乐", "灵魂乐", "放克"],
    "说唱": ["旋律说唱", "Trap", "Boom Bap", "流行说唱"],
    "摇滚": ["流行摇滚", "另类 / 独立摇滚", "朋克", "金属", "后摇", "英伦摇滚"],
    "电子": ["EDM / 舞曲", "House", "Future Bass", "Lo-Fi", "氛围电子"],
    "民谣": ["华语民谣", "欧美民谣", "乡村", "原声弹唱"],
    "爵士": ["爵士", "Bossa Nova", "蓝调", "摇摆"],
    "古典 / 纯音乐": ["古典", "钢琴曲", "新世纪 / 轻音乐", "管弦 / 交响"],
    "原声": ["影视原声", "游戏原声", "动漫歌曲", "音乐剧"],
    "国风": ["古风", "民族 / 戏曲", "国风流行"],
    "世界音乐": ["拉丁", "雷鬼", "其他地区"],
}
LANGS = ["华语", "粤语", "英语", "日语", "韩语", "纯音乐", "其他"]
MOODS = ["快乐", "甜蜜", "温柔", "治愈", "浪漫", "平静", "慵懒", "怀旧", "伤感", "孤独", "心碎", "释怀",
         "热血", "自信", "酷", "暗黑", "梦幻", "紧张"]

# 生成文字的统一要求，减少「AI 腔」
VOICE = """文字要求：像一个懂音乐的朋友随口说的话，具体、克制、口语化。
不用「仿佛 / 宛如 / 交织 / 诠释 / 灵魂 / 完美 / 治愈心灵」这类辞藻，不用排比、不用感叹号，不要空泛的赞美。
能说出具体的东西就别说感受：编曲里的某件乐器、某句歌词、某个节奏特点。"""

# ---------------------------------------------------------------- 1. 歌曲理解

TAG_PROMPT = f"""你是资深乐评人。根据歌名、歌手、专辑、年份和歌词片段，为每首歌标注听感信息。
你对这些歌手和歌曲的了解优先于歌词字面意思；不认识的歌根据歌手与歌词合理推断。

对每首歌输出：
- lang：语种，只能从 {"、".join(LANGS)} 中选一个（以主唱语言为准，无人声为纯音乐）
- style：主风格，只能从下面的主风格中选一个
- genre：细分风格，1~2 个，只能从所选主风格下面的细分里选
- mood：情绪，1~2 个，只能从 {"、".join(MOODS)} 中选
- energy：能量/节奏 1~5（1 极安静，5 非常激烈）
- scenes：最适合的 2~3 个收听场景，如 深夜独处、通勤、学习专注、运动、开车、雨天、睡前、聚会、旅行、失恋
- desc：一句话（20 字以内）说清这首歌听起来是什么样，说具体特点，不要形容词堆砌

风格体系（主风格：细分）：
{chr(10).join(f"- {k}：{'、'.join(v)}" for k, v in TAXONOMY.items())}

判定规则（按这首歌最核心的听感判断，而不是歌手的标签）：
- 华语/欧美的抒情慢歌归「流行 → 抒情流行」，不要归民谣；民谣指以木吉他等原声乐器为主、编曲朴素的歌
- 以演唱为主、只有一段说唱的归流行；以说唱为主的归说唱
- 影视剧/游戏/动漫里的歌，如果本身就是一首明确的流行/摇滚歌，按音乐本身归类；只有配乐、主题曲式的作品才归「原声」
- 古风、带民乐配器的中文歌归「国风」；纯器乐按配器归「古典 / 纯音乐」或「电子」
- K-Pop、J-Pop 指韩国、日本的偶像/主流流行

只输出 JSON：{{"songs": [{{"id": 歌曲id, "lang": "", "style": "", "genre": [], "mood": [], "energy": 3, "scenes": [], "desc": ""}}]}}"""

_SUB_TO_STYLE = {sub: style for style, subs in TAXONOMY.items() for sub in subs}


def _normalize(t: dict) -> dict:
    """把模型输出收敛到固定词表内。"""
    style = t.get("style")
    subs = [g for g in t.get("genre", []) if g in _SUB_TO_STYLE]
    if style not in TAXONOMY:
        style = _SUB_TO_STYLE[subs[0]] if subs else "流行"
    t["style"] = style
    t["genre"] = [g for g in subs if _SUB_TO_STYLE[g] == style][:2]
    t["mood"] = [m for m in t.get("mood", []) if m in MOODS][:2]
    t["lang"] = t.get("lang") if t.get("lang") in LANGS else "其他"
    return t


def _id(x) -> int | None:
    """模型返回的 id 有时是字符串，有时是数字，统一成 int。"""
    try:
        return int(x)
    except (TypeError, ValueError):
        return None


def _song_brief(s: dict) -> str:
    year = f"({s['year']})" if s.get("year") else ""
    return f"id={s['id']} | {s['name']} - {s['artists']} | 专辑《{s['album']}》{year} | 歌词：{s.get('lyric') or '无'}"


def _tag_batch(batch: list[dict]) -> dict[str, dict]:
    content = "\n".join(_song_brief(s) for s in batch)
    out = chat_json([{"role": "system", "content": TAG_PROMPT}, {"role": "user", "content": content}])
    valid = {str(s["id"]) for s in batch}
    return {str(t["id"]): _normalize(t) for t in out.get("songs", []) if str(t.get("id")) in valid}


def load_tags() -> dict[str, dict]:
    """只返回按当前风格体系标注过的标签；旧格式的会在下次导入时重新标注。"""
    if not TAG_CACHE.exists():
        return {}
    tags = json.loads(TAG_CACHE.read_text(encoding="utf-8"))
    return {k: v for k, v in tags.items() if "style" in v}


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
    return (f"{head}|{t.get('lang', '')}|{t.get('style', '')}:{'/'.join(t.get('genre', []))}|{'/'.join(t.get('mood', []))}"
            f"|能量{t.get('energy', '')}|{'/'.join(t.get('scenes', []))}|{t.get('desc', '')}")


def taste_profile(songs: list[dict], tags: dict) -> dict[str, Counter]:
    """统计歌单的语种 / 风格 / 情绪 / 场景分布（纯统计，不调用 AI）。"""
    prof = {k: Counter() for k in ("lang", "style", "genre", "mood", "scenes")}
    for s in songs:
        t = tags.get(str(s["id"]))
        if not t:
            continue
        prof["lang"][t.get("lang", "其他")] += 1
        prof["style"][t.get("style", "流行")] += 1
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
FINAL_PROMPT += chr(10) * 2 + VOICE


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
        return [{**p, "id": _id(p.get("id"))} for p in out.get("picks", []) if _id(p.get("id")) in by_id]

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
        sid = _id(item.get("id"))
        if sid in by_id and sid not in seen:  # 丢弃模型编造的 id 和重复
            seen.add(sid)
            result.append({**by_id[sid], "reason": item.get("reason", "")})
    return {"title": out.get("title", ""), "intro": out.get("intro", ""), "songs": result[:n]}


REFINE_PROMPT = """你是懂用户的私人电台 DJ，刚为用户编好一张歌单，现在用户提出了修改意见。
你会拿到：原始需求、当前歌单（按播放顺序，带编号）、可替换的候选歌（来自用户收藏，含标签和歌词片段）。
请按修改意见调整：
- 只改用户要求改的部分，其余尽量保留原顺序；
- 新加入的歌只能来自候选，不能编造；
- 整体重新检查播放顺序是否自然，被替换的位置给出新的推荐理由，保留的歌可沿用原理由；
- 标题和导语如需要就更新；
- change 字段用一句话告诉用户你改了什么。
只输出 JSON：{"title": "", "intro": "", "change": "", "songs": [{"id": 歌曲id, "reason": ""}]}"""
REFINE_PROMPT += chr(10) * 2 + VOICE


def refine(songs: list[dict], tags: dict, query: str, current: dict, feedback: str, on_stage=None) -> dict:
    """对话式微调：先按「原需求 + 修改意见」检索新候选，再让模型在当前歌单上做增删改。"""
    by_id = {s["id"]: s for s in songs}
    cur_ids = {s["id"] for s in current["songs"]}
    n = len(current["songs"])
    if on_stage:
        on_stage("正在根据你的意见从收藏里找替补…")
    pool_rec = recommend([s for s in songs if s["id"] not in cur_ids], tags,
                         f"{query}；另外：{feedback}", n, on_stage=None)
    cand = [s["id"] for s in pool_rec["songs"]]

    def fmt(sid, reason=None):
        s = by_id[sid]
        extra = f"|原理由：{reason}" if reason is not None else f"|歌词：{s.get('lyric', '')}"
        return _line(s, tags.get(str(sid))) + extra

    cur_lines = "\n".join(f"{i}. {fmt(s['id'], s.get('reason', ''))}" for i, s in enumerate(current["songs"], 1))
    if on_stage:
        on_stage("DJ 正在调整歌单…")
    out = chat_json([
        {"role": "system", "content": REFINE_PROMPT},
        {"role": "user", "content": f"原始需求：{query}\n修改意见：{feedback}\n\n"
                                    f"当前歌单《{current['title']}》：\n{cur_lines}\n\n"
                                    f"候选：\n" + ("\n".join(fmt(x) for x in cand) or "（无）")},
    ])
    result, seen = [], set()
    for item in out.get("songs", []):
        sid = _id(item.get("id"))
        if sid in by_id and sid not in seen:
            seen.add(sid)
            result.append({**by_id[sid], "reason": item.get("reason", "")})
    if not result:
        raise RuntimeError("调整失败，换个说法试试？")
    return {"title": out.get("title") or current["title"], "intro": out.get("intro") or current["intro"],
            "change": out.get("change", ""), "songs": result}

# ---------------------------------------------------------------- 3. 情绪过渡歌单

JOURNEY_PROMPT = """你是音乐治疗师兼 DJ。用户想用一段音乐把情绪从「起点」带到「终点」。
依据音乐治疗中的「同质原理」（ISO principle）：先播放与当前情绪一致的音乐建立共鸣，再逐步改变情绪色彩与能量，最后停在目标状态。
请从候选中选出 {n} 首，排成一条平滑的情绪曲线（第一首贴合起点，最后一首贴合终点，中间每一步只迈一小步）。
每首给出：
- id
- energy：这首歌在曲线上的能量 1~5（以标签为准，可微调）
- valence：情绪效价 1~5（1 很低落/紧张，5 很明亮/放松）
- stage：所处阶段（共鸣 / 过渡 / 抵达）
- reason：一句话（30 字以内）说明这一步在情绪上起什么作用
再写一段 60 字以内的说明，概括这条曲线怎么走。
只输出 JSON：{{"title": "", "intro": "", "songs": [{{"id": 歌曲id, "energy": 3, "valence": 3, "stage": "", "reason": ""}}]}}"""
JOURNEY_PROMPT += chr(10) * 2 + VOICE


def journey(songs: list[dict], tags: dict, start: str, end: str, n: int = 10, on_stage=None) -> dict:
    """情绪过渡：分别为起点、终点、中间态检索候选，再由模型编排成一条情绪曲线。"""
    by_id = {s["id"]: s for s in songs}
    queries = [f"此刻的情绪：{start}（要和这种情绪共鸣，而不是强行扭转）",
               f"介于「{start}」和「{end}」之间的过渡状态",
               f"目标状态：{end}"]
    if on_stage:
        on_stage(f"正在为「{start} → {end}」的每个阶段找歌…")
    with ThreadPoolExecutor(3) as pool:
        parts = list(pool.map(_safe(lambda q: recommend(songs, tags, q, n)["songs"], []), queries))
    cand = list(dict.fromkeys(s["id"] for part in parts for s in part))
    if not cand:
        raise RuntimeError("收藏里没找到合适的歌，换个描述试试？")

    if on_stage:
        on_stage(f"从 {len(cand)} 首候选中编排情绪曲线…")
    lines = "\n".join(f"{_line(by_id[i], tags.get(str(i)))}|歌词：{by_id[i].get('lyric', '')}" for i in cand)
    out = chat_json([
        {"role": "system", "content": JOURNEY_PROMPT.format(n=n)},
        {"role": "user", "content": f"起点：{start}\n终点：{end}\n\n候选：\n{lines}"},
    ])
    result, seen = [], set()
    for item in out.get("songs", []):
        sid = _id(item.get("id"))
        if sid in by_id and sid not in seen:
            seen.add(sid)
            result.append({**by_id[sid], **{key: item.get(key) for key in ("energy", "valence", "stage", "reason")}})
    return {"title": out.get("title", ""), "intro": out.get("intro", ""), "songs": result}

# ---------------------------------------------------------------- 4. 音乐编年史

CHRONICLE_PROMPT = """你是一位擅长写人物传记的乐评人。下面是一位用户按时间顺序收藏歌曲的记录，已按时间分成若干阶段，
每个阶段给出：时间范围、收藏数量、语种/风格/情绪统计、以及代表歌曲（含标签和一句话听感）。
请把它写成一部这个人的「音乐编年史」：
- 为每个阶段写一章：章节名（有文学感，12 字以内）、正文（80~150 字，第二人称「你」，描述这段时间口味的特点和变化，
  可以对背后的生活状态做温和、有分寸的推测，用「也许」「或许」这样的语气，不要下断言，不要煽情过度）、
  并从代表歌曲里挑 3 首「本章主题曲」（给 id 和一句话理由）；
- 章与章之间要体现变化和延续（例如某种风格从什么时候出现、什么时候淡出）；
- 最后写一段总结（80 字以内）和一个概括这个人音乐性格的称号（8 字以内）。
只输出 JSON：{"title": "编年史总标题", "chapters": [{"period": 阶段序号, "name": "", "text": "", "songs": [{"id": 歌曲id, "reason": ""}]}], "summary": "", "persona": ""}"""
CHRONICLE_PROMPT += chr(10) * 2 + VOICE


def _periods(songs: list[dict], max_periods: int = 6) -> list[list[dict]]:
    """按收藏时间切分阶段：以半年为单位，再把过小的相邻阶段合并，最多 max_periods 段。"""
    dated = sorted((s for s in songs if s.get("added")), key=lambda s: s["added"])
    if not dated:
        return []
    buckets: dict[str, list] = {}
    for s in dated:
        y, m = s["added"][:4], int(s["added"][5:7])
        buckets.setdefault(f"{y}-{'H1' if m <= 6 else 'H2'}", []).append(s)
    groups = list(buckets.values())
    min_size = max(15, len(dated) // (max_periods * 2))
    while len(groups) > 1 and (len(groups) > max_periods or min(len(g) for g in groups) < min_size):
        i = min(range(len(groups)), key=lambda j: len(groups[j]))
        # 与较小的相邻阶段合并
        j = i - 1 if i == len(groups) - 1 or (i > 0 and len(groups[i - 1]) <= len(groups[i + 1])) else i + 1
        a, b = sorted((i, j))
        groups[a:b + 1] = [groups[a] + groups[b]]
    return groups


def chronicle(songs: list[dict], tags: dict, on_stage=None) -> dict:
    """返回 {title, persona, summary, chapters: [{name, text, start, end, count, stats, songs}]}。"""
    periods = _periods(songs)
    if not periods:
        raise RuntimeError("这个歌单没有收藏时间信息，无法生成编年史")
    by_id = {s["id"]: s for s in songs}
    if on_stage:
        on_stage(f"按收藏时间分成 {len(periods)} 个阶段，正在统计每个阶段的口味…")
    blocks, meta = [], []
    for i, g in enumerate(periods):
        prof = taste_profile(g, tags)
        stats = "；".join(f"{lbl}：" + "，".join(f"{w}×{c}" for w, c in prof[key].most_common(6))
                         for key, lbl in [("lang", "语种"), ("style", "主风格"), ("genre", "细分风格"), ("mood", "情绪")])
        # 代表歌曲：优先取该阶段最常见风格的歌，再随机补足，保证多样
        top_styles = {w for w, _ in prof["style"].most_common(3)}
        rng = random.Random(i)
        typical = [s for s in g if tags.get(str(s["id"]), {}).get("style") in top_styles]
        sample = rng.sample(typical, min(15, len(typical)))
        rest = [s for s in g if s not in sample]
        sample += rng.sample(rest, min(25 - len(sample), len(rest)))
        start, end = g[0]["added"], g[-1]["added"]
        meta.append({"start": start, "end": end, "count": len(g), "stats": prof})
        blocks.append(f"## 阶段{i}：{start} ~ {end}，收藏 {len(g)} 首\n{stats}\n代表歌曲：\n"
                      + "\n".join(_line(s, tags.get(str(s["id"]))) for s in sample))
    if on_stage:
        on_stage("乐评人正在执笔…")
    out = chat_json([
        {"role": "system", "content": CHRONICLE_PROMPT},
        {"role": "user", "content": "\n\n".join(blocks)},
    ], temperature=0.7)
    chapters = []
    for ch in out.get("chapters", []):
        i = _id(ch.get("period"))
        if not isinstance(i, int) or not 0 <= i < len(periods):
            continue
        picked = [{**by_id[_id(x.get("id"))], "reason": x.get("reason", "")}
                  for x in ch.get("songs", []) if _id(x.get("id")) in by_id]
        chapters.append({**meta[i], "name": ch.get("name", ""), "text": ch.get("text", ""), "songs": picked})
    return {"title": out.get("title", ""), "persona": out.get("persona", ""),
            "summary": out.get("summary", ""), "chapters": chapters}

# ---------------------------------------------------------------- 5. 人生分镜配乐

STORYBOARD_PROMPT = """你是电影导演兼配乐总监。用户给了一段文字（可能是一天的流水账、日记、游记、诗或小说片段）。
请把它当作一部短片的剧本，拆成 {lo}~{hi} 个分镜（按时间或情绪转折切分，不要硬凑）。每个分镜给出：
- title：分镜名（10 字以内，有画面感）
- time：时间/地点标记，如「07:30 · 出租屋」；原文没有就根据内容合理推断
- shot：镜头描写，用电影分镜的语言写一句画面（30 字以内）
- music：这一幕需要怎样的配乐（情绪、能量、节奏、语种偏好等，给选歌用）
- energy：期望的配乐能量 1~5
再给整部短片起一个片名，并写一句宣传语（tagline）。
只输出 JSON：{{"film": "", "tagline": "", "scenes": [{{"title": "", "time": "", "shot": "", "music": "", "energy": 3}}]}}"""
STORYBOARD_PROMPT += chr(10) * 2 + VOICE

SCENE_SCREEN_PROMPT = """你是电影配乐总监。下面是一部短片的若干分镜及配乐需求，以及一批用户收藏的歌曲。
为每个分镜从这批歌中挑出最多 {k} 首合适的候选，并给 0~100 的匹配分；没有合适的就留空。
每行歌曲格式：id|歌名 - 歌手|年份|语种|风格|情绪|能量(1~5)|适合场景|一句话听感
只输出 JSON：{{"picks": [{{"scene": 分镜序号, "id": 歌曲id, "score": 85}}]}}"""

SCENE_FINAL_PROMPT = """你是电影配乐总监，正在为一部短片定稿原声带。下面是各分镜及其候选歌曲（含歌词片段）。
请为每个分镜选 {per} 首歌作为 BGM（同一首歌不能出现在两个分镜），要求：
- 贴合这一幕的画面和情绪，相邻分镜之间的音乐过渡要自然，整体有起承转合；
- 为每首写一句配乐说明（30 字以内），像导演解说为什么这里放这首歌，最好联系歌词或具体画面；
- 候选里实在没有合适的，可以少选，但不要编造歌曲。
只输出 JSON：{{"scenes": [{{"scene": 分镜序号, "songs": [{{"id": 歌曲id, "reason": ""}}]}}]}}"""
SCENE_FINAL_PROMPT += chr(10) * 2 + VOICE


def soundtrack(songs: list[dict], tags: dict, text: str, per: int = 2, on_stage=None) -> dict:
    """文字 → 分镜 → 每个分镜配 BGM。返回 {film, tagline, scenes: [{title, time, shot, music, songs}]}。"""
    by_id = {s["id"]: s for s in songs}
    if on_stage:
        on_stage("导演正在读剧本、拆分镜…")
    board = chat_json([
        {"role": "system", "content": STORYBOARD_PROMPT.format(lo=3, hi=6)},
        {"role": "user", "content": text},
    ], temperature=0.7)
    scenes = board.get("scenes", [])[:8]
    if not scenes:
        raise RuntimeError("没能从这段文字中拆出分镜，换一段试试？")
    scene_desc = "\n".join(f"分镜{i}：{s.get('title')}（{s.get('time')}）画面：{s.get('shot')}；配乐需求：{s.get('music')}；能量 {s.get('energy')}"
                           for i, s in enumerate(scenes))

    chunks = [songs[i:i + CHUNK] for i in range(0, len(songs), CHUNK)]
    k = max(per * 2, round(per * 6 / len(chunks)))

    def screen(chunk):
        lines = "\n".join(_line(s, tags.get(str(s["id"]))) for s in chunk)
        out = chat_json([
            {"role": "system", "content": SCENE_SCREEN_PROMPT.format(k=k)},
            {"role": "user", "content": f"分镜：\n{scene_desc}\n\n歌曲：\n{lines}"},
        ])
        return [{**p, "id": _id(p.get("id"))} for p in out.get("picks", []) if _id(p.get("id")) in by_id]

    if on_stage:
        on_stage(f"拆出 {len(scenes)} 个分镜，正在从 {len(songs)} 首收藏里试听候选…")
    with ThreadPoolExecutor(WORKERS) as pool:
        picks = [p for res in pool.map(_safe(screen, []), chunks) for p in res]
    cands = {i: [] for i in range(len(scenes))}
    for p in sorted(picks, key=lambda p: -p.get("score", 0)):
        c = cands.get(_id(p.get("scene")))
        if c is not None and p["id"] not in c and len(c) < per * 4:
            c.append(p["id"])

    if on_stage:
        on_stage("配乐定稿：为每一幕挑选 BGM、撰写导演解说…")
    blocks = []
    for i, ids in cands.items():
        lines = "\n".join(f"{_line(by_id[x], tags.get(str(x)))}|歌词：{by_id[x].get('lyric', '')}" for x in ids)
        blocks.append(f"## 分镜{i}：{scenes[i].get('title')}（{scenes[i].get('time')}）\n画面：{scenes[i].get('shot')}\n"
                      f"配乐需求：{scenes[i].get('music')}\n候选：\n{lines or '（无）'}")
    out = chat_json([
        {"role": "system", "content": SCENE_FINAL_PROMPT.format(per=per)},
        {"role": "user", "content": "\n\n".join(blocks)},
    ])
    used = set()
    for s in scenes:
        s["songs"] = []
    for item in out.get("scenes", []):
        i = _id(item.get("scene"))
        if not isinstance(i, int) or not 0 <= i < len(scenes):
            continue
        for x in item.get("songs", []):
            sid = _id(x.get("id"))
            if sid in by_id and sid not in used:  # 丢弃编造的 id，同一首歌只用一次
                used.add(sid)
                scenes[i]["songs"].append({**by_id[sid], "reason": x.get("reason", "")})
    return {"film": board.get("film", ""), "tagline": board.get("tagline", ""), "scenes": scenes}

# ---------------------------------------------------------------- 6. 歌单自动拆分

DESIGN_PROMPT = """你是歌单策划。下面是一个用户收藏歌单的标签统计和随机抽样。
请设计 {k} 个子歌单，把这个大歌单按"什么时候/什么心情听"拆开。要求：
- 子歌单之间边界清楚、尽量不重叠，合起来能覆盖大部分歌曲；
- 贴合这个用户的实际口味（依据统计），不要套模板；
- 名字有感觉（10 字以内），并用一句话写清楚收录标准。
只输出 JSON：{{"groups": [{{"name": "", "rule": ""}}]}}"""
DESIGN_PROMPT += chr(10) * 2 + VOICE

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
        sid = _id(a.get("id"))
        if sid in by_id and sid not in placed:
            placed.add(sid)
            buckets[a.get("group") if a.get("group") in names else "其他"].append(by_id[sid])
    buckets["其他"] += [s for s in songs if s["id"] not in placed]  # 漏分的歌兜底
    rules = {g["name"]: g["rule"] for g in groups} | {"其他": "没有明显归属的歌"}
    return [{"name": nm, "rule": rules[nm], "songs": ss} for nm, ss in buckets.items() if ss]
