import datetime
import pandas as pd
import re
from config.settings import (
    MY_TEAM,
    OFFICIAL_GAME_TYPES,
    SPREADSHEET_URL,
)
from views.team_sharing import show_team_sharing_tab, share_match_data_to_opponent
from views.league_stats import show_league_stats
from streamlit_gsheets import GSheetsConnection
import streamlit as st
from streamlit_option_menu import option_menu
from utils.db import (
    clear_game_data_cache,
    get_connection,
    load_batting_data,
    load_pitching_data,
    read_sheet_with_retry,
)
from utils.players import clear_players_cache, get_active_players
from utils.ui import fmt_player_name, load_css
from views import (
    analysis,
    batting,
    edit_data,
    ideal_order,
    personal_stats,
    pitching,
    player_management,
    team_sharing,
    team_stats,
)

ICON_URL = (
    "https://raw.githubusercontent.com/kagura-bc/baseball-app/main/static/logo-192.png?v=3"
)

st.set_page_config(page_title="KAGUSTA", page_icon=ICON_URL, layout="wide")

st.markdown(
    f'<link rel="apple-touch-icon" href="{ICON_URL}">', unsafe_allow_html=True
)

load_css()

# --- スマホ・タブレットでキーボードが出るのを防ぐ修正CSS ---
st.markdown(
    """
<style>
    div[data-baseweb="select"] input {
        caret-color: transparent !important;
    }
</style>
""",
    unsafe_allow_html=True,
)

# ==========================================
# 🔐 ロール制御付きログイン機能（ID & パスワード認証）
# ==========================================
if "is_logged_in" not in st.session_state:
  st.session_state["is_logged_in"] = False
  st.session_state["user_role"] = "viewer"  # "admin" または "viewer"
  st.session_state["my_spreadsheet_url"] = SPREADSHEET_URL
  st.session_state["my_team_name"] = MY_TEAM
  st.session_state["my_team_id"] = None


def show_login_screen():
  _, center, _ = st.columns([1, 10, 1])
  with center:
    st.write("")
    st.write("")
    st.markdown(
        f"""
<div style="display: flex; justify-content: center; align-items: center; margin-bottom: 20px;">
    <img src="{ICON_URL}" style="width: 350px; height: 350px; object-fit: contain;">
</div>
""",
        unsafe_allow_html=True,
    )

    with st.form("login_form_v5"):
      input_team_id = st.text_input("👤 チームID (例: kagura, wish)")
      input_password = st.text_input("🔑 パスワード", type="password")
      submitted = st.form_submit_button("ログイン", width="stretch")

      if submitted:
        conn = st.connection("gsheets", type=GSheetsConnection)
        try:
          df_teams = conn.read(
              spreadsheet=SPREADSHEET_URL, worksheet="相手チーム登録", ttl="10m"
          )

          matched = (
              df_teams[df_teams["チームID"].astype(str) == input_team_id]
              if "チームID" in df_teams.columns
              else pd.DataFrame()
          )

          if not matched.empty:
            target_row = matched.iloc[0]

            admin_pass = str(
                target_row.get(
                    "管理パスワード", target_row.get("パスワード", "")
                )
            )
            viewer_pass = str(target_row.get("閲覧パスワード", ""))

            if input_password == admin_pass and admin_pass != "":
              st.session_state["user_role"] = "admin"
            elif input_password == viewer_pass and viewer_pass != "":
              st.session_state["user_role"] = "viewer"
            elif input_password == "kagura" and input_team_id == "kagura":
              st.session_state["user_role"] = "admin"
            else:
              st.error("パスワードが違います。")
              st.stop()

            st.session_state["is_logged_in"] = True
            st.session_state["my_team_id"] = input_team_id
            st.session_state["my_team_name"] = target_row.get(
                "チーム名", input_team_id
            )

            url_col = next(
                (
                    c
                    for c in ["spreadsheet_url", "スプレッドシートURL", "URL"]
                    if c in df_teams.columns
                ),
                None,
            )
            
            target_url = target_row.get(url_col) if url_col else None
            
            if pd.notna(target_url) and str(target_url).strip() != "":
                st.session_state["my_spreadsheet_url"] = str(target_url).strip()
            else:
                if input_team_id != "kagura":
                    st.error("⚠️ このチームIDには専用のスプレッドシートURLが設定されていません。管理者に確認してください。")
                    st.stop()
                else:
                    st.session_state["my_spreadsheet_url"] = SPREADSHEET_URL

            # ★ 【追加】ログイン成功時に古いデータキャッシュをクリアして正しいDBから再取得させる
            for cache_key in ["cached_df_batting", "cached_df_pitching", "cached_all_players", "shared_player_numbers"]:
                st.session_state.pop(cache_key, None)

            st.success(
                f"{st.session_state['my_team_name']} としてログインしました！"
            )
            st.rerun()
          else:
            st.error("チームIDが存在しません。")
        except Exception as e:
          st.error(f"ログイン中にエラーが発生しました: {e}")


if not st.session_state["is_logged_in"]:
  show_login_screen()
  st.stop()

# ==========================================
# 📊 データ動的読み込み（API制限対策・キャッシュ活用）
# ==========================================
MY_DB_URL = st.session_state.get("my_spreadsheet_url", SPREADSHEET_URL)

if "cached_df_batting" not in st.session_state:
    loaded_b = load_batting_data(spreadsheet_url=MY_DB_URL)
    if st.session_state.get("_batting_load_ok", True):
        st.session_state["cached_df_batting"] = loaded_b
    else:
        st.warning("⚠️ 打撃成績の取得に失敗しました（API制限の可能性があります）。少し待って再読み込みしてください。")
    df_batting = loaded_b
else:
    df_batting = st.session_state["cached_df_batting"]

if "cached_df_pitching" not in st.session_state:
    loaded_p = load_pitching_data(spreadsheet_url=MY_DB_URL)
    if st.session_state.get("_pitching_load_ok", True):
        st.session_state["cached_df_pitching"] = loaded_p
    else:
        st.warning("⚠️ 投手成績の取得に失敗しました（API制限の可能性があります）。少し待って再読み込みしてください。")
    df_pitching = loaded_p
else:
    df_pitching = st.session_state["cached_df_pitching"]

if "cached_all_players" not in st.session_state or "shared_player_numbers" not in st.session_state:
    all_players, player_numbers = get_active_players(spreadsheet_url=MY_DB_URL)
    if st.session_state.get("_players_load_ok", True):
        st.session_state["cached_all_players"] = all_players
        st.session_state["shared_player_numbers"] = player_numbers
    else:
        st.warning("⚠️ 選手一覧の取得に失敗しました（API制限の可能性があります）。少し待って再読み込みしてください。")
    ALL_PLAYERS, PLAYER_NUMBERS = all_players, player_numbers
else:
    ALL_PLAYERS = st.session_state["cached_all_players"]
    PLAYER_NUMBERS = st.session_state["shared_player_numbers"]


def local_fmt(name):
    return fmt_player_name(
        name, st.session_state.get("shared_player_numbers", {})
    )


@st.cache_data(ttl=600, show_spinner=False)
def _fetch_grounds(target_url: str) -> list[str]:
    conn = get_connection()
    df_ground = read_sheet_with_retry(conn, target_url, "グラウンド登録", ttl=0)
    if df_ground is None or df_ground.empty or "グラウンド名" not in df_ground.columns:
        return ["その他"]
    return df_ground["グラウンド名"].dropna().tolist() or ["その他"]


def get_cached_grounds(target_url: str) -> list[str]:
    try:
        return _fetch_grounds(target_url)
    except Exception:
        return ["その他"]


@st.cache_data(ttl=600, show_spinner=False)
def _fetch_opponents(target_url: str) -> list[str]:
    conn = get_connection()
    df_opp = read_sheet_with_retry(conn, target_url, "相手チーム登録", ttl=0)
    if df_opp is None or df_opp.empty or "チーム名" not in df_opp.columns:
        return ["その他"]
    return df_opp["チーム名"].dropna().tolist() or ["その他"]


def get_cached_opponents(target_url: str) -> list[str]:
    try:
        return _fetch_opponents(target_url)
    except Exception:
        return ["その他"]


def _to_sheet_bool(val, default: bool = False) -> bool:
    if pd.isna(val):
        return default
    if isinstance(val, bool):
        return val
    s = str(val).strip().lower()
    if s in {"true", "1", "1.0", "yes", "y", "on", "○", "〇", "◯", "☑", "✓"}:
        return True
    if s in {"false", "0", "0.0", "no", "n", "off", "×", "☐", ""}:
        return False
    return default


@st.cache_data(ttl=600, show_spinner=False)
def _fetch_game_types(target_url: str) -> tuple[list[str], list[str]]:
    """試合区分登録シートから (有効なプルダウン用リスト, 公式戦集計用リスト) を取得"""
    conn = get_connection()
    df_types = read_sheet_with_retry(conn, target_url, "試合区分登録", ttl=0)

    fallback_active = list(OFFICIAL_GAME_TYPES) + ["練習試合"]
    fallback_official = list(OFFICIAL_GAME_TYPES)

    if df_types is None or df_types.empty or "区分名" not in df_types.columns:
        return fallback_active, fallback_official

    has_active_col = "有効" in df_types.columns
    has_official_col = "公式戦" in df_types.columns

    active_types: list[str] = []
    official_types: list[str] = []
    seen: set[str] = set()

    for _, row in df_types.iterrows():
        raw_name = row.get("区分名")
        if pd.isna(raw_name):
            continue
        name = str(raw_name).strip()
        if not name or name in {"nan", "None"} or name in seen:
            continue
        seen.add(name)

        is_active = _to_sheet_bool(row.get("有効"), default=False) if has_active_col else True
        if is_active:
            active_types.append(name)

        if has_official_col and _to_sheet_bool(row.get("公式戦"), default=False):
            official_types.append(name)

    if not seen:
        return fallback_active, fallback_official

    if not has_official_col:
        official_types = fallback_official

    return active_types, official_types


def get_cached_game_types(target_url: str) -> tuple[list[str], list[str]]:
    try:
        return _fetch_game_types(target_url)
    except Exception:
        return list(OFFICIAL_GAME_TYPES) + ["練習試合"], list(OFFICIAL_GAME_TYPES)


def _clear_all_caches():
    clear_game_data_cache()
    clear_players_cache()
    _fetch_grounds.clear()
    _fetch_opponents.clear()
    _fetch_game_types.clear()
    for k in [
        "cached_df_batting",
        "cached_df_pitching",
        "cached_all_players",
        "shared_player_numbers",
    ]:
        st.session_state.pop(k, None)


def safe_index(lst, val):
  try:
    return lst.index(val)
  except ValueError:
    return 0


def calc_pitching_stats_from_results(p_sub: pd.DataFrame):
    if p_sub.empty or "結果" not in p_sub.columns:
        return {"outs": 0, "hits": 0, "so": 0, "bb_hbp": 0}

    res_s = p_sub["結果"].astype(str).str.strip()

    single_out_list = [
        "三振", "凡退(ゴロ)", "凡退(フライ)", "ゴロ", "フライ", "ライナー",
        "犠打(ゴロ)", "犠打(フライ)", "犠打", "犠飛",
        "牽制死", "盗塁死", "走塁死", "振り逃げ三振"
    ]
    s_outs = len(p_sub[res_s.isin(single_out_list)])
    d_outs = len(p_sub[res_s == "併殺打"]) * 2
    t_outs = len(p_sub[res_s == "三重殺"]) * 3
    total_outs = s_outs + d_outs + t_outs

    hits = len(p_sub[res_s.isin(["単打", "二塁打", "三塁打", "本塁打", "安打"])])
    so = len(p_sub[res_s.isin(["三振", "振り逃げ三振"])])
    bb_hbp = len(p_sub[res_s.isin(["四球", "死球", "四死球"])])

    return {"outs": total_outs, "hits": hits, "so": so, "bb_hbp": bb_hbp}


def render_today_pitching_analysis(df_batting, df_pitching, target_date_str, match_type, opp_team, all_players):
    st.markdown("#### 📊 投手成績分析")

    target_dt_str = pd.to_datetime(target_date_str, errors='coerce').strftime('%Y-%m-%d')

    today_p_df = pd.DataFrame()
    if not df_pitching.empty and "日付" in df_pitching.columns:
        p_dates = pd.to_datetime(df_pitching["日付"], errors="coerce").dt.strftime("%Y-%m-%d")
        today_p_df = df_pitching[
            (p_dates == target_dt_str)
            & (df_pitching["対戦相手"].astype(str).str.strip() == str(opp_team).strip())
            & (df_pitching["試合種別"].astype(str).str.strip() == str(match_type).strip())
        ].copy()

    today_b_df = pd.DataFrame()
    if not df_batting.empty and "日付" in df_batting.columns:
        b_dates = pd.to_datetime(df_batting["日付"], errors="coerce").dt.strftime("%Y-%m-%d")
        today_b_df = df_batting[
            (b_dates == target_dt_str)
            & (df_batting["対戦相手"].astype(str).str.strip() == str(opp_team).strip())
            & (df_batting["試合種別"].astype(str).str.strip() == str(match_type).strip())
        ].copy()

    if today_p_df.empty and today_b_df.empty:
        st.info("本日の試合データがまだ登録されていません。")
        return

    def clean_name(n):
        return re.sub(r'[\s ]+', '', str(n)).split("(")[0].strip()

    clean_all_players = set([clean_name(p) for p in all_players if p])

    invalid_pitchers = {"", "nan", "None", "不明", "未選択", "なし", "ー", "－"}

    p_pitchers = []
    if not today_p_df.empty and "投手名" in today_p_df.columns:
        p_pitchers = [
            p for p in today_p_df["投手名"].dropna().astype(str).tolist()
            if clean_name(p) not in invalid_pitchers
        ]

    b_pitchers = []
    if not today_b_df.empty and "投手名" in today_b_df.columns:
        b_pitchers = [
            p for p in today_b_df["投手名"].dropna().astype(str).tolist()
            if clean_name(p) not in invalid_pitchers
        ]

    all_pitcher_names = []
    seen_clean = set()
    for p in (p_pitchers + b_pitchers):
        c_p = clean_name(p)
        if c_p and c_p not in seen_clean:
            seen_clean.add(c_p)
            all_pitcher_names.append(p)

    my_team_pitchers = []
    opp_team_pitchers = []

    for p in all_pitcher_names:
        c_p = clean_name(p)
        if c_p in clean_all_players or any(clean_name(x) == c_p for x in p_pitchers):
            if p not in my_team_pitchers:
                my_team_pitchers.append(p)
        else:
            if p not in opp_team_pitchers:
                opp_team_pitchers.append(p)

    tab_my, tab_opp = st.tabs(["🏠 自チーム", "🆚 相手チーム"])

    def display_pitcher_group(pitcher_list, is_my_team=True):
        if not pitcher_list:
            team_label = "自チーム" if is_my_team else "相手チーム"
            st.info(f"{team_label}の登板投手データが見つかりません。")
            return

        summary_rows = []
        for p_name in pitcher_list:
            c_p_name = clean_name(p_name)
            
            if not today_p_df.empty and "投手名" in today_p_df.columns:
                p_sub = today_p_df[today_p_df["投手名"].astype(str).apply(clean_name) == c_p_name]
            else:
                p_sub = pd.DataFrame()

            stats = calc_pitching_stats_from_results(p_sub)
            outs = stats["outs"]
            hits = stats["hits"]
            so = stats["so"]
            bb_hbp = stats["bb_hbp"]

            if not today_b_df.empty and "投手名" in today_b_df.columns:
                b_sub = today_b_df[today_b_df["投手名"].astype(str).apply(clean_name) == c_p_name]
            else:
                b_sub = pd.DataFrame()

            if not b_sub.empty and "結果" in b_sub.columns:
                b_stats = calc_pitching_stats_from_results(b_sub)
                if outs == 0:
                    outs = b_stats["outs"]
                if hits == 0:
                    hits = b_stats["hits"]
                if so == 0:
                    so = b_stats["so"]
                if bb_hbp == 0:
                    bb_hbp = b_stats["bb_hbp"]

            if not p_sub.empty and "結果" in p_sub.columns:
                runs = p_sub["結果"].astype(str).isin(["本塁打", "得点"]).sum()
            else:
                runs = 0
            if not p_sub.empty and "自責点" in p_sub.columns:
                er = pd.to_numeric(p_sub["自責点"], errors='coerce').fillna(0).sum()
            else:
                er = 0

            def clean_num(val):
                if pd.isna(val):
                    return 0
                s = str(val).strip().translate(str.maketrans('０１２３４５６７８９ ', '0123456789 '))
                try:
                    return float(s) if '.' in s else int(s)
                except ValueError:
                    return 0

            pitches = 0
            s_only = 0
            fouls = 0
            balls = 0

            if not b_sub.empty:
                pitches += sum(clean_num(x) for x in b_sub.get("球数", []))
                s_only += sum(clean_num(x) for x in b_sub.get("ストライク", []))
                fouls += sum(clean_num(x) for x in b_sub.get("ファールボール", []))
                balls += sum(clean_num(x) for x in b_sub.get("ボール", []))

            if pitches == 0 and not p_sub.empty:
                pitches += sum(clean_num(x) for x in p_sub.get("球数", []))
                s_only += sum(clean_num(x) for x in p_sub.get("ストライク", []))
                fouls += sum(clean_num(x) for x in p_sub.get("ファールボール", []))
                balls += sum(clean_num(x) for x in p_sub.get("ボール", []))

            # 🟢 見逃し・空振り(S) ＋ ファール(F) を合算して合計ストライク数を算出
            total_strikes = s_only + fouls

            inn_full = int(outs // 3)
            inn_rem = int(outs % 3)
            inn_str = f"{inn_full}" if inn_rem == 0 else f"{inn_full}.{inn_rem}"

            # 🟢 正確なストライク率(S%)を算出
            strike_rate = (total_strikes / pitches * 100) if pitches > 0 else 0.0

            summary_rows.append({
                "投手名": local_fmt(p_name) if is_my_team else p_name,
                "投球回": f"{inn_str} 回",
                "総球数": int(pitches),
                "ストライク": int(total_strikes), # 🟢 合算後のストライク数
                "ボール": int(balls),
                "ストライク率": f"{strike_rate:.1f}%",
                "被安打": int(hits),
                "奪三振": int(so),
                "四死球": int(bb_hbp),
                "失点": int(runs),
                "自責点": int(er)
            })

        df_summary = pd.DataFrame(summary_rows)

        for row in summary_rows:
            with st.container(border=True):
                st.markdown(f"#### ⚾ **{row['投手名']}**")
                m1, m2, m3, m4, m5, m6, m7 = st.columns(7)
                m1.metric("投球回", row["投球回"])
                m2.metric("総球数", f"{row['総球数']} 球")
                m3.metric("ストライク (S/B)", f"{row['ストライク']} / {row['ボール']}")
                m4.metric("ストライク率 (S%)", row["ストライク率"])
                m5.metric("被安打 / 奪三振", f"{row['被安打']} / {row['奪三振']}")
                m6.metric("四死球", f"{row['四死球']} 個")
                m7.metric("失点 (自責)", f"{row['失点']} ({row['自責点']})")

        st.write("")
        st.markdown(f"##### 📋 {'自チーム' if is_my_team else '相手チーム'} 登板投手サマリー")
        st.dataframe(df_summary, width="stretch", hide_index=True)

    with tab_my:
        display_pitcher_group(my_team_pitchers, is_my_team=True)

    with tab_opp:
        display_pitcher_group(opp_team_pitchers, is_my_team=False)


# ==========================================
# ✨ ヘッダーエリア
# ==========================================
col_title, col_refresh, col_logout = st.columns([3, 1, 1])
with col_title:
    st.markdown(f"### ⚾️ {st.session_state.get('my_team_name', 'KAGUSTA')}")
with col_refresh:
    if st.button("🔄 最新データ", key="refresh_all_btn", width="stretch"):
        _clear_all_caches()
        st.rerun()
with col_logout:
    if st.button("🚪 ログアウト", key="logout_btn", width="stretch"):
        st.session_state["is_logged_in"] = False
        st.rerun()

# ==========================================
# 🧭 ナビゲーション（上部横並びタブ）
# ==========================================
if st.session_state.get("user_role") == "admin":
    menu_options = ["試合データ入力", "チーム成績", "個人成績", "データ分析", "リーグ戦績", "データ修正", "登録管理"]
    menu_icons = ["pencil-square", "trophy", "person-lines-fill", "graph-up", "globe", "wrench", "people"]
else:
    menu_options = ["チーム成績", "個人成績", "データ分析", "リーグ戦績"]
    menu_icons = ["trophy", "person-lines-fill", "graph-up", "globe"]

page = option_menu(
    menu_title=None,
    options=menu_options,
    icons=menu_icons,
    default_index=0,
    orientation="horizontal",
    styles={
        "container": {"padding": "0!important", "background-color": "#fafafa", "border-radius": "10px", "margin-bottom": "20px"},
        "icon": {"color": "#333", "font-size": "18px"},
        "nav-link": {"font-size": "15px", "text-align": "center", "margin": "0px", "--hover-color": "#eee"},
        "nav-link-selected": {"background-color": "#ff4b4b", "color": "white"},
    }
)

# ==========================================
# 💻 メイン画面の表示制御
# ==========================================
if page == "試合データ入力":
  GROUND_LIST = get_cached_grounds(MY_DB_URL)
  OPPONENTS_LIST = get_cached_opponents(MY_DB_URL)
  GAME_TYPE_LIST, _ = get_cached_game_types(MY_DB_URL)

  st.markdown("### 📝 試合データ入力")

  query_date = st.query_params.get(
      "date", datetime.date.today().strftime("%Y-%m-%d")
  )
  query_opp = st.query_params.get("opp", "")
  query_match = st.query_params.get("match", "")
  query_ground = st.query_params.get("ground", "")
  query_order = st.query_params.get("order", "")
  query_scorer = st.query_params.get("scorer", "")

  with st.expander("⚙️ 試合設定", expanded=True):
    try:
      default_date = datetime.datetime.strptime(query_date, "%Y-%m-%d").date()
    except ValueError:
      default_date = datetime.date.today()

    c1, c2, c3 = st.columns(3)

    with c1:
      selected_date = st.date_input(
          "試合日", value=default_date, key="main_selected_date"
      )
      selected_date_str = selected_date.strftime("%Y-%m-%d")

    auto_opp = ""
    auto_match = ""
    auto_ground = ""
    auto_scorer = ""
    auto_order = ""
    has_data_for_date = False

    if not df_batting.empty and "日付" in df_batting.columns:
      b_dates = pd.to_datetime(df_batting["日付"], errors="coerce").dt.strftime("%Y-%m-%d")
      date_matched = df_batting[b_dates == selected_date_str]
      if not date_matched.empty:
        has_data_for_date = True
        latest_r = date_matched.iloc[-1]
        auto_opp = (
            str(latest_r.get("対戦相手", ""))
            if pd.notna(latest_r.get("対戦相手", ""))
            else ""
        )
        auto_match = (
            str(latest_r.get("試合種別", ""))
            if pd.notna(latest_r.get("試合種別", ""))
            else ""
        )
        auto_ground = (
            str(latest_r.get("グラウンド", ""))
            if pd.notna(latest_r.get("グラウンド", ""))
            else ""
        )
        auto_scorer = (
            str(latest_r.get("スコアラー", ""))
            if pd.notna(latest_r.get("スコアラー", ""))
            else ""
        )
        # 「攻守」列があれば取得し、無ければイニング（例: 1回表 / 1回裏）から自動判定
        auto_order = (
            str(latest_r.get("攻守", ""))
            if pd.notna(latest_r.get("攻守", ""))
            else ""
        )
        if not auto_order and "イニング" in latest_r:
          latest_inn = str(latest_r.get("イニング", ""))
          if latest_inn.endswith("表"):
            auto_order = "先攻 (表)"
          elif latest_inn.endswith("裏"):
            auto_order = "後攻 (裏)"

    if has_data_for_date:
      res_opp = auto_opp if auto_opp else query_opp
      res_match = auto_match if auto_match else query_match
      res_ground = auto_ground if auto_ground else query_ground
      res_scorer = auto_scorer if auto_scorer else query_scorer
      res_order = auto_order if auto_order else query_order
    else:
      # URLクエリパラメータから復元・維持
      res_opp = query_opp
      res_match = query_match
      res_ground = query_ground
      res_scorer = query_scorer
      res_order = query_order

    p_list = ALL_PLAYERS
    scorer_key = "scorer_name_ui"
    
    target_scorer_val = st.session_state.get(scorer_key) or res_scorer
    matched_scorer = None
    if target_scorer_val:
        clean_target_scorer = str(target_scorer_val).split(" (")[0].strip()
        matched_scorer = next(
            (p for p in p_list if p == target_scorer_val or p.split(" (")[0].strip() == clean_target_scorer),
            None
        )
    st.session_state[scorer_key] = matched_scorer

    match_options = (
        GAME_TYPE_LIST if "その他" in GAME_TYPE_LIST else GAME_TYPE_LIST + ["その他"]
    )
    match_key = f"main_match_type_{selected_date_str}"

    raw_match_val = st.session_state.get(match_key) or res_match
    target_match_val = (
        str(raw_match_val).strip()
        if pd.notna(raw_match_val) and str(raw_match_val).strip()
        else ""
    )
    # 過去データ（有効を外した「ミズノ杯」等）を開いた際も選択値を維持してエラーを防ぐ
    if target_match_val and target_match_val not in match_options:
      match_options = [target_match_val] + [
          opt for opt in match_options if opt != target_match_val
      ]

    if match_key not in st.session_state or (
        st.session_state[match_key] is not None
        and st.session_state[match_key] not in match_options
    ):
      st.session_state[match_key] = (
          target_match_val
          if (target_match_val and target_match_val in match_options)
          else None
      )

    ground_options = (
        GROUND_LIST if "その他" in GROUND_LIST else GROUND_LIST + ["その他"]
    )
    ground_key = f"main_selected_ground_{selected_date_str}"
    if ground_key not in st.session_state:
      st.session_state[ground_key] = res_ground if res_ground else None

    opp_options = (
        OPPONENTS_LIST if "その他" in OPPONENTS_LIST else OPPONENTS_LIST + ["その他"]
    )
    opp_key = f"main_selected_opp_{selected_date_str}"

    target_opp_val = st.session_state.get(opp_key) or res_opp
    if target_opp_val and target_opp_val not in opp_options:
        opp_options = [target_opp_val] + [opt for opt in opp_options if opt != target_opp_val]

    if opp_key not in st.session_state or st.session_state[opp_key] not in opp_options:
      st.session_state[opp_key] = res_opp if (res_opp and res_opp in opp_options) else None

    order_list = ["先攻 (表)", "後攻 (裏)"]
    order_key = f"main_kagura_order_{selected_date_str}"
    if order_key not in st.session_state:
      st.session_state[order_key] = res_order if res_order else None

    with c1:
      st.write("")
      st.markdown(
          "<div style='font-size:14px; font-weight:bold;"
          " margin-bottom:4px;'>スコアラー</div>",
          unsafe_allow_html=True,
      )
      saved_scorer = st.session_state.get(scorer_key)
      scorer_label = (
          f"🟢 {local_fmt(saved_scorer)} 🔽"
          if saved_scorer
          else "スコアラー選択 🔽"
      )
      with st.popover(scorer_label, width="stretch"):
        st.markdown("##### 👥 スコアラーを選択")
        st.pills(
            "スコアラー選択",
            p_list,
            format_func=local_fmt,
            key=scorer_key,
            label_visibility="collapsed",
        )
      if saved_scorer:
        st.session_state["persistent_scorer"] = saved_scorer

    with c2:
      st.markdown(
          "<div style='font-size:14px; font-weight:bold;"
          " margin-bottom:4px;'>試合区分</div>",
          unsafe_allow_html=True,
      )
      cur_match = st.session_state.get(match_key)
      match_label = f"🟢 {cur_match} 🔽" if cur_match else "試合区分選択 🔽"
      with st.popover(match_label, width="stretch"):
        st.markdown("##### ⚾ 試合区分を選択")
        st.pills(
            "試合区分選択",
            match_options,
            key=match_key,
            label_visibility="collapsed",
        )

      st.write("")
      st.markdown(
          "<div style='font-size:14px; font-weight:bold;"
          " margin-bottom:4px;'>グラウンド</div>",
          unsafe_allow_html=True,
      )
      cur_ground = st.session_state.get(ground_key)
      ground_label = f"🟢 {cur_ground} 🔽" if cur_ground else "グラウンド選択 🔽"
      with st.popover(ground_label, width="stretch"):
        st.markdown("##### 🏟️ グラウンドを選択")
        st.pills(
            "グラウンド選択",
            ground_options,
            key=ground_key,
            label_visibility="collapsed",
        )

      if cur_ground == "Other" or cur_ground == "その他":
        ground_name_input = st.text_input(
            "グラウンド名入力",
            value=res_ground if res_ground else "その他グラウンド",
            key=f"main_custom_ground_{selected_date_str}",
        )
      else:
        ground_name_input = cur_ground if cur_ground else ""

    with c3:
      st.markdown(
          "<div style='font-size:14px; font-weight:bold;"
          " margin-bottom:4px;'>相手チーム</div>",
          unsafe_allow_html=True,
      )
      cur_opp = st.session_state.get(opp_key)
      opp_label = f"🟢 {cur_opp} 🔽" if cur_opp else "相手チーム選択 🔽"
      with st.popover(opp_label, width="stretch"):
        st.markdown("##### 🆚 相手チームを選択")
        st.pills(
            "相手チーム選択",
            opp_options,
            key=opp_key,
            label_visibility="collapsed",
        )

      if cur_opp == "Other" or cur_opp == "その他":
        opp_team_input = st.text_input(
            "相手チーム名入力",
            value=res_opp if res_opp else "相手チーム",
            key=f"main_custom_opp_{selected_date_str}",
        )
      else:
        opp_team_input = cur_opp if cur_opp else ""

      st.write("")
      st.markdown(
          "<div style='font-size:14px; font-weight:bold;"
          " margin-bottom:4px;'>攻守</div>",
          unsafe_allow_html=True,
      )
      cur_order = st.session_state.get(order_key)
      order_label = f"🟢 {cur_order} 🔽" if cur_order else "攻守選択 🔽"
      with st.popover(order_label, width="stretch"):
        st.markdown("##### 🔄 攻守を選択")
        st.pills(
            "攻守選択", order_list, key=order_key, label_visibility="collapsed"
        )
      kagura_order_input = cur_order if cur_order else ""

    match_type_input = st.session_state.get(match_key, "")

    st.write("")
    if st.button("⚙️ 試合設定を決定", width="stretch"):
      st.query_params["date"] = selected_date_str
      st.query_params["opp"] = opp_team_input
      st.query_params["match"] = match_type_input
      st.query_params["ground"] = ground_name_input
      st.query_params["order"] = kagura_order_input
      st.query_params["scorer"] = saved_scorer if saved_scorer else ""

      st.session_state["applied_settings"] = {
          "date": selected_date_str,
          "scorer": saved_scorer,
          "match_type": match_type_input,
          "ground": ground_name_input,
          "opp": opp_team_input,
          "order": kagura_order_input,
      }
      st.success("試合設定を反映しました！")
      st.rerun()

  if (
      "applied_settings" not in st.session_state
      or st.session_state["applied_settings"]["date"] != selected_date_str
  ):
    st.session_state["applied_settings"] = {
        "date": selected_date_str,
        "scorer": st.session_state.get(scorer_key),
        "match_type": st.session_state.get(match_key, ""),
        "ground": ground_name_input,
        "opp": opp_team_input,
        "order": st.session_state.get(order_key, ""),
    }

  applied = st.session_state["applied_settings"]
  current_date_str = applied["date"]
  match_type = applied["match_type"]
  ground_name = applied["ground"]
  opp_team = applied["opp"]
  kagura_order = applied["order"]

  st.write("")

  sub_page = st.radio(
      "入力サブメニュー",
      [
          "🏠 打撃成績入力",
          "🔥 投手成績入力",
          "📊 投手成績分析",
          "🎯 理想オーダー作成",
          "🤝 データ共有",
          "🔧 データ修正",
      ],
      horizontal=True,
      label_visibility="collapsed",
      key="input_sub_tab",
  )

  if sub_page == "🏠 打撃成績入力":
    batting.show_batting_page(
        df_batting,
        df_pitching,
        current_date_str,
        match_type,
        ground_name,
        opp_team,
        kagura_order,
    )
  elif sub_page == "🔥 投手成績入力":
    pitching.show_pitching_page(
        df_batting,
        df_pitching,
        current_date_str,
        match_type,
        ground_name,
        opp_team,
        kagura_order,
    )
  elif sub_page == "📊 投手成績分析":
    render_today_pitching_analysis(
        df_batting,
        df_pitching,
        current_date_str,
        match_type,
        opp_team,
        ALL_PLAYERS,
    )
  elif sub_page == "🎯 理想オーダー作成":
    ideal_order.show_ideal_order_tab(df_batting, df_pitching=df_pitching)
  elif sub_page == "🤝 データ共有":
    show_team_sharing_tab()
  elif sub_page == "🔧 データ修正":
    edit_data.show_edit_page(df_batting, df_pitching)

elif page == "チーム成績":
  _, official_game_types = get_cached_game_types(MY_DB_URL)
  team_stats.show_team_stats(
      df_batting,
      df_pitching,
      official_game_types=official_game_types,
  )

elif page == "個人成績":
  personal_stats.show_personal_stats(df_batting, df_pitching)

elif page == "データ分析":
  analysis.show_analysis_page(df_batting, df_pitching)

elif page == "リーグ戦績":
  show_league_stats()

elif page == "データ修正":
  edit_data.show_edit_page(df_batting, df_pitching)

elif page == "登録管理":
  player_management.show_player_management()