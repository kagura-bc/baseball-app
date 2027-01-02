import html
import re
import pandas as pd
import streamlit as st
from streamlit_gsheets import GSheetsConnection
from config.settings import SPREADSHEET_URL

SQUAD_TOURNAMENT_SHEET = "SQUADトーナメント"
SQUAD_TOURNAMENT_MATCH_TYPES = {
    "squadトーナメント",
    "squad決勝トーナメント",
    "squadtournament",
}

# 「相手チーム登録」シートにSQUADリーグ判定列をまだ追加していない場合の暫定指定用
# 例: FALLBACK_SQUAD_TEAMS = {"チームA", "チームB"}
FALLBACK_SQUAD_TEAMS = set()


def is_squad_team_row(row, columns):
    """相手チーム登録の1行がSQUADリーグ加盟チームかどうかを判定"""
    squad_flag_cols = ["SQUADリーグ", "SQUAD", "SQUAD加盟", "squad_league"]
    league_name_cols = ["加盟リーグ", "所属リーグ", "リーグ", "リーグ区分", "区分"]
    truthy_values = {"true", "1", "1.0", "yes", "○", "〇", "◯", "加盟", "対象", "squad", "スクワッド"}

    for col in squad_flag_cols:
        if col in columns:
            val = row.get(col)
            if pd.isna(val):
                return False
            s = str(val).strip().lower()
            return s in truthy_values or ("squad" in s) or ("スクワッド" in s)

    for col in league_name_cols:
        if col in columns:
            val = row.get(col)
            if pd.isna(val):
                return False
            s = str(val).strip().lower()
            return ("squad" in s) or ("スクワッド" in s)

    return False


@st.cache_data(ttl=300, show_spinner=False)
def load_all_teams_data():
    """全登録チームのスプレッドシートからデータを取得・統合（5分間キャッシュ）"""
    conn = st.connection("gsheets", type=GSheetsConnection)
    try:
        df_teams = conn.read(spreadsheet=SPREADSHEET_URL, worksheet="相手チーム登録", ttl=0)
    except Exception:
        return pd.DataFrame(), pd.DataFrame(), set()

    if df_teams is None or df_teams.empty:
        return pd.DataFrame(), pd.DataFrame(), set()

    url_col = next((c for c in ["spreadsheet_url", "スプレッドシートURL", "URL"] if c in df_teams.columns), None)
    if not url_col:
        return pd.DataFrame(), pd.DataFrame(), set()

    all_batting_list = []
    all_pitching_list = []
    hidden_players = set()  # (所属チーム, 選手名)

    for _, row in df_teams.iterrows():
        team_name = str(row.get("チーム名", "")).strip()
        sheet_url = row.get(url_col)

        if pd.isna(sheet_url) or not str(sheet_url).startswith("http"):
            continue

        is_squad = is_squad_team_row(row, df_teams.columns) or (team_name in FALLBACK_SQUAD_TEAMS)

        try:
            # 1. 選手登録シートから成績非表示フラグを取得
            try:
                df_reg = conn.read(spreadsheet=sheet_url, worksheet="選手登録", ttl=0)
                if df_reg is not None and not df_reg.empty and "選手名" in df_reg.columns and "成績非表示" in df_reg.columns:
                    for _, p_row in df_reg.iterrows():
                        p_name = str(p_row.get("選手名", "")).strip()
                        p_hide = p_row.get("成績非表示", False)
                        if p_hide in [True, 1, "True", "TRUE", "true"]:
                            hidden_players.add((team_name, p_name))
            except Exception:
                pass

            # 2. 打撃成績の読み込み
            df_b = conn.read(spreadsheet=sheet_url, worksheet="打撃成績", ttl=0)
            if df_b is not None and not df_b.empty:
                df_b["所属チーム"] = team_name
                df_b["SQUAD加盟"] = is_squad
                all_batting_list.append(df_b)

            # 3. 投手成績の読み込み
            df_p = conn.read(spreadsheet=sheet_url, worksheet="投手成績", ttl=0)
            if df_p is not None and not df_p.empty:
                df_p["所属チーム"] = team_name
                df_p["SQUAD加盟"] = is_squad
                all_pitching_list.append(df_p)
        except Exception:
            continue

    df_all_b = pd.concat(all_batting_list, ignore_index=True) if all_batting_list else pd.DataFrame()
    df_all_p = pd.concat(all_pitching_list, ignore_index=True) if all_pitching_list else pd.DataFrame()

    return df_all_b, df_all_p, hidden_players


def add_date_year_cols(df):
    """日付列から DateStr (YYYY-MM-DD) と Year (YYYY または 不明) を付与"""
    if df.empty:
        return df.copy()
    out = df.copy()
    if "日付" in out.columns:
        dt = pd.to_datetime(out["日付"], errors="coerce")
        out["DateStr"] = dt.dt.strftime("%Y-%m-%d")
        out["Year"] = dt.dt.strftime("%Y").fillna("不明")
    return out


def get_available_years(df_b, df_p):
    """データ内に存在する有効な年度（4桁数字）を降順で返す"""
    years = set()
    for df in (df_b, df_p):
        if not df.empty and "Year" in df.columns:
            valid = df["Year"].dropna().astype(str).unique()
            years.update(y for y in valid if y.isdigit() and len(y) == 4)
    return sorted(years, reverse=True)


def filter_by_year(df, selected_year):
    """指定年度のデータを抽出（「通算」の場合はそのまま返す）"""
    if df.empty or selected_year == "通算" or "Year" not in df.columns:
        return df.copy()
    return df[df["Year"].astype(str) == selected_year].copy()


SQUAD_MATCH_TYPES = {"squadリーグ", "squad"}


def filter_by_match_types(df, match_types, require_squad_member=False):
    """指定した試合種別（正規化済み集合）に一致する行のみを抽出"""
    if df.empty or "試合種別" not in df.columns:
        return pd.DataFrame()

    m_type_norm = (
        df["試合種別"]
        .fillna("")
        .astype(str)
        .str.strip()
        .str.replace(r"[\s\u3000]+", "", regex=True)
        .str.lower()
    )
    mask = m_type_norm.isin(match_types)

    # 加盟チームフラグ（相手チーム登録）ともAND条件にしたい場合は True にする
    if require_squad_member and "SQUAD加盟" in df.columns:
        mask = mask & df["SQUAD加盟"].fillna(False).astype(bool)

    return df[mask].copy()


def filter_squad_df(df, require_squad_member=False):
    """試合種別が「SQUADリーグ」の行のみを抽出（本戦のみ）"""
    return filter_by_match_types(df, SQUAD_MATCH_TYPES, require_squad_member=require_squad_member)


def filter_squad_tournament_df(df, require_squad_member=False):
    """試合種別が「SQUADトーナメント」の行のみを抽出（別集計用）"""
    return filter_by_match_types(
        df, SQUAD_TOURNAMENT_MATCH_TYPES, require_squad_member=require_squad_member
    )


@st.cache_data(ttl=300, show_spinner=False)
def load_squad_tournament_sheet():
    """マスターDB(SPREADSHEET_URL)からSQUADトーナメント表シートを取得（5分間キャッシュ）"""
    conn = st.connection("gsheets", type=GSheetsConnection)
    try:
        df_tour = conn.read(
            spreadsheet=SPREADSHEET_URL,
            worksheet=SQUAD_TOURNAMENT_SHEET,
            ttl=0,
        )
    except Exception:
        return pd.DataFrame()

    if df_tour is None or df_tour.empty:
        return pd.DataFrame()

    return df_tour.copy()


def render_title_card(title_label, df_data, sort_col, name_col, team_col, val_fmt="{:.3f}", suffix="", ascending=False, top_n=30):
    """タイトル別のミニリーダーボード（カード形式）を出力"""
    with st.container(border=True):
        st.markdown(f"##### {title_label}")
        if df_data.empty:
            st.caption("データなし")
            return

        if ascending:
            target_df = df_data.copy()
        else:
            target_df = df_data[df_data[sort_col] > 0].copy()

        if target_df.empty:
            st.caption("対象者なし")
            return

        top_df = target_df.sort_values(by=sort_col, ascending=ascending).head(top_n).reset_index(drop=True)

        for i, row in top_df.iterrows():
            rank = i + 1
            icon = "🥇" if rank == 1 else "🥈" if rank == 2 else "🥉" if rank == 3 else f"**{rank}.**"
            p_name = row[name_col]
            t_name = row[team_col]
            val = row[sort_col]

            if callable(val_fmt):
                val_str = val_fmt(val)
            elif isinstance(val_fmt, str):
                try:
                    val_str = val_fmt.format(val)
                except ValueError:
                    val_str = val_fmt.format(int(val))
            else:
                val_str = str(val)

            st.markdown(
                f"{icon} **{p_name}** <small style='color:gray;'>({t_name})</small> : **{val_str}**{suffix}",
                unsafe_allow_html=True
            )


def calc_team_standings(df_b, df_p, min_games):
    """チームごとの戦績を集計し、(規定達成順位表, 規定未満参考表) を返す"""
    all_teams = set()
    if not df_b.empty and "所属チーム" in df_b.columns:
        all_teams.update(df_b["所属チーム"].unique())
    if not df_p.empty and "所属チーム" in df_p.columns:
        all_teams.update(df_p["所属チーム"].unique())

    if not all_teams:
        return pd.DataFrame(), pd.DataFrame()

    team_summary = []

    for team_name in all_teams:
        b_team = df_b[df_b["所属チーム"] == team_name] if (not df_b.empty and "所属チーム" in df_b.columns) else pd.DataFrame()
        p_team = df_p[df_p["所属チーム"] == team_name] if (not df_p.empty and "所属チーム" in df_p.columns) else pd.DataFrame()

        games_map = {}

        if not b_team.empty and {"DateStr", "対戦相手", "試合種別"}.issubset(b_team.columns):
            for (d_str, opp, m_type), group in b_team.groupby(["DateStr", "対戦相手", "試合種別"]):
                if not d_str or pd.isna(d_str):
                    continue

                match_date = pd.to_datetime(d_str, errors="coerce")
                match_year = match_date.year if pd.notna(match_date) else 2026

                valid_batting = group[group["イニング"] != "まとめ入力"] if "イニング" in group.columns else group
                valid_inn_mask_b = (
                    ~valid_batting["イニング"].astype(str).str.strip().isin(["", "nan", "None", "ー", "まとめ入力"])
                    if "イニング" in valid_batting.columns
                    else pd.Series(True, index=valid_batting.index)
                )

                if match_year in [2024, 2025]:
                    runs = int((valid_batting[valid_inn_mask_b]["結果"] == "得点").sum()) if "結果" in valid_batting.columns else 0
                else:
                    runs = int(valid_batting["結果"].isin(["得点", "本塁打"]).sum()) if "結果" in valid_batting.columns else 0

                key = (d_str, opp, m_type)
                if key not in games_map:
                    games_map[key] = {"得点": 0, "失点": 0}
                games_map[key]["得点"] = runs

        if not p_team.empty and {"DateStr", "対戦相手", "試合種別"}.issubset(p_team.columns):
            for (d_str, opp, m_type), group in p_team.groupby(["DateStr", "対戦相手", "試合種別"]):
                if not d_str or pd.isna(d_str):
                    continue

                match_date = pd.to_datetime(d_str, errors="coerce")
                match_year = match_date.year if pd.notna(match_date) else 2026

                valid_pitching = group[group["イニング"] != "まとめ入力"] if "イニング" in group.columns else group
                valid_inn_mask_p = (
                    ~valid_pitching["イニング"].astype(str).str.strip().isin(["", "nan", "None", "ー", "まとめ入力"])
                    if "イニング" in valid_pitching.columns
                    else pd.Series(True, index=valid_pitching.index)
                )

                if match_year in [2024, 2025]:
                    runs_allowed = int((valid_pitching[valid_inn_mask_p]["結果"] == "得点").sum()) if "結果" in valid_pitching.columns else 0
                else:
                    runs_allowed = int(valid_pitching["結果"].isin(["得点", "本塁打"]).sum()) if "結果" in valid_pitching.columns else 0

                key = (d_str, opp, m_type)
                if key not in games_map:
                    games_map[key] = {"得点": 0, "失点": 0}
                games_map[key]["失点"] = runs_allowed

        if not games_map:
            continue

        total_games, wins, losses, draws = 0, 0, 0, 0
        total_runs_scored, total_runs_conceded = 0, 0

        for g_info in games_map.values():
            s = g_info["得点"]
            l = g_info["失点"]

            total_games += 1
            total_runs_scored += s
            total_runs_conceded += l

            if s > l:
                wins += 1
            elif s < l:
                losses += 1
            else:
                draws += 1

        win_rate = (wins / total_games) if total_games > 0 else 0.0
        run_diff = total_runs_scored - total_runs_conceded

        team_summary.append({
            "チーム名": team_name,
            "試合数": total_games,
            "勝": wins,
            "敗": losses,
            "分": draws,
            "勝率": win_rate,
            "総得点": total_runs_scored,
            "総失点": total_runs_conceded,
            "得失点差": run_diff,
        })

    if not team_summary:
        return pd.DataFrame(), pd.DataFrame()

    df_rank = pd.DataFrame(team_summary)
    sort_cols = ["勝率", "勝", "得失点差", "総得点"]

    df_ranked = df_rank[df_rank["試合数"] >= min_games].sort_values(
        by=sort_cols, ascending=[False, False, False, False]
    ).reset_index(drop=True)
    if not df_ranked.empty:
        df_ranked.insert(0, "順位", range(1, len(df_ranked) + 1))

    df_under = df_rank[df_rank["試合数"] < min_games].sort_values(
        by=sort_cols, ascending=[False, False, False, False]
    ).reset_index(drop=True)

    return df_ranked, df_under


def build_yearly_rank_matrix(df_b, df_p, years, min_games):
    """通算と各年度の順位を1テーブルにまとめた比較表を作成"""
    matrix = {}
    sort_keys = {}

    periods = [("通算", "通算")] + [(y, f"{y}年") for y in years]
    for period_val, col_label in periods:
        df_b_p = filter_by_year(df_b, period_val)
        df_p_p = filter_by_year(df_p, period_val)
        df_ranked, df_under = calc_team_standings(df_b_p, df_p_p, min_games)

        if not df_ranked.empty:
            for _, row in df_ranked.iterrows():
                t_name = row["チーム名"]
                matrix.setdefault(t_name, {})[col_label] = (
                    f"{int(row['順位'])}位 ({int(row['勝'])}勝{int(row['敗'])}敗{int(row['分'])}分 / {row['勝率']:.3f})"
                )
                if period_val == "通算":
                    sort_keys[t_name] = (0, int(row["順位"]), 0)

        if not df_under.empty:
            for _, row in df_under.iterrows():
                t_name = row["チーム名"]
                matrix.setdefault(t_name, {})[col_label] = (
                    f"参考 ({int(row['勝'])}勝{int(row['敗'])}敗{int(row['分'])}分)"
                )
                if period_val == "通算":
                    sort_keys[t_name] = (1, -float(row["勝率"]), -int(row["勝"]))

    if not matrix:
        return pd.DataFrame()

    col_labels = [label for _, label in periods]
    ordered_teams = sorted(matrix.keys(), key=lambda t: sort_keys.get(t, (2, 0, 0)))

    rows = []
    for t_name in ordered_teams:
        entry = {"チーム名": t_name}
        for col_label in col_labels:
            entry[col_label] = matrix[t_name].get(col_label, "―")
        rows.append(entry)

    return pd.DataFrame(rows)


def render_team_standings(df_b, df_p, years, selected_year, key_prefix, scope_label, default_min_games=3):
    """チーム順位・戦績タブの描画"""
    year_label = "通算" if selected_year == "通算" else f"{selected_year}年"
    st.markdown(f"#### 🏆 {scope_label} チーム順位表（{year_label}）")

    if df_b.empty and df_p.empty:
        st.caption("チームデータがありません。")
        return

    min_games = st.number_input(
        "規定試合数（下限）",
        min_value=1,
        value=default_min_games,
        step=1,
        help="この試合数未満のチームは参考記録扱いになります",
        key=f"{key_prefix}_min_games"
    )

    df_b_target = filter_by_year(df_b, selected_year)
    df_p_target = filter_by_year(df_p, selected_year)
    df_ranked, df_under = calc_team_standings(df_b_target, df_p_target, min_games)

    if not df_ranked.empty:
        st.dataframe(
            df_ranked.style.format({
                "勝率": "{:.3f}",
                "得失点差": "{:+d}"
            }).background_gradient(subset=["勝率"], cmap="Reds"),
            width="stretch",
            hide_index=True
        )
    elif df_under.empty:
        st.caption(f"{year_label}の集計可能な試合データがありません。")
    else:
        st.caption(f"{year_label}に規定試合数（{min_games}試合）を満たすチームはありません。")

    if not df_under.empty:
        with st.expander(f"⚠️ 規定試合数（{min_games}試合）未満のチーム（参考記録）"):
            st.dataframe(
                df_under.style.format({
                    "勝率": "{:.3f}",
                    "得失点差": "{:+d}"
                }),
                width="stretch",
                hide_index=True
            )

    if years:
        with st.expander("📅 通算・年度別の順位まとめ"):
            st.caption(f"規定試合数: 通算・各年度とも {min_games}試合以上（未満は参考記録）")
            df_matrix = build_yearly_rank_matrix(df_b, df_p, years, min_games)
            if not df_matrix.empty:
                st.dataframe(df_matrix, width="stretch", hide_index=True)
            else:
                st.caption("集計可能な試合データがありません。")


def render_batting_leaders(df_b, hidden_players, key_prefix, scope_label, year_label, default_min_ab=5):
    """打撃タイトル・ランキングタブの描画"""
    st.markdown(f"#### 🏏 {scope_label} 打撃タイトル・部門別リーダー（{year_label}）")
    if df_b.empty:
        st.caption("打撃データがありません。")
        return

    b_p_col = "打者名" if "打者名" in df_b.columns else "選手名"
    df_b_calc = df_b[~df_b[b_p_col].astype(str).str.contains("チーム記録", na=False)].copy()
    if df_b_calc.empty:
        st.caption("打撃データがありません。")
        return

    df_b_calc["選手名"] = df_b_calc[b_p_col].astype(str).str.strip()
    df_b_calc["結果"] = df_b_calc["結果"].astype(str).str.replace(r"\s+", "", regex=True)
    df_b_calc["is_hit"] = df_b_calc["結果"].str.contains("単打|二塁打|三塁打|本塁打", na=False).astype(int)

    # personal_stats.py と統一：「スタメン」「ベンチ」「ー」を除外パターンに追加
    non_ab_pattern = "四球|死球|四死球|犠打|犠飛|打撃妨害|得点|盗塁|牽制|代走|走塁|暴投|捕逸|ボーク|守備|交代|スタメン|ベンチ|ー"
    is_valid = ~df_b_calc["結果"].isin(["", "nan", "None", "-"])
    is_not_excluded = ~df_b_calc["結果"].str.contains(non_ab_pattern, na=False)
    df_b_calc["is_ab"] = (is_valid & is_not_excluded).astype(int)

    df_b_calc["is_hr"] = df_b_calc["結果"].str.contains("本塁打", na=False).astype(int)
    df_b_calc["is_1b"] = df_b_calc["結果"].str.contains("単打", na=False).astype(int)
    df_b_calc["is_2b"] = df_b_calc["結果"].str.contains("二塁打", na=False).astype(int)
    df_b_calc["is_3b"] = df_b_calc["結果"].str.contains("三塁打", na=False).astype(int)
    df_b_calc["is_bb"] = df_b_calc["結果"].str.contains("四球|死球|四死球", na=False).astype(int)
    df_b_calc["is_sf"] = df_b_calc["結果"].str.contains("犠飛", na=False).astype(int)
    df_b_calc["is_sh"] = df_b_calc["結果"].str.contains("犠打", na=False).astype(int)

    df_b_calc["bases"] = (
        df_b_calc["is_1b"] * 1 +
        df_b_calc["is_2b"] * 2 +
        df_b_calc["is_3b"] * 3 +
        df_b_calc["is_hr"] * 4
    )

    for c in ["打点", "盗塁"]:
        if c not in df_b_calc.columns:
            df_b_calc[c] = 0
        df_b_calc[c] = pd.to_numeric(df_b_calc[c], errors="coerce").fillna(0)

    res_str = df_b_calc["結果"].astype(str)
    steal_mask = (res_str == "盗塁") | (res_str.str.contains("盗塁") & ~res_str.str.contains("盗塁死"))
    df_b_calc["盗塁"] = df_b_calc["盗塁"] + steal_mask.astype(int)

    date_series = df_b_calc["DateStr"].fillna("") if "DateStr" in df_b_calc.columns else ""
    opp_series = df_b_calc["対戦相手"].astype(str) if "対戦相手" in df_b_calc.columns else ""
    df_b_calc["MatchKey"] = date_series + "_" + opp_series

    bat_rank = df_b_calc.groupby(["所属チーム", "選手名"]).agg(
        試合数=("MatchKey", lambda s: len(s.unique())),
        打数=("is_ab", "sum"),
        安打=("is_hit", "sum"),
        本塁打=("is_hr", "sum"),
        打点=("打点", "sum"),
        盗塁=("盗塁", "sum"),
        四死球=("is_bb", "sum"),
        犠飛=("is_sf", "sum"),
        犠打=("is_sh", "sum"),
        bases=("bases", "sum")
    ).reset_index()

    # 成績非表示選手の除外
    if hidden_players and not bat_rank.empty:
        bat_rank = bat_rank[~bat_rank.apply(lambda r: (r["所属チーム"], r["選手名"]) in hidden_players, axis=1)]

    bat_rank["打席数"] = bat_rank["打数"] + bat_rank["四死球"] + bat_rank["犠飛"] + bat_rank["犠打"]
    bat_rank["打率"] = bat_rank.apply(lambda r: r["安打"] / r["打数"] if r["打数"] > 0 else 0.0, axis=1)
    bat_rank["出塁率"] = bat_rank.apply(lambda r: (r["安打"] + r["四死球"]) / r["打席数"] if r["打席数"] > 0 else 0.0, axis=1)
    bat_rank["長打率"] = bat_rank.apply(lambda r: r["bases"] / r["打数"] if r["打数"] > 0 else 0.0, axis=1)
    bat_rank["OPS"] = bat_rank["出塁率"] + bat_rank["長打率"]

    min_ab = st.number_input("規定打数下限", min_value=0, value=default_min_ab, step=1, key=f"{key_prefix}_bat_min_ab_input")
    df_bat_reg = bat_rank[bat_rank["打数"] >= min_ab].copy()

    # --- タイトル別 Top30 カード表示 (4列×2段) ---
    st.write("")
    c1, c2, c3, c4 = st.columns(4)
    with c1:
        render_title_card("👑 打率", df_bat_reg, "打率", "選手名", "所属チーム", val_fmt="{:.3f}", top_n=30)
    with c2:
        render_title_card("👑 安打", bat_rank, "安打", "選手名", "所属チーム", val_fmt="{:d}", suffix=" 本", top_n=30)
    with c3:
        render_title_card("👑 本塁打", bat_rank, "本塁打", "選手名", "所属チーム", val_fmt="{:d}", suffix=" 本", top_n=30)
    with c4:
        render_title_card("👑 打点", bat_rank, "打点", "選手名", "所属チーム", val_fmt="{:d}", suffix=" 点", top_n=30)

    st.write("")
    c5, c6, c7, c8 = st.columns(4)
    with c5:
        render_title_card("👑 盗塁", bat_rank, "盗塁", "選手名", "所属チーム", val_fmt="{:d}", suffix=" 個", top_n=30)
    with c6:
        render_title_card("👑 OPS", df_bat_reg, "OPS", "選手名", "所属チーム", val_fmt="{:.3f}", top_n=30)
    with c7:
        render_title_card("👑 出塁率", df_bat_reg, "出塁率", "選手名", "所属チーム", val_fmt="{:.3f}", top_n=30)
    with c8:
        render_title_card("👑 長打率", df_bat_reg, "長打率", "選手名", "所属チーム", val_fmt="{:.3f}", top_n=30)

    # --- 全データ一覧テーブル (Expander) ---
    st.write("")
    with st.expander("📊 全項目一覧テーブル (Top 30)"):
        target_col = st.selectbox(
            "並び替え項目",
            ["打率", "OPS", "安打", "本塁打", "打点", "盗塁", "出塁率", "長打率", "打数", "打席数", "試合数"],
            key=f"{key_prefix}_bat_table_sort"
        )
        filtered_bat = df_bat_reg.sort_values(by=target_col, ascending=False).head(30).reset_index(drop=True)
        if not filtered_bat.empty:
            filtered_bat.insert(0, "順位", range(1, len(filtered_bat) + 1))
            st.dataframe(
                filtered_bat[["順位", "所属チーム", "選手名", "打率", "OPS", "安打", "本塁打", "打点", "盗塁", "出塁率", "長打率", "打数", "打席数", "試合数"]].style.format({
                    "打率": "{:.3f}",
                    "OPS": "{:.3f}",
                    "出塁率": "{:.3f}",
                    "長打率": "{:.3f}"
                }).background_gradient(subset=[target_col], cmap="Reds"),
                width="stretch",
                hide_index=True
            )
        else:
            st.caption("規定打数を満たす選手がいません。")


def render_pitching_leaders(df_p, hidden_players, key_prefix, scope_label, year_label, default_min_inn=1.0):
    """投手タイトル・ランキングタブの描画"""
    st.markdown(f"#### ⚾ {scope_label} 投手タイトル・部門別リーダー（{year_label}）")
    if df_p.empty:
        st.caption("投手データがありません。")
        return

    p_p_col = "投手名" if "投手名" in df_p.columns else "選手名"
    df_p_calc = df_p[~df_p[p_p_col].astype(str).str.contains("チーム記録", na=False)].copy()
    if df_p_calc.empty:
        st.caption("投手データがありません。")
        return

    df_p_calc["投手名"] = df_p_calc[p_p_col].astype(str).str.strip()
    if "結果" in df_p_calc.columns:
        df_p_calc["結果"] = df_p_calc["結果"].astype(str).str.strip()
    else:
        df_p_calc["結果"] = ""
    if "Year" not in df_p_calc.columns:
        df_p_calc["Year"] = "不明"

    # personal_stats.py と統一：結果列からアウト数を正確に自動判定
    def calc_outs_from_result(val):
        res = str(val).strip()
        if "併殺" in res:
            return 2
        if "振り逃げ" in res:
            return 0
        if any(k in res for k in ["凡退", "三振", "犠打", "犠飛", "走塁死", "盗塁死"]):
            return 1
        return 0

    df_p_calc["アウト数"] = df_p_calc["結果"].apply(calc_outs_from_result)

    # 失点算出
    valid_p_inn = (
        ~df_p_calc["イニング"].astype(str).str.strip().isin(["", "nan", "None", "ー", "まとめ入力"])
        if "イニング" in df_p_calc.columns
        else pd.Series(True, index=df_p_calc.index)
    )
    is_p_2024_2025 = df_p_calc["Year"].astype(str).isin(["2024", "2025"])

    df_p_calc["失点"] = 0
    df_p_calc.loc[is_p_2024_2025 & valid_p_inn & (df_p_calc["結果"] == "得点"), "失点"] = 1
    df_p_calc.loc[(~is_p_2024_2025) & df_p_calc["結果"].isin(["得点", "本塁打"]), "失点"] = 1

    # 勝利判定
    df_p_calc["is_win"] = 0
    if "勝敗" in df_p_calc.columns and {"DateStr", "対戦相手"}.issubset(df_p_calc.columns):
        for _, group in df_p_calc.groupby(["所属チーム", "投手名", "DateStr", "対戦相手"]):
            r_str = "".join(group["勝敗"].dropna().astype(str).tolist())
            if "勝" in r_str or "○" in r_str:
                df_p_calc.loc[group.index[0], "is_win"] = 1

    for c in ["自責点", "被安打", "与四球", "奪三振"]:
        if c not in df_p_calc.columns:
            df_p_calc[c] = 0
        df_p_calc[c] = pd.to_numeric(df_p_calc[c], errors="coerce").fillna(0)

    temp_so = df_p_calc["結果"].isin(["三振", "振り逃げ三振"]).astype(int)
    df_p_calc["奪三振"] = df_p_calc[["奪三振"]].assign(flag=temp_so).max(axis=1)

    temp_bb = df_p_calc["結果"].isin(["四球", "死球"]).astype(int)
    df_p_calc["与四死球"] = df_p_calc[["与四球"]].assign(flag=temp_bb).max(axis=1)

    temp_hit = df_p_calc["結果"].isin(["安打", "単打", "二塁打", "三塁打", "本塁打"]).astype(int)
    df_p_calc["被安打"] = df_p_calc[["被安打"]].assign(flag=temp_hit).max(axis=1)

    date_series = df_p_calc["DateStr"].fillna("") if "DateStr" in df_p_calc.columns else ""
    opp_series = df_p_calc["対戦相手"].astype(str) if "対戦相手" in df_p_calc.columns else ""
    df_p_calc["MatchKey"] = date_series + "_" + opp_series

    pit_rank = df_p_calc.groupby(["所属チーム", "投手名"]).agg(
        登板数=("MatchKey", lambda s: len(s.unique())),
        アウト数=("アウト数", "sum"),
        勝利=("is_win", "sum"),
        奪三振=("奪三振", "sum"),
        与四死球=("与四死球", "sum"),
        失点=("失点", "sum"),
        自責点=("自責点", "sum"),
        被安打=("被安打", "sum")
    ).reset_index()

    # 成績非表示選手の除外
    if hidden_players and not pit_rank.empty:
        pit_rank = pit_rank[~pit_rank.apply(lambda r: (r["所属チーム"], r["投手名"]) in hidden_players, axis=1)]

    pit_rank["投球回_val"] = pit_rank["アウト数"] / 3
    pit_rank["投球回"] = pit_rank["アウト数"].apply(lambda x: f"{int(x // 3)}.{int(x % 3)}")
    pit_rank["防御率"] = pit_rank.apply(lambda r: (r["自責点"] * 7) / r["投球回_val"] if r["投球回_val"] > 0 else 99.99, axis=1)
    pit_rank["WHIP"] = pit_rank.apply(lambda r: (r["与四死球"] + r["被安打"]) / r["投球回_val"] if r["投球回_val"] > 0 else 99.99, axis=1)

    min_inn = st.number_input("規定投球回下限（イニング）", min_value=0.0, value=default_min_inn, step=1.0, key=f"{key_prefix}_pit_min_inn_input")
    df_pit_reg = pit_rank[pit_rank["投球回_val"] >= min_inn].copy()

    # --- タイトル別 Top30 カード表示 (3列×2段) ---
    st.write("")
    p1, p2, p3 = st.columns(3)
    with p1:
        render_title_card("👑 防御率", df_pit_reg, "防御率", "投手名", "所属チーム", val_fmt="{:.2f}", ascending=True, top_n=30)
    with p2:
        render_title_card("👑 勝利", pit_rank, "勝利", "投手名", "所属チーム", val_fmt="{:d}", suffix=" 勝", top_n=30)
    with p3:
        render_title_card("👑 奪三振", pit_rank, "奪三振", "投手名", "所属チーム", val_fmt="{:d}", suffix=" 個", top_n=30)

    st.write("")
    p4, p5, p6 = st.columns(3)
    with p4:
        render_title_card("👑 WHIP", df_pit_reg, "WHIP", "投手名", "所属チーム", val_fmt="{:.2f}", ascending=True, top_n=30)
    with p5:
        render_title_card("👑 投球回", pit_rank, "投球回_val", "投手名", "所属チーム", val_fmt=lambda v: f"{int(round(v * 3)) // 3}.{int(round(v * 3)) % 3}", suffix=" 回", top_n=30)
    with p6:
        render_title_card("👑 登板数", pit_rank, "登板数", "投手名", "所属チーム", val_fmt="{:d}", suffix=" 試合", top_n=30)

    # --- 全データ一覧テーブル (Expander) ---
    st.write("")
    with st.expander("📊 全項目一覧テーブル (Top 30)"):
        target_p_col = st.selectbox(
            "並び替え項目",
            ["奪三振", "登板数", "防御率", "勝利", "投球回", "失点", "自責点", "WHIP"],
            key=f"{key_prefix}_pit_table_sort"
        )
        ascending_flag = target_p_col in ["防御率", "失点", "自責点", "WHIP"]
        sort_key = "投球回_val" if target_p_col == "投球回" else target_p_col
        filtered_pit = df_pit_reg.sort_values(by=sort_key, ascending=ascending_flag).head(30).reset_index(drop=True)

        if not filtered_pit.empty:
            filtered_pit.insert(0, "順位", range(1, len(filtered_pit) + 1))
            styler = filtered_pit[
                ["順位", "所属チーム", "投手名", "登板数", "防御率", "勝利", "投球回", "奪三振", "失点", "自責点", "WHIP"]
            ].style.format({
                "防御率": "{:.2f}",
                "WHIP": "{:.2f}"
            })
            if pd.api.types.is_numeric_dtype(filtered_pit[target_p_col]):
                styler = styler.background_gradient(subset=[target_p_col], cmap="Blues")
            st.dataframe(styler, width="stretch", hide_index=True)
        else:
            st.caption("規定投球回を満たす投手がいません。")

def _norm_key(val) -> str:
    if pd.isna(val):
        return ""
    return re.sub(r"[\s\u3000]+", "", str(val)).lower()


def _norm_year_str(val) -> str:
    if pd.isna(val):
        return ""
    s = str(val).strip()
    if not s or s.lower() in {"nan", "none"}:
        return ""
    try:
        return str(int(float(s)))
    except (ValueError, TypeError):
        m = re.search(r"(\d{4})", s)
        return m.group(1) if m else s


def _norm_date_str(val) -> str:
    if pd.isna(val):
        return ""
    s = str(val).strip()
    if not s or s.lower() in {"nan", "none"}:
        return ""
    dt = pd.to_datetime(val, errors="coerce")
    if pd.isna(dt):
        return ""
    return dt.strftime("%Y-%m-%d")


def _parse_optional_int(val):
    if pd.isna(val):
        return None
    s = str(val).strip().translate(str.maketrans("０１２３４５６７８９", "0123456789"))
    if not s or s.lower() in {"nan", "none", "-", "ー", "―"}:
        return None
    try:
        return int(float(s))
    except (ValueError, TypeError):
        return None


def _clean_text(val) -> str:
    if pd.isna(val):
        return ""
    s = str(val).strip()
    return "" if s.lower() in {"nan", "none"} else s


def _normalize_match_id(raw_id) -> str:
    s = _norm_key(raw_id)
    if s in {"sf1", "準決勝1", "準決1", "m1"}:
        return "SF1"
    if s in {"sf2", "準決勝2", "準決2", "m2"}:
        return "SF2"
    if s in {"f", "final", "決勝", "決勝戦", "m3"}:
        return "F"
    if s in {"3rd", "3", "3位決定戦", "3位戦", "三位決定戦", "m4"}:
        return "3RD"
    return _clean_text(raw_id).upper()


def _calc_runs_from_df(group, match_year):
    valid = group[group["イニング"] != "まとめ入力"] if "イニング" in group.columns else group
    if valid.empty or "結果" not in valid.columns:
        return 0
    valid_inn_mask = (
        ~valid["イニング"].astype(str).str.strip().isin(["", "nan", "None", "ー", "まとめ入力"])
        if "イニング" in valid.columns
        else pd.Series(True, index=valid.index)
    )
    if match_year in [2024, 2025]:
        return int((valid[valid_inn_mask]["結果"] == "得点").sum())
    return int(valid["結果"].isin(["得点", "本塁打"]).sum())


def build_tournament_game_index(df_tour_b, df_tour_p):
    """SQUADトーナメント区分のスコア入力から (チームペア, 日付) 別の得失点・球場を構築"""
    records = {}

    def _ensure(team_name, opp_name, d_str):
        t_norm = _norm_key(team_name)
        o_norm = _norm_key(opp_name)
        if not t_norm or not o_norm or t_norm == o_norm or not d_str:
            return None, None
        pair_key = tuple(sorted((t_norm, o_norm)))
        entry = records.setdefault(
            (pair_key, d_str),
            {"date": d_str, "ground": "", "teams": {}},
        )
        t_rec = entry["teams"].setdefault(
            t_norm,
            {"scored": 0, "allowed": 0, "has_b": False, "has_p": False},
        )
        return entry, t_rec

    if not df_tour_b.empty and {"所属チーム", "DateStr", "対戦相手"}.issubset(df_tour_b.columns):
        for (team_name, d_str, opp), group in df_tour_b.groupby(["所属チーム", "DateStr", "対戦相手"]):
            d_clean = _clean_text(d_str)
            entry, t_rec = _ensure(team_name, opp, d_clean)
            if entry is None:
                continue
            dt = pd.to_datetime(d_clean, errors="coerce")
            m_year = dt.year if pd.notna(dt) else 2026
            t_rec["scored"] += _calc_runs_from_df(group, m_year)
            t_rec["has_b"] = True
            if not entry["ground"] and "グラウンド" in group.columns:
                gs = [_clean_text(x) for x in group["グラウンド"].dropna().tolist()]
                gs = [x for x in gs if x]
                if gs:
                    entry["ground"] = gs[0]

    if not df_tour_p.empty and {"所属チーム", "DateStr", "対戦相手"}.issubset(df_tour_p.columns):
        for (team_name, d_str, opp), group in df_tour_p.groupby(["所属チーム", "DateStr", "対戦相手"]):
            d_clean = _clean_text(d_str)
            entry, t_rec = _ensure(team_name, opp, d_clean)
            if entry is None:
                continue
            dt = pd.to_datetime(d_clean, errors="coerce")
            m_year = dt.year if pd.notna(dt) else 2026
            t_rec["allowed"] += _calc_runs_from_df(group, m_year)
            t_rec["has_p"] = True
            if not entry["ground"] and "グラウンド" in group.columns:
                gs = [_clean_text(x) for x in group["グラウンド"].dropna().tolist()]
                gs = [x for x in gs if x]
                if gs:
                    entry["ground"] = gs[0]

    return records


def _find_auto_score_for_match(team_a, team_b, target_date, game_index):
    na, nb = _norm_key(team_a), _norm_key(team_b)
    if not na or not nb or na == nb:
        return None

    pair_key = tuple(sorted((na, nb)))
    candidates = []
    for (pk, d_str), entry in game_index.items():
        if pk != pair_key:
            continue
        if target_date and d_str != target_date:
            continue

        rec_a = entry["teams"].get(na)
        rec_b = entry["teams"].get(nb)

        score_a = (
            rec_a["scored"] if (rec_a and rec_a["has_b"])
            else (rec_b["allowed"] if (rec_b and rec_b["has_p"]) else None)
        )
        score_b = (
            rec_b["scored"] if (rec_b and rec_b["has_b"])
            else (rec_a["allowed"] if (rec_a and rec_a["has_p"]) else None)
        )
        is_complete = (score_a is not None) and (score_b is not None)

        has_conflict = False
        if rec_a and rec_b:
            if rec_a["has_b"] and rec_b["has_p"] and rec_a["scored"] != rec_b["allowed"]:
                has_conflict = True
            if rec_b["has_b"] and rec_a["has_p"] and rec_b["scored"] != rec_a["allowed"]:
                has_conflict = True

        candidates.append({
            "date": d_str,
            "ground": entry["ground"],
            "score_a": score_a,
            "score_b": score_b,
            "is_complete": is_complete,
            "has_conflict": has_conflict,
            "sides_count": int(rec_a is not None) + int(rec_b is not None),
        })

    if not candidates:
        return None

    candidates.sort(
        key=lambda c: (int(c["is_complete"]), c["sides_count"], c["date"]),
        reverse=True,
    )
    return candidates[0]


def _resolve_team_placeholder(raw_name, resolved_map):
    name = _clean_text(raw_name)
    if not name:
        return "未定"
    norm = _norm_key(name)
    rules = [
        (r"^(sf1|準決勝1|準決1)(の)?勝者$", "SF1", "winner"),
        (r"^(sf2|準決勝2|準決2)(の)?勝者$", "SF2", "winner"),
        (r"^(sf1|準決勝1|準決1)(の)?敗者$", "SF1", "loser"),
        (r"^(sf2|準決勝2|準決2)(の)?敗者$", "SF2", "loser"),
    ]
    for pattern, ref_id, role in rules:
        if re.match(pattern, norm):
            ref = resolved_map.get(ref_id)
            if ref and ref.get(role):
                return ref[role]
            return name
    return name


def resolve_bracket_matches(df_year_sheet, game_index):
    """SF1/SF2 → F/3RD の順にチーム名・スコア・勝敗を確定させる"""
    defaults = {
        "SF1": "準決勝 ①",
        "SF2": "準決勝 ②",
        "F": "決勝",
        "3RD": "3位決定戦",
    }
    raw_map = {}
    if not df_year_sheet.empty and "試合ID" in df_year_sheet.columns:
        for _, row in df_year_sheet.iterrows():
            mid = _normalize_match_id(row.get("試合ID"))
            if mid in defaults:
                raw_map[mid] = row

    resolved = {}
    for mid in ["SF1", "SF2", "F", "3RD"]:
        row = raw_map.get(mid)
        if row is None:
            resolved[mid] = {
                "id": mid,
                "round_label": defaults[mid],
                "team_a": "未定",
                "team_b": "未定",
                "score_a": None,
                "score_b": None,
                "winner": None,
                "loser": None,
                "status": "未設定",
                "source": "―",
                "date": "",
                "ground": "",
                "note": "",
                "has_conflict": False,
            }
            continue

        round_label = _clean_text(row.get("ラウンド")) or defaults[mid]
        team_a = _resolve_team_placeholder(row.get("チームA"), resolved)
        team_b = _resolve_team_placeholder(row.get("チームB"), resolved)

        sheet_sa = _parse_optional_int(row.get("得点A"))
        sheet_sb = _parse_optional_int(row.get("得点B"))
        sheet_winner = _clean_text(row.get("勝者"))
        sheet_status = _clean_text(row.get("状態"))
        sheet_date = _norm_date_str(row.get("日付"))
        sheet_ground = _clean_text(row.get("球場"))
        sheet_note = _clean_text(row.get("備考"))

        score_a = sheet_sa
        score_b = sheet_sb
        source = "シート入力" if (sheet_sa is not None or sheet_sb is not None) else "―"
        date_str = sheet_date
        ground_str = sheet_ground
        has_conflict = False
        auto_info = None

        # シートの得点A/Bが両方空欄のときのみ、スコア入力データから自動反映
        if sheet_sa is None and sheet_sb is None and team_a != "未定" and team_b != "未定":
            auto_info = _find_auto_score_for_match(team_a, team_b, sheet_date, game_index)
            if auto_info is not None:
                score_a = auto_info["score_a"]
                score_b = auto_info["score_b"]
                source = "自動反映" if auto_info["is_complete"] else "自動反映(片側のみ)"
                has_conflict = auto_info["has_conflict"]
                if not date_str:
                    date_str = auto_info["date"]
                if not ground_str:
                    ground_str = auto_info["ground"]

        if sheet_status in {"中止", "延期"}:
            status = sheet_status
        elif sheet_status == "不戦勝":
            status = "不戦勝"
        elif sheet_sa is not None and sheet_sb is not None:
            status = sheet_status if sheet_status in {"終了", "引分"} else "終了"
        elif auto_info is not None:
            status = "終了" if auto_info["is_complete"] else "記録途中"
        elif sheet_winner:
            status = sheet_status or "終了"
        else:
            status = sheet_status or "予定"

        winner = None
        loser = None
        if status in {"終了", "不戦勝"}:
            if sheet_winner:
                nw = _norm_key(sheet_winner)
                if nw in {"a", _norm_key(team_a)} and team_a != "未定":
                    winner, loser = team_a, team_b
                elif nw in {"b", _norm_key(team_b)} and team_b != "未定":
                    winner, loser = team_b, team_a
            if winner is None and score_a is not None and score_b is not None:
                if score_a > score_b:
                    winner, loser = team_a, team_b
                elif score_b > score_a:
                    winner, loser = team_b, team_a
                else:
                    status = "引分"

        resolved[mid] = {
            "id": mid,
            "round_label": round_label,
            "team_a": team_a,
            "team_b": team_b,
            "score_a": score_a,
            "score_b": score_b,
            "winner": winner,
            "loser": loser,
            "status": status,
            "source": source,
            "date": date_str,
            "ground": ground_str,
            "note": sheet_note,
            "has_conflict": has_conflict,
        }

    return resolved


def _render_match_card_html(m, accent="#5D989B", tag_text=""):
    team_a = html.escape(m["team_a"])
    team_b = html.escape(m["team_b"])
    score_a = "―" if m["score_a"] is None else str(m["score_a"])
    score_b = "―" if m["score_b"] is None else str(m["score_b"])

    a_win = bool(m["winner"] and m["winner"] == m["team_a"])
    b_win = bool(m["winner"] and m["winner"] == m["team_b"])

    a_bg = "#ebf5f5" if a_win else "#ffffff"
    b_bg = "#ebf5f5" if b_win else "#ffffff"
    a_fw = "700" if a_win else "500"
    b_fw = "700" if b_win else "500"
    a_col = "#134e4a" if a_win else "#1f2937"
    b_col = "#134e4a" if b_win else "#1f2937"
    a_mark = " ◀" if a_win else ""
    b_mark = " ◀" if b_win else ""

    status_colors = {
        "終了": ("#dcfce7", "#166534"),
        "不戦勝": ("#fef3c7", "#92400e"),
        "引分": ("#e0e7ff", "#3730a3"),
        "記録途中": ("#ffedd5", "#9a3412"),
        "中止": ("#fee2e2", "#991b1b"),
        "延期": ("#fee2e2", "#991b1b"),
        "予定": ("#f3f4f6", "#4b5563"),
        "未設定": ("#f3f4f6", "#6b7280"),
    }
    st_bg, st_fg = status_colors.get(m["status"], ("#f3f4f6", "#4b5563"))

    header_title = html.escape(tag_text or m["round_label"])
    meta_parts = []
    if m["date"]:
        meta_parts.append(html.escape(m["date"]))
    if m["ground"]:
        meta_parts.append(html.escape(m["ground"]))
    meta_text = " / ".join(meta_parts) if meta_parts else "日程・球場未定"

    note_html = ""
    if m["note"]:
        note_html += f"<div style='font-size:11px;color:#6b7280;margin-top:2px;'>{html.escape(m['note'])}</div>"
    if m["has_conflict"]:
        note_html += "<div style='font-size:11px;color:#b91c1c;font-weight:600;margin-top:2px;'>⚠ 両チーム入力値に差異あり</div>"

    src_badge = ""
    if m["source"] == "自動反映":
        src_badge = "<span style='font-size:10px;color:#0f766e;background:#ccfbf1;padding:1px 6px;border-radius:8px;margin-left:4px;'>自動</span>"
    elif m["source"] == "自動反映(片側のみ)":
        src_badge = "<span style='font-size:10px;color:#9a3412;background:#ffedd5;padding:1px 6px;border-radius:8px;margin-left:4px;'>片側</span>"

    return (
        f"<div style='width:100%;box-sizing:border-box;background:#ffffff;border:1.5px solid {accent};"
        f"border-radius:10px;overflow:hidden;box-shadow:0 2px 6px rgba(0,0,0,0.06);font-family:\"Noto Sans JP\",sans-serif;'>"
        f"<div style='display:flex;justify-content:space-between;align-items:center;"
        f"padding:5px 10px;background:#f8fafc;border-bottom:1px solid #e2e8f0;'>"
        f"<span style='font-size:11px;font-weight:700;color:#334155;'>{header_title}{src_badge}</span>"
        f"<span style='font-size:10px;font-weight:700;background:{st_bg};color:{st_fg};padding:1px 7px;border-radius:10px;'>{html.escape(m['status'])}</span>"
        f"</div>"
        f"<div style='display:flex;justify-content:space-between;align-items:center;"
        f"padding:7px 10px;background:{a_bg};border-bottom:1px solid #e5e7eb;color:{a_col};font-weight:{a_fw};font-size:14px;'>"
        f"<span style='overflow:hidden;text-overflow:ellipsis;white-space:nowrap;padding-right:8px;'>{team_a}</span>"
        f"<span style='font-size:15px;font-variant-numeric:tabular-nums;white-space:nowrap;'>{score_a}{a_mark}</span>"
        f"</div>"
        f"<div style='display:flex;justify-content:space-between;align-items:center;"
        f"padding:7px 10px;background:{b_bg};color:{b_col};font-weight:{b_fw};font-size:14px;'>"
        f"<span style='overflow:hidden;text-overflow:ellipsis;white-space:nowrap;padding-right:8px;'>{team_b}</span>"
        f"<span style='font-size:15px;font-variant-numeric:tabular-nums;white-space:nowrap;'>{score_b}{b_mark}</span>"
        f"</div>"
        f"<div style='padding:5px 10px;background:#fafaf7;border-top:1px solid #e2e8f0;font-size:11px;color:#475569;'>"
        f"<div>{meta_text}</div>{note_html}"
        f"</div>"
        f"</div>"
    )


def build_4team_bracket_html(resolved):
    """4チーム＋3位決定戦のトーナメント表HTML（スマホ・タブレット横スクロール対応）"""
    sf1_card = _render_match_card_html(resolved["SF1"], accent="#5D989B", tag_text="準決勝 ① (SF1)")
    sf2_card = _render_match_card_html(resolved["SF2"], accent="#5D989B", tag_text="準決勝 ② (SF2)")
    f_card = _render_match_card_html(resolved["F"], accent="#5D989B", tag_text="🏆 決勝 (F)")
    t3_card = _render_match_card_html(resolved["3RD"], accent="#b45309", tag_text="🥉 3位決定戦 (3RD)")

    return (
        "<div style='overflow-x:auto;padding:8px 2px 12px 2px;'>"
        "<div style='min-width:610px;display:flex;flex-direction:column;gap:8px;'>"
        "<div style='display:flex;align-items:center;'>"
        "<div style='width:258px;text-align:center;font-size:13px;font-weight:700;color:#475569;'>準決勝</div>"
        "<div style='width:52px;'></div>"
        "<div style='width:258px;text-align:center;font-size:13px;font-weight:700;color:#475569;'>決勝</div>"
        "</div>"
        "<div style='display:flex;align-items:stretch;'>"
        "<div style='display:grid;grid-template-rows:1fr 1fr;width:284px;'>"
        "<div style='display:flex;align-items:stretch;'>"
        f"<div style='width:258px;display:flex;align-items:center;padding:8px 0;'>{sf1_card}</div>"
        "<div style='width:26px;display:flex;flex-direction:column;'>"
        "<div style='flex:1;'></div>"
        "<div style='flex:1;border-top:2px solid #5D989B;border-right:2px solid #5D989B;'></div>"
        "</div>"
        "</div>"
        "<div style='display:flex;align-items:stretch;'>"
        f"<div style='width:258px;display:flex;align-items:center;padding:8px 0;'>{sf2_card}</div>"
        "<div style='width:26px;display:flex;flex-direction:column;'>"
        "<div style='flex:1;border-bottom:2px solid #5D989B;border-right:2px solid #5D989B;'></div>"
        "<div style='flex:1;'></div>"
        "</div>"
        "</div>"
        "</div>"
        "<div style='width:26px;display:flex;flex-direction:column;'>"
        "<div style='flex:1;border-bottom:2px solid #5D989B;'></div>"
        "<div style='flex:1;'></div>"
        "</div>"
        f"<div style='width:258px;display:flex;align-items:center;padding:8px 0;'>{f_card}</div>"
        "</div>"
        "<div style='display:flex;margin-top:12px;padding-top:14px;border-top:1px dashed #cbd5e1;'>"
        "<div style='width:310px;display:flex;align-items:center;justify-content:flex-end;padding-right:14px;'>"
        "<span style='font-size:12px;font-weight:700;color:#b45309;'>準決勝敗者同士</span>"
        "</div>"
        f"<div style='width:258px;'>{t3_card}</div>"
        "</div>"
        "</div>"
        "</div>"
    )


def _get_bracket_years(df_bracket_raw):
    if df_bracket_raw.empty or "年度" not in df_bracket_raw.columns:
        return []
    ys = {_norm_year_str(v) for v in df_bracket_raw["年度"].dropna().tolist()}
    return sorted([y for y in ys if y.isdigit() and len(y) == 4], reverse=True)


def build_auto_seeded_bracket_rows(df_squad_b, df_squad_p, min_games=3, include_under=False):
    """SQUADリーグの通算順位から4チーム＋3位決定戦の仮ブラケット行を生成"""
    df_b = df_squad_b if df_squad_b is not None else pd.DataFrame()
    df_p = df_squad_p if df_squad_p is not None else pd.DataFrame()

    df_ranked, df_under = calc_team_standings(df_b, df_p, min_games)

    seeds = []  # (チーム名, 補足ラベル)
    if not df_ranked.empty:
        for _, row in df_ranked.head(4).iterrows():
            rank_no = int(row["順位"])
            w, l, d = int(row["勝"]), int(row["敗"]), int(row["分"])
            seeds.append((str(row["チーム名"]).strip(), f"通算{rank_no}位({w}勝{l}敗{d}分)"))

    if include_under and len(seeds) < 4 and not df_under.empty:
        needed = 4 - len(seeds)
        for _, row in df_under.head(needed).iterrows():
            pos = len(seeds) + 1
            w, l, d = int(row["勝"]), int(row["敗"]), int(row["分"])
            seeds.append((str(row["チーム名"]).strip(), f"参考{pos}位({w}勝{l}敗{d}分)"))

    def _slot(idx):
        if idx < len(seeds) and seeds[idx][0]:
            return seeds[idx]
        return (f"リーグ{idx + 1}位", f"通算{idx + 1}位未定")

    t1_name, t1_note = _slot(0)
    t2_name, t2_note = _slot(1)
    t3_name, t3_note = _slot(2)
    t4_name, t4_note = _slot(3)

    rows = [
        {
            "試合ID": "SF1",
            "ラウンド": "準決勝 ①",
            "チームA": t1_name,
            "チームB": t4_name,
            "状態": "予定",
            "備考": f"{t1_note} / {t4_note}",
        },
        {
            "試合ID": "SF2",
            "ラウンド": "準決勝 ②",
            "チームA": t2_name,
            "チームB": t3_name,
            "状態": "予定",
            "備考": f"{t2_note} / {t3_note}",
        },
        {
            "試合ID": "F",
            "ラウンド": "決勝",
            "チームA": "SF1勝者",
            "チームB": "SF2勝者",
            "状態": "予定",
            "備考": "",
        },
        {
            "試合ID": "3RD",
            "ラウンド": "3位決定戦",
            "チームA": "SF1敗者",
            "チームB": "SF2敗者",
            "状態": "予定",
            "備考": "",
        },
    ]
    return pd.DataFrame(rows), len(seeds)


def render_tournament_tab(
    df_tour_b_all,
    df_tour_p_all,
    df_bracket_raw,
    hidden_players,
    selected_year,
    df_squad_b_all=None,
    df_squad_p_all=None,
):
    """SQUAD決勝トーナメント表（4チーム＋3位決定戦）＋別集計スタッツ"""
    bracket_years = _get_bracket_years(df_bracket_raw)
    tour_data_years = get_available_years(df_tour_b_all, df_tour_p_all)
    all_bracket_candidates = sorted(set(bracket_years) | set(tour_data_years), reverse=True)

    if selected_year != "通算":
        target_bracket_year = selected_year
    elif all_bracket_candidates:
        target_bracket_year = st.radio(
            "トーナメント表の表示年度",
            options=all_bracket_candidates,
            index=0,
            format_func=lambda y: f"{y}年",
            horizontal=True,
            key="squad_tour_bracket_year_select",
        )
    else:
        target_bracket_year = ""

    c_head, c_btn = st.columns([4, 1])
    with c_head:
        title_year = f"{target_bracket_year}年 " if target_bracket_year else ""
        st.markdown(f"#### 🏁 {title_year}SQUAD決勝トーナメント（4チーム・3位決定戦）")
    with c_btn:
        if st.button("🔄 更新", key=f"refresh_tour_{target_bracket_year or 'all'}", width="stretch"):
            load_squad_tournament_sheet.clear()
            load_all_teams_data.clear()
            st.rerun()

    # シートに該当年度の登録があればシート優先、なければSQUADリーグ通算順位から自動選出
    is_auto_seeded = False
    if df_bracket_raw.empty:
        is_auto_seeded = True
        df_year_sheet = pd.DataFrame()
    else:
        df_b_sheet = df_bracket_raw.copy()
        if "年度" in df_b_sheet.columns and target_bracket_year:
            df_b_sheet["_norm_year"] = df_b_sheet["年度"].apply(_norm_year_str)
            df_year_sheet = df_b_sheet[df_b_sheet["_norm_year"] == target_bracket_year].copy()
        else:
            df_year_sheet = df_b_sheet

        if df_year_sheet.empty:
            is_auto_seeded = True

    if is_auto_seeded:
        seed_min_games = int(st.session_state.get("squad_min_games", 3))
        include_under = st.toggle(
            "規定試合数未満のチームも仮選出に含める（参考記録）",
            value=False,
            key="squad_tour_include_under",
        )
        df_year_sheet, seeded_count = build_auto_seeded_bracket_rows(
            df_squad_b_all,
            df_squad_p_all,
            min_games=seed_min_games,
            include_under=include_under,
        )
        if seeded_count > 0:
            st.caption(
                f"※ 「{SQUAD_TOURNAMENT_SHEET}」シート未登録のため、SQUADリーグの通算順位"
                f"（規定{seed_min_games}試合以上・順位順）から {seeded_count} チームを自動選出しています。"
                "組み合わせ確定後にシートへ登録すると固定されます。"
            )
        else:
            st.caption(
                f"※ 条件（規定{seed_min_games}試合以上）を満たすSQUADリーグ戦績がまだないため仮表示しています。"
                "試合データが蓄積されると通算順位から自動で埋まります。"
            )

    # シート未登録の自動選出時でも、SQUADトーナメント区分のスコアが入力されれば自動反映される
    df_idx_b = filter_by_year(df_tour_b_all, target_bracket_year) if target_bracket_year else df_tour_b_all
    df_idx_p = filter_by_year(df_tour_p_all, target_bracket_year) if target_bracket_year else df_tour_p_all
    game_index = build_tournament_game_index(df_idx_b, df_idx_p)

    resolved = resolve_bracket_matches(df_year_sheet, game_index)

    # 最終順位サマリー
    c1, c2, c3, c4 = st.columns(4)
    for col, label, name in [
        (c1, "🥇 優勝", resolved["F"]["winner"]),
        (c2, "🥈 準優勝", resolved["F"]["loser"]),
        (c3, "🥉 3位", resolved["3RD"]["winner"]),
        (c4, "4位", resolved["3RD"]["loser"]),
    ]:
        with col:
            with st.container(border=True):
                st.caption(label)
                st.markdown(f"**{name or '未定'}**")

    # トーナメント表ブラケット
    st.markdown(build_4team_bracket_html(resolved), unsafe_allow_html=True)

    # 試合結果一覧テーブル
    with st.expander("📋 トーナメント試合結果・反映元一覧", expanded=False):
        summary_rows = []
        for mid in ["SF1", "SF2", "F", "3RD"]:
            m = resolved[mid]
            score_txt = (
                f"{m['score_a']} - {m['score_b']}"
                if (m["score_a"] is not None and m["score_b"] is not None)
                else (f"{m['score_a']} - 未入力" if m["score_a"] is not None else "―")
            )
            summary_rows.append({
                "試合ID": m["id"],
                "ラウンド": m["round_label"],
                "日付": m["date"] or "未定",
                "対戦カード": f"{m['team_a']} vs {m['team_b']}",
                "スコア": score_txt,
                "勝者": m["winner"] or "―",
                "状態": m["status"],
                "データ元": m["source"],
                "球場": m["ground"] or "未定",
                "備考": m["note"],
            })
        st.dataframe(pd.DataFrame(summary_rows), width="stretch", hide_index=True)

    if any(resolved[k]["has_conflict"] for k in ["SF1", "SF2", "F", "3RD"]):
        st.warning(
            "両チームが入力したスコアに差異がある試合があります。"
            "各チームのスコア修正、またはシートの「得点A」「得点B」列への直接入力で確定できます。"
        )

    st.divider()

def render_stats_section(df_b, df_p, hidden_players, key_prefix, scope_label, empty_message):
    """年度切り替え＋（チーム順位・打撃・投手）サブタブの共通セクション描画"""
    if df_b.empty and df_p.empty:
        st.info(empty_message)
        return

    years = get_available_years(df_b, df_p)
    year_options = ["通算"] + years
    default_index = 1 if years else 0
    selected_year = st.radio(
        "対象年度",
        options=year_options,
        index=default_index,
        format_func=lambda y: "通算" if y == "通算" else f"{y}年",
        horizontal=True,
        key=f"{key_prefix}_year_select"
    )
    year_label = "通算" if selected_year == "通算" else f"{selected_year}年"

    df_b_target = filter_by_year(df_b, selected_year)
    df_p_target = filter_by_year(df_p, selected_year)

    tab_team, tab_bat, tab_pit = st.tabs([
        "🏆 チーム順位・戦績",
        "🏏 打撃タイトル・ランキング",
        "⚾ 投手タイトル・ランキング"
    ])

    with tab_team:
        render_team_standings(df_b, df_p, years, selected_year, key_prefix, scope_label)

    with tab_bat:
        render_batting_leaders(df_b_target, hidden_players, key_prefix, scope_label, year_label)

    with tab_pit:
        render_pitching_leaders(df_p_target, hidden_players, key_prefix, scope_label, year_label)


def render_squad_section(df_squad_b, df_squad_p, df_tour_b, df_tour_p, df_bracket_raw, hidden_players):
    """SQUADリーグ戦績（本戦）＋決勝トーナメント表＆別集計タブの描画"""
    league_years = get_available_years(df_squad_b, df_squad_p)
    tour_years = get_available_years(df_tour_b, df_tour_p)
    bracket_years = _get_bracket_years(df_bracket_raw)
    years = sorted(set(league_years) | set(tour_years) | set(bracket_years), reverse=True)

    year_options = ["通算"] + years
    default_index = 1 if years else 0
    selected_year = st.radio(
        "対象年度",
        options=year_options,
        index=default_index,
        format_func=lambda y: "通算" if y == "通算" else f"{y}年",
        horizontal=True,
        key="squad_year_select",
    )
    year_label = "通算" if selected_year == "通算" else f"{selected_year}年"

    df_squad_b_target = filter_by_year(df_squad_b, selected_year)
    df_squad_p_target = filter_by_year(df_squad_p, selected_year)

    tab_team, tab_bat, tab_pit, tab_tour = st.tabs([
        "🏆 チーム順位・戦績",
        "🏏 打撃タイトル・ランキング",
        "⚾ 投手タイトル・ランキング",
        "🏁 決勝トーナメント",
    ])

    with tab_team:
        render_team_standings(df_squad_b, df_squad_p, league_years, selected_year, "squad", "SQUADリーグ")

    with tab_bat:
        render_batting_leaders(df_squad_b_target, hidden_players, "squad", "SQUADリーグ", year_label)

    with tab_pit:
        render_pitching_leaders(df_squad_p_target, hidden_players, "squad", "SQUADリーグ", year_label)

    with tab_tour:
        render_tournament_tab(
            df_tour_b,
            df_tour_p,
            df_bracket_raw,
            hidden_players,
            selected_year,
            df_squad_b_all=df_squad_b,
            df_squad_p_all=df_squad_p,
        )


def show_league_stats():
    st.markdown("### 🌐 リーグ戦績")

    df_all_b, df_all_p, hidden_players = load_all_teams_data()
    df_bracket_raw = load_squad_tournament_sheet()

    df_all_b = add_date_year_cols(df_all_b)
    df_all_p = add_date_year_cols(df_all_p)

    df_squad_b = filter_squad_df(df_all_b)
    df_squad_p = filter_squad_df(df_all_p)
    df_tour_b = filter_squad_tournament_df(df_all_b)
    df_tour_p = filter_squad_tournament_df(df_all_p)

    scope_total, scope_squad = st.tabs([
        "🌐 トータル（カグスタ加盟全チーム）",
        "⚔️ SQUADリーグ戦績",
    ])

    with scope_total:
        render_stats_section(
            df_all_b,
            df_all_p,
            hidden_players,
            key_prefix="total",
            scope_label="トータル（全チーム）",
            empty_message="集計可能なチームデータが見つかりませんでした。",
        )

    with scope_squad:
        render_squad_section(
            df_squad_b,
            df_squad_p,
            df_tour_b,
            df_tour_p,
            df_bracket_raw,
            hidden_players,
        )