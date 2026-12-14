"""收藏夹 DJ：一句话从你的网易云收藏里点歌。启动：streamlit run app.py"""

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

import agent
import netease

st.set_page_config(page_title="收藏夹 DJ", page_icon="🎧", layout="wide")
st.title("🎧 收藏夹 DJ")
st.caption("收藏了上千首却总听那几十首？说一句此刻的场景，AI 从你自己的网易云收藏里挑歌、排序、写理由。")

EXAMPLES = [
    "下雨天在家写代码，不要太吵，最好带点爵士味",
    "加班到凌晨一个人开车回家",
    "周末早上做饭，想要轻快明亮一点",
    "跑步 5 公里，需要能一直往前冲的歌",
    "失恋了但不想听太丧的，想被安慰一下",
    "想念家乡的时候",
]

# ---------------------------------------------------------------- 侧边栏：导入歌单
with st.sidebar:
    st.header("① 导入歌单")
    link = st.text_input("粘贴网易云歌单链接或分享文案", placeholder="https://music.163.com/playlist?id=...")
    st.caption("“我喜欢的音乐”也是歌单：在 App 里分享 → 复制链接。歌单需为公开状态。")
    refresh = st.checkbox("重新拉取（忽略本地缓存）")
    if st.button("导入并让 AI 听一遍", type="primary", width="stretch") and link:
        try:
            pid = netease.parse_playlist_id(link)
            bar = st.progress(0.0, "正在拉取歌曲和歌词…")
            pl = netease.fetch_playlist(pid, lambda k, n: bar.progress(k / n, f"拉取歌词 {k}/{n}"), refresh)
            bar = st.progress(0.0, "AI 正在理解每首歌…")
            agent.tag_songs(pl["songs"], lambda k, n: bar.progress(k / n, f"AI 理解歌曲 {k}/{n}"))
            st.session_state.pl = pl
            st.session_state.pop("rec", None)
            st.session_state.pop("groups", None)
        except Exception as e:  # noqa: BLE001
            st.error(f"导入失败：{e}")

    cached = sorted(netease.DATA_DIR.glob("playlist_*.json"))
    if cached:
        st.divider()
        st.caption("已缓存的歌单")
        for f in cached:
            pl_c = netease.json.loads(f.read_text(encoding="utf-8"))
            if st.button(f"{pl_c['name']}（{len(pl_c['songs'])} 首）", key=f.name, width="stretch"):
                st.session_state.pl = pl_c
                st.session_state.pop("rec", None)
                st.session_state.pop("groups", None)



def copy_to_netease(song_list):
    """生成可直接粘贴进网易云「导入外部歌单」的文本（右上角一键复制）。"""
    st.markdown("**📋 复制到网易云**：点右上角复制 → 网易云 App「我的」→「导入外部歌单」→ 粘贴")
    st.code("\n".join(f"{x['name']} - {x['artists']}" for x in song_list), language=None)


if "pl" not in st.session_state:
    st.info("👈 先在左侧导入一个歌单")
    st.stop()

pl = st.session_state.pl
songs = pl["songs"]
tags = agent.load_tags()
untagged = sum(str(s["id"]) not in tags for s in songs)
st.subheader(f"《{pl['name']}》 · {pl['creator']} · {len(songs)} 首")
if untagged:
    st.warning(f"有 {untagged} 首歌还没被 AI 理解（可能是请求失败），可在左侧重新导入补全。")


def show_song(i, s, reason=""):
    t = tags.get(str(s["id"]), {})
    c1, c2 = st.columns([3, 2])
    with c1:
        st.markdown(f"**{i}. [{s['name']}]({netease.song_url(s['id'])})** — {s['artists']}")
        meta = " · ".join(x for x in [t.get("lang"), "/".join(t.get("genre", [])), "/".join(t.get("mood", []))] if x)
        st.caption(meta)
        if reason:
            st.markdown(f"💬 {reason}")
    with c2:
        components.iframe(netease.player_url(s["id"]), height=86)


tab_rec, tab_org, tab_profile = st.tabs(["🎯 情境点歌", "🗂️ 智能拆分歌单", "📊 我的口味"])

# ---------------------------------------------------------------- 情境点歌
with tab_rec:
    st.markdown("#### ② 说说你现在想听什么")
    ex = st.pills("试试这些：", EXAMPLES)
    query = st.text_area("场景 / 心情 / 要求", value=ex or "", height=80,
                         placeholder="例如：下雨天在家写代码，不要太吵，最好带点爵士味")
    n = st.slider("歌单长度", 5, 30, 12)
    if st.button("🎧 帮我选歌", type="primary") and query.strip():
        status = st.status("AI DJ 工作中…", expanded=True)
        try:
            rec = agent.recommend(songs, tags, query.strip(), n, on_stage=status.write)
            st.session_state.rec = (query.strip(), rec)
            status.update(label="选好了", state="complete", expanded=False)
        except Exception as e:  # noqa: BLE001
            status.update(label=f"出错了：{e}", state="error")

    if "rec" in st.session_state:
        q, rec = st.session_state.rec
        st.divider()
        st.markdown(f"### {rec['title'] or '为你选的歌'}")
        st.caption(f"「{q}」")
        st.write(rec["intro"])
        for i, s in enumerate(rec["songs"], 1):
            show_song(i, s, s["reason"])
        if rec["songs"]:
            copy_to_netease(rec["songs"])

# ---------------------------------------------------------------- 智能拆分
with tab_org:
    st.markdown("把大歌单按“什么时候 / 什么心情听”拆成若干子歌单，分类标准由 AI 根据你的口味现场设计。")
    k = st.slider("子歌单数量", 3, 10, 6)
    if st.button("开始拆分", type="primary"):
        status = st.status("AI 整理中…", expanded=True)
        try:
            st.session_state.groups = agent.organize(songs, tags, k, on_stage=status.write)
            status.update(label="整理完成", state="complete", expanded=False)
        except Exception as e:  # noqa: BLE001
            status.update(label=f"出错了：{e}", state="error")
    for g in st.session_state.get("groups", []):
        with st.expander(f"**{g['name']}** · {len(g['songs'])} 首 —— {g['rule']}"):
            st.dataframe(pd.DataFrame([{
                "歌名": s["name"], "歌手": s["artists"],
                "听感": tags.get(str(s["id"]), {}).get("desc", ""),
            } for s in g["songs"]]), hide_index=True, width="stretch")
            copy_to_netease(g["songs"])

# ---------------------------------------------------------------- 口味画像
with tab_profile:
    prof = agent.taste_profile(songs, tags)
    cols = st.columns(4)
    for col, (key, title) in zip(cols, [("lang", "语种"), ("genre", "风格"), ("mood", "情绪"), ("scenes", "场景")]):
        with col:
            st.markdown(f"**{title} Top 10**")
            top = prof[key].most_common(10)
            if top:
                st.bar_chart(pd.DataFrame(top, columns=[title, "歌曲数"]).set_index(title), horizontal=True)
    st.markdown("**每首歌的 AI 理解**")
    st.dataframe(pd.DataFrame([{
        "歌名": s["name"], "歌手": s["artists"], "年份": s.get("year"),
        **{lbl: "/".join(v) if isinstance(v := tags.get(str(s["id"]), {}).get(key, ""), list) else v
           for key, lbl in [("lang", "语种"), ("genre", "风格"), ("mood", "情绪"),
                            ("energy", "能量"), ("scenes", "场景"), ("desc", "听感")]},
    } for s in songs]), hide_index=True, width="stretch")
