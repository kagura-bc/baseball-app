import pandas as pd
import streamlit as st
from streamlit_gsheets import GSheetsConnection
from config.settings import SPREADSHEET_URL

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


def filter_squad_df(df, require_squad_member=False):
    """試合種別が「SQUADリーグ」の行のみを抽出"""
    if df.empty or "試合種別" not in df.columns:
        return pd.DataFrame()

    m_type_norm = (
        df["試合種別"]
        .fillna("")
        .astype(str)
        .str.strip()
        .str.replace(r"\s+", "", regex=True)
        .str.lower()
    )
    mask = m_type_norm.isin(SQUAD_MATCH_TYPES)

    # 加盟チームフラグ（相手チーム登録）ともAND条件にしたい場合は True にする
    if require_squad_member and "SQUAD加盟" in df.columns:
        mask = mask & df["SQUAD加盟"].fillna(False).astype(bool)

    return df[mask].copy()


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


def render_team_standings(df_b, df_p, years, selected_year, key_prefix, scope_label):
    """チーム順位・戦績タブの描画"""
    year_label = "通算" if selected_year == "通算" else f"{selected_year}年"
    st.markdown(f"#### 🏆 {scope_label} チーム順位表（{year_label}）")

    if df_b.empty and df_p.empty:
        st.caption("チームデータがありません。")
        return

    min_games = st.number_input(
        "規定試合数（下限）",
        min_value=1,
        value=3,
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


def render_batting_leaders(df_b, hidden_players, key_prefix, scope_label, year_label):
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

    min_ab = st.number_input("規定打数下限", min_value=0, value=5, step=1, key=f"{key_prefix}_bat_min_ab_input")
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


def render_pitching_leaders(df_p, hidden_players, key_prefix, scope_label, year_label):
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

    min_inn = st.number_input("規定投球回下限（イニング）", min_value=0.0, value=1.0, step=1.0, key=f"{key_prefix}_pit_min_inn_input")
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


def show_league_stats():
    st.markdown("### 🌐 リーグ戦績")

    df_all_b, df_all_p, hidden_players = load_all_teams_data()

    if df_all_b.empty and df_all_p.empty:
        st.info("集計可能なチームデータが見つかりませんでした。")
        return

    df_all_b = add_date_year_cols(df_all_b)
    df_all_p = add_date_year_cols(df_all_p)

    df_squad_b = filter_squad_df(df_all_b)
    df_squad_p = filter_squad_df(df_all_p)

    scope_total, scope_squad = st.tabs([
        "🌐 トータル（カグスタ加盟全チーム）",
        "⚔️ SQUADリーグ戦績"
    ])

    with scope_total:
        render_stats_section(
            df_all_b,
            df_all_p,
            hidden_players,
            key_prefix="total",
            scope_label="トータル（全チーム）",
            empty_message="集計可能なチームデータが見つかりませんでした。"
        )

    with scope_squad:
        render_stats_section(
            df_squad_b,
            df_squad_p,
            hidden_players,
            key_prefix="squad",
            scope_label="SQUADリーグ",
            empty_message=(
                "試合種別が「SQUADリーグ」の戦績データが見つかりませんでした。\n"
                "試合登録時の試合区分で「SQUADリーグ」を選択して記録してください。"
            )
        )