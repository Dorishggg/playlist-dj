"""收藏夹 DJ：一句话从你的网易云 / QQ 音乐收藏里点歌。启动：streamlit run app.py"""

import html
import re
from collections import Counter

import altair as alt
import pandas as pd
import streamlit as st

import agent
import netease
import qqmusic

st.set_page_config(page_title="收藏夹 DJ", page_icon="🎧", layout="wide")

# 版式：暖白纸面 + 衬线标题，歌曲以「封面 + 曲目信息 + 标签」的唱片目录形式呈现
st.html("""
<style>
.block-container {max-width: 1080px; padding-top: 2.5rem;}
.masthead {border-bottom: 1px solid #1f1d1a; padding-bottom: .6rem; margin-bottom: 1.2rem;}
.masthead .name {font-family: 'Noto Serif SC', serif; font-size: 2.4rem; font-weight: 700; line-height: 1.1;}
.masthead .sub {color: #6b665e; font-size: .95rem; margin-top: .35rem;}
.eyebrow {font-size: .75rem; letter-spacing: .18em; color: #8a847a;}
.pl-head {display: flex; align-items: baseline; gap: .8rem; flex-wrap: wrap; margin: .2rem 0 1rem;}
.pl-head .t {font-family: 'Noto Serif SC', serif; font-size: 1.5rem; font-weight: 700;}
.pl-head .m {color: #6b665e; font-size: .9rem;}
.result-title {font-family: 'Noto Serif SC', serif; font-size: 1.7rem; font-weight: 700; margin: .4rem 0 .2rem;}
.result-intro {color: #4a463f; font-size: .98rem; max-width: 46rem; margin-bottom: .8rem; line-height: 1.75;}
.track {display: grid; grid-template-columns: 2rem 56px 1fr; gap: .9rem; align-items: start;
        padding: .8rem 0; border-top: 1px solid #e4dfd6;}
.track .no {font-family: 'Noto Serif SC', serif; color: #a39d92; font-size: 1.05rem; padding-top: .15rem; text-align: right;}
.track img, .track .ph {width: 56px; height: 56px; border-radius: 4px; object-fit: cover; background: #e9e4db;}
.track .name {font-weight: 600; font-size: 1rem;}
.track .name a {color: #1f1d1a; text-decoration: none;}
.track .name a:hover {text-decoration: underline;}
.track .artist {color: #6b665e; font-size: .88rem; margin-left: .5rem; font-weight: 400;}
.track .tags {margin-top: .3rem; display: flex; flex-wrap: wrap; gap: .3rem;}
.tag {font-size: .74rem; padding: .05rem .45rem; border-radius: 3px; background: #efeae2; color: #4a463f; white-space: nowrap;}
.tag.style {background: #1f1d1a; color: #faf8f5;}
.tag.stage {background: #f6e3df; color: #8f2c20;}
.track .note {margin-top: .4rem; color: #3b3832; font-size: .92rem; line-height: 1.65;}
.scene {margin: 1.8rem 0 .4rem;}
.scene .no {font-family: 'Noto Serif SC', serif; color: #c8402f; font-size: .85rem; letter-spacing: .15em;}
.scene .t {font-family: 'Noto Serif SC', serif; font-size: 1.25rem; font-weight: 700;}
.scene .shot {color: #6b665e; font-size: .9rem; margin-top: .15rem;}
.chapter {margin: 2rem 0 .3rem;}
.chapter .when {color: #8a847a; font-size: .82rem; letter-spacing: .05em;}
.chapter .t {font-family: 'Noto Serif SC', serif; font-size: 1.35rem; font-weight: 700;}
.chapter .body {line-height: 1.9; color: #2c2a26; margin: .5rem 0 .6rem; max-width: 46rem;}
.persona {display: inline-block; border: 1px solid #1f1d1a; padding: .15rem .6rem; font-size: .9rem; margin: .3rem 0 .8rem;}
.log {color: #6b665e; font-size: .88rem; border-left: 2px solid #c8402f; padding-left: .7rem; margin: .3rem 0;}
.hint {color: #8a847a; font-size: .85rem;}
</style>
""")

EXAMPLES = [
    "下雨天在家写代码，不要太吵，最好带点爵士味",
    "加班到凌晨一个人开车回家",
    "周末早上做饭，想要轻快明亮一点",
    "跑步 5 公里，需要能一直往前冲的歌",
    "失恋了但不想听太丧的",
    "想家的时候",
]
RESULT_KEYS = ("rec", "rec_log", "film", "journey", "chron", "groups")
# 分类色：经 dataviz 校验（色盲区分度、相邻色差均通过）；最后一位是「其他」用的中性灰
CATEGORICAL = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#4a3aa7", "#b8b2a7"]


def use_playlist(p):
    st.session_state.pl = p
    for key in RESULT_KEYS:  # 换歌单后清空上一个歌单的结果
        st.session_state.pop(key, None)


st.html("""<div class="masthead"><div class="eyebrow">PLAYLIST COMPANION</div>
<div class="name">收藏夹 DJ</div>
<div class="sub">收藏了上千首，却总在听那几十首。说一句此刻的场景，从你自己的收藏里挑歌。</div></div>""")


def do_import(platform_, pid):
    """拉取歌单并整理标签，完成后进入主界面。"""
    fetch = qqmusic.fetch_playlist if platform_ == "QQ音乐" else netease.fetch_playlist
    try:
        bar = st.progress(0.0, "读取歌曲和歌词")
        p = fetch(pid, lambda k, n: bar.progress(k / n, f"读取歌词 {k}/{n}"))
        bar.progress(0.0, "整理每首歌的风格和情绪")
        agent.tag_songs(p["songs"], lambda k, n: bar.progress(k / n, f"整理风格和情绪 {k}/{n}"))
        use_playlist(p)
        st.rerun()
    except Exception as e:  # noqa: BLE001
        st.error(f"导入失败：{e}")


def playlist_cards(platform_, lists, key):
    """把用户的歌单列成可点选的卡片，「我喜欢」置顶。"""
    lists = sorted(lists, key=lambda p: not p["liked"])
    for p in lists:
        c1, c2, c3 = st.columns([1, 6, 2], vertical_alignment="center")
        if p["cover"]:
            c1.image(p["cover"], width=48)
        c2.markdown(f"**{p['name']}**  \n<span class='hint'>{p['count']} 首"
                    f"{'　·　我喜欢的音乐' if p['liked'] else ''}</span>", unsafe_allow_html=True)
        if c3.button("导入", key=f"{key}_{p['id']}", type="primary" if p["liked"] else "secondary",
                     width="stretch"):
            st.session_state.importing = (platform_, p["id"])
            st.rerun()


def import_page():
    if "importing" in st.session_state:  # 点选后单独一轮渲染进度条
        do_import(*st.session_state.pop("importing"))
        return
    _, mid, _ = st.columns([1, 3, 1])
    with mid:
        st.markdown("### 先找到你的歌单")
        tab_ne, tab_qq, tab_link = st.tabs(["网易云音乐", "QQ 音乐", "粘贴链接"])
        with tab_ne:
            c1, c2 = st.columns([4, 1], vertical_alignment="bottom")
            name = c1.text_input("网易云昵称", placeholder="输入你的网易云昵称")
            if (c2.button("搜索", key="ne_search", width="stretch") or name) and name.strip():
                try:
                    users = netease.search_users(name.strip())
                except Exception as e:  # noqa: BLE001
                    users = []
                    st.error(f"搜索失败：{e}")
                if not users:
                    st.caption("没有找到这个昵称，检查一下拼写。")
                else:
                    # 昵称完全一致的排最前；只加载选中那个人的歌单
                    users.sort(key=lambda u: u["nickname"].lower() != name.strip().lower())
                    k = st.radio("是哪一位？", range(len(users)), horizontal=True,
                                 format_func=lambda i: users[i]["nickname"])
                    try:
                        lists = netease.user_playlists(users[k]["uid"])
                    except Exception as e:  # noqa: BLE001
                        lists = []
                        st.error(f"读取歌单失败：{e}")
                    if lists:
                        playlist_cards("网易云", lists, f"ne{users[k]['uid']}")
                    else:
                        st.caption("这个用户没有公开的歌单。")
            st.caption("在网易云 App「我的」页面顶部能看到自己的昵称。歌单需要是公开的（默认就是公开）。")
        with tab_qq:
            c1, c2 = st.columns([4, 1], vertical_alignment="bottom")
            qq = c1.text_input("QQ 号", placeholder="输入你的 QQ 号")
            if (c2.button("查找", key="qq_search", width="stretch") or qq) and qq.strip():
                if not qq.strip().isdigit():
                    st.caption("QQ 号只包含数字。")
                else:
                    try:
                        nick, lists = qqmusic.user_playlists(qq.strip())
                    except Exception as e:  # noqa: BLE001
                        nick, lists = "", []
                        st.error(f"查找失败：{e}")
                    if lists:
                        st.caption(f"{nick} 的歌单")
                        playlist_cards("QQ音乐", lists, f"qq{qq}")
                    else:
                        st.caption("没有找到公开的自建歌单。")
            st.caption("这里只能列出你自己建的公开歌单。QQ 音乐的「我喜欢」不对外公开，"
                       "要导入它请用「粘贴链接」：App 里打开「我喜欢」→ 分享 → 复制链接。")
        with tab_link:
            link = st.text_input("歌单链接或分享文案", placeholder="粘贴网易云 / QQ 音乐的歌单分享链接")
            if st.button("导入", key="link_go", type="primary") and link.strip():
                try:
                    if re.search(r"qq\.com", link):
                        st.session_state.importing = ("QQ音乐", qqmusic.parse_playlist_id(link))
                    else:
                        st.session_state.importing = ("网易云", netease.parse_playlist_id(link))
                    st.rerun()
                except ValueError as e:
                    st.error(str(e))
            st.caption("在 App 里打开歌单 → 分享 → 复制链接，整段分享文字直接粘贴也可以。")
        st.html('<div class="hint" style="margin-top:1.5rem">歌单只存在于你当前的浏览器页面里，'
                '不会保存到服务器，别人也看不到。</div>')


with st.sidebar:
    if "pl" in st.session_state:
        st.markdown("### 当前歌单")
        st.caption(f"{st.session_state.pl['name']} · {len(st.session_state.pl['songs'])} 首")
        if st.button("换一个歌单", width="stretch"):
            st.session_state.pop("pl")
            for key in RESULT_KEYS:
                st.session_state.pop(key, None)
            st.rerun()
    st.html('<div class="hint" style="line-height:1.8;margin-top:1rem">支持网易云音乐和 QQ 音乐。<br>'
            '歌单只保存在你当前的浏览器页面里。</div>')

if "pl" not in st.session_state:
    import_page()
    st.stop()

pl = st.session_state.pl
songs = pl["songs"]
platform = pl.get("platform", "网易云")
tags = agent.load_tags()
untagged = sum(str(s["id"]) not in tags for s in songs)
st.html(f"""<div class="pl-head"><span class="t">{html.escape(pl['name'])}</span>
<span class="m">{html.escape(pl['creator'])} · {platform} · {len(songs)} 首</span></div>""")
if untagged:
    st.warning(f"有 {untagged} 首歌还没整理好风格（网络请求失败），重新导入一次即可补全。")


def tag_html(t: dict, extra: str = "") -> str:
    parts = [extra] if extra else []
    if t.get("style"):
        parts.append(f'<span class="tag style">{html.escape(t["style"])}</span>')
    parts += [f'<span class="tag">{html.escape(x)}</span>' for x in t.get("genre", []) + t.get("mood", [])]
    if t.get("lang"):
        parts.append(f'<span class="tag">{html.escape(t["lang"])}</span>')
    return "".join(parts)


def track_list(items, notes=None, stages=None, start=1):
    """唱片目录式曲目列表：编号 / 封面 / 歌名与歌手 / 标签 / 一句说明。"""
    rows = []
    for i, s in enumerate(items):
        t = tags.get(str(s["id"]), {})
        url = s.get("url") or netease.song_url(s["id"])
        cover = f'<img src="{html.escape(s["cover"])}" loading="lazy">' if s.get("cover") else '<div class="ph"></div>'
        stage = f'<span class="tag stage">{html.escape(stages[i])}</span>' if stages and stages[i] else ""
        note = (notes[i] if notes else "") or ""
        rows.append(f"""<div class="track"><div class="no">{start + i:02d}</div>{cover}<div>
<div class="name"><a href="{url}" target="_blank">{html.escape(s['name'])}</a><span class="artist">{html.escape(s['artists'])}</span></div>
<div class="tags">{tag_html(t, stage)}</div>
{f'<div class="note">{html.escape(note)}</div>' if note else ''}</div></div>""")
    st.html("".join(rows) + '<div style="border-top:1px solid #e4dfd6"></div>')


def listen(items, key):
    """试听：网易云用官方外链播放器，QQ 音乐跳转网页。"""
    if not items:
        return
    with st.expander("试听"):
        names = [f"{s['name']} — {s['artists']}" for s in items]
        k = st.selectbox("选一首", range(len(items)), format_func=lambda i: names[i],
                         label_visibility="collapsed", key=f"listen_{key}")
        s = items[k]
        if platform == "网易云":
            st.iframe(netease.player_url(s["id"]), height=86)
        else:  # QQ 音乐没有免登录的外链播放器
            st.link_button("在 QQ 音乐打开", s["url"])


def export(items):
    """生成可直接粘贴进音乐 App「导入外部歌单」的文本。"""
    if not items:
        return
    where = {"QQ音乐": "QQ 音乐「我的」→ 右上角「更多」→「导入外部歌单」→「链接/文字导入」",
             "网易云": "网易云「我的」→「导入外部歌单」"}[platform]
    with st.expander(f"存到{platform}"):
        st.caption(f"点代码框右上角复制，打开{where}，粘贴即可生成歌单。")
        st.code("\n".join(f"{x['name']} - {x['artists']}" for x in items), language=None)


def heading(eyebrow, title, intro=""):
    st.html(f"""<div class="eyebrow" style="margin-top:1.5rem">{html.escape(eyebrow)}</div>
<div class="result-title">{html.escape(title)}</div>
{f'<div class="result-intro">{html.escape(intro)}</div>' if intro else ''}""")


def hbar(df, label, value, color, height_per=28, text=None):
    """水平条形图：细条 + 圆角数据端 + 条尾直接标注，不画坐标轴。"""
    base = alt.Chart(df).encode(
        y=alt.Y(f"{label}:N", sort="-x", title=None, axis=alt.Axis(domain=False, ticks=False, labelFontSize=13)),
        x=alt.X(f"{value}:Q", title=None, axis=None, scale=alt.Scale(domain=[0, df[value].max() * (2.2 if text else 1.25)])),
        tooltip=list(df.columns))
    txt = base.mark_text(align="left", dx=6, color="#4a463f", fontSize=12).encode(text=f"{text or value}:N")
    chart = (base.mark_bar(color=color, cornerRadiusEnd=3, height=14) + txt).properties(height=height_per * len(df))
    st.altair_chart(chart.configure_view(stroke=None), width="stretch")


tab_rec, tab_film, tab_journey, tab_chron, tab_org, tab_profile = st.tabs(
    ["点歌", "给一段文字配乐", "情绪过渡", "收藏编年史", "整理歌单", "口味"])

# ---------------------------------------------------------------- 点歌
with tab_rec:
    ex = st.pills("例子", EXAMPLES, label_visibility="collapsed")
    query = st.text_area("现在想听什么", value=ex or "", height=80,
                         placeholder="比如：下雨天在家写代码，不要太吵，最好带点爵士味")
    c1, c2 = st.columns([3, 1], vertical_alignment="bottom")
    n = c1.slider("首数", 5, 30, 12)
    if c2.button("选歌", type="primary", width="stretch") and query.strip():
        status = st.status("正在翻你的收藏")
        try:
            rec = agent.recommend(songs, tags, query.strip(), n, on_stage=status.write)
            st.session_state.rec = (query.strip(), rec)
            st.session_state.rec_log = []
            status.update(label="选好了", state="complete", expanded=False)
        except Exception as e:  # noqa: BLE001
            status.update(label=f"出错了：{e}", state="error")

    if "rec" in st.session_state:
        q, rec = st.session_state.rec
        heading(f"「{q}」", rec["title"] or "为你选的歌", rec["intro"])
        for said, did in st.session_state.get("rec_log", []):
            st.html(f'<div class="log">你：{html.escape(said)}<br>改动：{html.escape(did)}</div>')
        track_list(rec["songs"], [s["reason"] for s in rec["songs"]])
        listen(rec["songs"], "rec")
        export(rec["songs"])
        if rec["songs"]:
            feedback = st.chat_input("想调整就直接说：再安静一点 / 少点英文歌 / 把第 3 首换掉")
            if feedback:
                with st.spinner("调整中"):
                    try:
                        new = agent.refine(songs, tags, q, rec, feedback)
                        st.session_state.rec = (q, new)
                        st.session_state.setdefault("rec_log", []).append((feedback, new["change"]))
                        st.rerun()
                    except Exception as e:  # noqa: BLE001
                        st.error(f"调整失败：{e}")

# ---------------------------------------------------------------- 给一段文字配乐
FILM_EXAMPLE = ("早上七点被闹钟吵醒，赖床十分钟，挤地铁去公司，路上看到窗外下着小雨。"
                "白天开了三个会，被老板说方案不行，加班到十点。"
                "走出写字楼雨停了，买了一串关东煮，一个人慢慢走回家，楼下的猫在等我。")

with tab_film:
    st.caption("写下你的一天、一篇日记、一段游记或一首诗。它会被拆成几个电影镜头，每个镜头从你的收藏里配上音乐。")
    story = st.text_area("文字", height=140, placeholder=FILM_EXAMPLE, label_visibility="collapsed")
    c1, c2 = st.columns([3, 1], vertical_alignment="bottom")
    per = c1.slider("每个镜头配几首", 1, 3, 2)
    if c2.button("配乐", type="primary", width="stretch"):
        status = st.status("正在拆镜头、找配乐")
        try:
            st.session_state.film = agent.soundtrack(songs, tags, story.strip() or FILM_EXAMPLE, per,
                                                     on_stage=status.write)
            status.update(label="完成", state="complete", expanded=False)
        except Exception as e:  # noqa: BLE001
            status.update(label=f"出错了：{e}", state="error")

    if "film" in st.session_state:
        film = st.session_state.film
        heading("ORIGINAL SOUNDTRACK", f"《{film['film']}》", film["tagline"])
        k = 1
        for no, sc in enumerate(film["scenes"], 1):
            st.html(f"""<div class="scene"><div class="no">SCENE {no:02d} · {html.escape(sc.get('time', ''))}</div>
<div class="t">{html.escape(sc.get('title', ''))}</div>
<div class="shot">{html.escape(sc.get('shot', ''))}</div></div>""")
            if sc["songs"]:
                track_list(sc["songs"], [s["reason"] for s in sc["songs"]], start=k)
                k += len(sc["songs"])
            else:
                st.caption("收藏里没有合适的，这一幕留白。")
        ost = [s for sc in film["scenes"] for s in sc["songs"]]
        listen(ost, "film")
        export(ost)

# ---------------------------------------------------------------- 情绪过渡
JOURNEYS = [("考试前很焦虑", "平静自信地走进考场"), ("刚起床迷迷糊糊", "精神饱满出门上班"),
            ("加班后烦躁疲惫", "放松入睡"), ("失恋很难过", "释怀，准备重新开始")]

with tab_journey:
    st.caption("先放和你此刻情绪一致的歌，再一步步把情绪带到想要的状态（音乐治疗里的「同质原理」）。"
               "心情差的时候硬听欢快的歌，往往更烦。")
    pick = st.pills("例子", [f"{a} → {b}" for a, b in JOURNEYS], label_visibility="collapsed")
    a0, b0 = pick.split(" → ") if pick else ("", "")
    c1, c2 = st.columns(2)
    start = c1.text_input("现在", value=a0, placeholder="考试前很焦虑")
    end = c2.text_input("想变成", value=b0, placeholder="平静自信地走进考场")
    c1, c2 = st.columns([3, 1], vertical_alignment="bottom")
    jn = c1.slider("首数", 5, 15, 8, key="jn")
    if c2.button("生成", type="primary", width="stretch") and start.strip() and end.strip():
        status = st.status("正在排情绪曲线")
        try:
            st.session_state.journey = (start, end, agent.journey(songs, tags, start.strip(), end.strip(), jn,
                                                                  on_stage=status.write))
            status.update(label="完成", state="complete", expanded=False)
        except Exception as e:  # noqa: BLE001
            status.update(label=f"出错了：{e}", state="error")

    if "journey" in st.session_state:
        start, end, jr = st.session_state.journey
        heading(f"{start} → {end}", jr["title"] or "情绪曲线", jr["intro"])
        if jr["songs"]:
            curve = pd.DataFrame([{"序号": i, "歌曲": s["name"], "指标": m, "值": s.get(key)}
                                  for i, s in enumerate(jr["songs"], 1)
                                  for key, m in (("energy", "能量"), ("valence", "情绪明亮度"))])
            base = alt.Chart(curve).encode(
                x=alt.X("序号:O", title=None, axis=alt.Axis(labelAngle=0, grid=False, domain=False, ticks=False)),
                y=alt.Y("值:Q", scale=alt.Scale(domain=[0.5, 5.5]), title=None,
                        axis=alt.Axis(values=[1, 3, 5], grid=True, gridColor="#ece7df", domain=False, ticks=False)),
                color=alt.Color("指标:N", scale=alt.Scale(domain=["能量", "情绪明亮度"], range=["#c8402f", "#2a78d6"]),
                                legend=alt.Legend(orient="top", title=None)),
                tooltip=["序号", "歌曲", "指标", "值"])
            st.altair_chart((base.mark_line(strokeWidth=2) + base.mark_circle(size=70, opacity=1))
                            .properties(height=220).configure_view(stroke=None), width="stretch")
            st.caption("横轴是播放顺序，纵轴 1–5。能量看节奏和强度；情绪明亮度从低落、紧张（1）到明亮、放松（5）。")
        track_list(jr["songs"], [s["reason"] for s in jr["songs"]], stages=[s.get("stage") for s in jr["songs"]])
        listen(jr["songs"], "journey")
        export(jr["songs"])

# ---------------------------------------------------------------- 收藏编年史
with tab_chron:
    st.caption("按你收藏每首歌的时间，把收藏分成几个阶段，看口味是怎么一点点变的。")
    if not any(s.get("added") for s in songs):
        st.info("这个歌单没有收藏时间（排行榜、官方歌单通常没有），换成你自己的「我喜欢」试试。")
    elif st.button("生成编年史", type="primary"):
        status = st.status("正在按时间翻你的收藏")
        try:
            st.session_state.chron = agent.chronicle(songs, tags, on_stage=status.write)
            status.update(label="完成", state="complete", expanded=False)
        except Exception as e:  # noqa: BLE001
            status.update(label=f"出错了：{e}", state="error")

    if "chron" in st.session_state and st.session_state.chron["chapters"]:
        ch = st.session_state.chron
        st.html(f"""<div class="result-title" style="margin-top:1.2rem">{html.escape(ch['title'])}</div>
<div class="persona">{html.escape(ch['persona'])}</div>""")
        # 各阶段主风格占比：前 6 个主风格单独着色，其余并入「其他」
        top = [w for w, _ in sum((Counter(c["stats"]["style"]) for c in ch["chapters"]), Counter()).most_common(6)]
        order = top + ["其他"]
        rows = [{"阶段": f"{no}. {c['start'][:7]}", "章节": c["name"], "主风格": w if w in top else "其他",
                 "首数": cnt, "rank": order.index(w if w in top else "其他")}
                for no, c in enumerate(ch["chapters"], 1) for w, cnt in c["stats"]["style"].items()]
        df = pd.DataFrame(rows).groupby(["阶段", "章节", "主风格", "rank"], as_index=False)["首数"].sum()
        chart = alt.Chart(df).mark_bar(stroke="#faf8f5", strokeWidth=2, height=22).encode(
            y=alt.Y("阶段:N", title=None, sort=None,
                    axis=alt.Axis(domain=False, ticks=False, labelOverlap=False, labelPadding=8)),
            x=alt.X("首数:Q", stack="normalize", title=None, axis=None),
            color=alt.Color("主风格:N", sort=order, scale=alt.Scale(domain=order, range=CATEGORICAL[:len(order)]),
                            legend=alt.Legend(orient="top", title=None, columns=len(order))),
            order=alt.Order("rank:Q"),
            tooltip=["章节", "主风格", "首数"],
        ).properties(height=40 * len(ch["chapters"]))
        st.altair_chart(chart.configure_view(stroke=None), width="stretch")
        st.caption("每一行是一个阶段，色块宽度是这段时间里各主风格的占比。")
        for no, c in enumerate(ch["chapters"], 1):
            st.html(f"""<div class="chapter"><div class="when">第 {no} 章 · {c['start']} — {c['end']} · {c['count']} 首</div>
<div class="t">{html.escape(c['name'])}</div><div class="body">{html.escape(c['text'])}</div></div>""")
            track_list(c["songs"], [s["reason"] for s in c["songs"]])
        st.html(f'<div class="result-intro" style="margin-top:1.5rem">{html.escape(ch["summary"])}</div>')

# ---------------------------------------------------------------- 整理歌单
with tab_org:
    st.caption("把大歌单按「什么时候听、什么心情听」拆成几个小歌单，分法根据你的口味来定。")
    c1, c2 = st.columns([3, 1], vertical_alignment="bottom")
    k = c1.slider("拆成几个", 3, 10, 6)
    if c2.button("开始整理", type="primary", width="stretch"):
        status = st.status("正在整理")
        try:
            st.session_state.groups = agent.organize(songs, tags, k, on_stage=status.write)
            status.update(label="整理完成", state="complete", expanded=False)
        except Exception as e:  # noqa: BLE001
            status.update(label=f"出错了：{e}", state="error")
    for g in st.session_state.get("groups", []):
        with st.expander(f"**{g['name']}**　{len(g['songs'])} 首　·　{g['rule']}"):
            st.dataframe(pd.DataFrame([{
                "歌名": s["name"], "歌手": s["artists"],
                "风格": tags.get(str(s["id"]), {}).get("style", ""),
                "听感": tags.get(str(s["id"]), {}).get("desc", ""),
            } for s in g["songs"]]), hide_index=True, width="stretch")
            export(g["songs"])

# ---------------------------------------------------------------- 口味
with tab_profile:
    prof = agent.taste_profile(songs, tags)
    n_tagged = sum(prof["lang"].values()) or 1

    # 主风格 → 细分：先看大类，再看每个大类里具体是什么
    st.markdown("#### 风格")
    style_rows = []
    for style, cnt in prof["style"].most_common():
        subs = Counter(g for s in songs if (t := tags.get(str(s["id"]))) and t.get("style") == style
                       for g in t.get("genre", []))
        style_rows.append({"主风格": style, "首数": cnt, "占比": f"{cnt / n_tagged:.0%}",
                           "细分": "　".join(f"{g} {c}" for g, c in subs.most_common(3))})
    if style_rows:
        sdf = pd.DataFrame(style_rows)
        sdf["标注"] = sdf["首数"].astype(str) + " 首　" + sdf["细分"]
        hbar(sdf, "主风格", "首数", "#1f1d1a", height_per=30, text="标注")

    c1, c2, c3 = st.columns(3)
    for col, (key, title) in zip((c1, c2, c3), (("lang", "语种"), ("mood", "情绪"), ("scenes", "常听场景"))):
        with col:
            st.markdown(f"#### {title}")
            top = prof[key].most_common(8)
            if top:
                hbar(pd.DataFrame(top, columns=["项", "首数"]), "项", "首数", "#c8402f", height_per=26)

    st.markdown("#### 每首歌")
    styles = ["全部"] + [r["主风格"] for r in style_rows]
    pick = st.segmented_control("按主风格筛选", styles, default="全部", label_visibility="collapsed")
    table = pd.DataFrame([{
        "歌名": s["name"], "歌手": s["artists"], "年份": s.get("year"),
        "主风格": t.get("style", ""), "细分": " / ".join(t.get("genre", [])),
        "情绪": " / ".join(t.get("mood", [])), "语种": t.get("lang", ""),
        "能量": t.get("energy"), "听感": t.get("desc", ""),
    } for s in songs for t in [tags.get(str(s["id"]), {})]])
    if pick and pick != "全部":
        table = table[table["主风格"] == pick]
    st.dataframe(table, hide_index=True, width="stretch", height=420,
                 column_config={"能量": st.column_config.ProgressColumn("能量", min_value=0, max_value=5, format="%d")})
