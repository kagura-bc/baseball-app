import re
import time
import pandas as pd
import streamlit as st
from config.settings import ALL_POSITIONS, SPREADSHEET_URL, TARGET_COLUMNS, MY_TEAM
from utils.players import get_active_players
from utils.ui import fmt_player_name, render_scoreboard
from utils.db import clear_game_data_cache, get_connection, update_sheet_with_retry
from views.team_sharing import share_match_data_to_opponent

st.markdown("""
<style>
/* すべてのボタンやインタラクティブ要素のタップ遅延を解除し、タッチレスポンスを向上 */
button, div[role="button"], input, select, .stButton > button, div[data-baseweb="popover"] {
    touch-action: manipulation !important;
    -webkit-tap-highlight-color: transparent !important;
}

/* ボタンの押し心地（視覚的フィードバック）を明確にする */
button:active, div[role="button"]:active {
    transform: scale(0.96);
    transition: transform 0.05s ease;
}

/* 📍 expander（責任投手設定アコーディオン）のタイトル文言を中央揃えにする */
div[data-testid="stExpander"] summary {
    display: flex !important;
    align-items: center !important;
    justify-content: center !important;
}

/* summary 内部の全テキスト・コンテナ要素を中央寄せ & 通常の文字の太さに変更 */
div[data-testid="stExpander"] summary > div,
div[data-testid="stExpander"] summary [data-testid="stMarkdownContainer"],
div[data-testid="stExpander"] summary p {
    display: flex !important;
    justify-content: center !important;
    align-items: center !important;
    width: 100% !important;
    text-align: center !important;
    font-weight: normal !important;  /* ← 通常の太さに変更 */
}
</style>
""", unsafe_allow_html=True)


# --- 🛠️ ヘルパー関数 ---

def local_fmt(name: str) -> str:
    """選手名に背番号等を付与した表示用文字列を返す"""
    return fmt_player_name(name, st.session_state.get("shared_player_numbers", {}))


def clean_player_name(name) -> str:
    """背番号などのカッコ表記を取り除き、純粋な選手名のみを取得"""
    if not name or pd.isna(name):
        return ""
    return str(name).split(" (")[0].strip()


def filter_today_df(df: pd.DataFrame, selected_date_str: str, opp_team: str = None) -> pd.DataFrame:
    """指定された日付（および対戦相手）でデータを絞り込む"""
    if df.empty or "日付" not in df.columns:
        return pd.DataFrame()
    mask = df["日付"].astype(str) == str(selected_date_str)
    if opp_team and "対戦相手" in df.columns:
        mask = mask & (df["対戦相手"].astype(str).str.strip() == str(opp_team).strip())
    return df[mask].copy()


def calculate_outs(df: pd.DataFrame) -> int:
    if df.empty or "結果" not in df.columns:
        return 0
    
    single_out_list = [
        "三振", "凡退(ゴロ)", "凡退(フライ)", "犠打(ゴロ)", "犠打(フライ)",
        "犠飛", "牽制死", "盗塁死", "走塁死"
    ]
    
    s_outs = len(df[df["結果"].isin(single_out_list)])
    d_outs = len(df[df["結果"] == "併殺打"]) * 2
    t_outs = len(df[df["結果"] == "三重殺"]) * 3
    return s_outs + d_outs + t_outs


def apply_dataframe_style(df: pd.DataFrame, highlight_func):
    """Pandasのバージョン差異(map / applymap)を吸収してスタイルを適用"""
    try:
        return df.style.map(highlight_func)
    except AttributeError:
        return df.style.applymap(highlight_func)


def highlight_batting(val):
    if isinstance(val, str):
        if "打点" in val:
            return "color: red; font-weight: bold;"
        elif any(hit in val for hit in ["単打", "二塁打", "三塁打", "本塁打"]):
            return "color: blue; font-weight: bold;"
    return ""


def highlight_pitching(val):
    if isinstance(val, str):
        if any(keyword in val for keyword in ["💥失点", "得点", "本塁打"]):
            return "color: red; font-weight: bold;"
        elif any(hit in val for hit in ["単打", "二塁打", "三塁打"]):
            return "color: blue; font-weight: bold;"
    return ""


def get_next_inning_with_suffix(curr_inn_str: str, suffix: str, full_list: list) -> str:
    """表裏混在のリストから、同じ表裏（自チーム守備回）の次のイニングを返す"""
    try:
        idx = full_list.index(curr_inn_str)
        for nxt in full_list[idx + 1:]:
            if nxt.endswith(suffix):
                return nxt
    except ValueError:
        pass
    return curr_inn_str


def render_bso_indicator(outs: int, balls: int, strikes: int, pitch_count: int, show_count: bool = True) -> str:
    """BSO（ボール・ストライク・アウト）および球数インジケーターのHTML生成"""
    out_circles = "".join([
        f'<span style="display:inline-block; width:22px; height:22px; border-radius:50%;'
        f' background-color:{"#ef4444" if i < outs else "#d1d5db"}; margin-right:5px;"></span>'
        for i in range(2)
    ])

    if not show_count:
        return f"""
        <div style="display: flex; align-items: center; gap: 18px; font-weight: bold; font-size: 18px; background-color: #f8f9fa; padding: 0 14px; height: 40px; box-sizing: border-box; border-radius: 8px; border: 1px solid #e5e7eb;">
            <div style="display: flex; align-items: center; white-space: nowrap;">
                <span style="margin-right: 6px; color: #ef4444; font-size: 18px;">O</span>{out_circles}
            </div>
            <div style="font-size: 13px; color: #6b7280; background-color: #ffffff; border: 1px solid #d1d5db; padding: 2px 12px; line-height: 1.3; border-radius: 12px; margin-left: auto; white-space: nowrap;">
                ボールカウント登録: OFF
            </div>
        </div>
        """

    ball_circles = "".join([
        f'<span style="display:inline-block; width:22px; height:22px; border-radius:50%;'
        f' background-color:{"#22c55e" if i < balls else "#d1d5db"}; margin-right:5px;"></span>'
        for i in range(3)
    ])
    strike_circles = "".join([
        f'<span style="display:inline-block; width:22px; height:22px; border-radius:50%;'
        f' background-color:{"#eab308" if i < strikes else "#d1d5db"}; margin-right:5px;"></span>'
        for i in range(2)
    ])

    return f"""
    <div style="display: flex; align-items: center; gap: 18px; font-weight: bold; font-size: 18px; background-color: #f8f9fa; padding: 0 14px; height: 40px; box-sizing: border-box; border-radius: 8px; border: 1px solid #e5e7eb;">
        <div style="display: flex; align-items: center; white-space: nowrap;">
            <span style="margin-right: 6px; color: #ef4444; font-size: 18px;">O</span>{out_circles}
        </div>
        <div style="display: flex; align-items: center; white-space: nowrap;">
            <span style="margin-right: 6px; color: #22c55e; font-size: 18px;">B</span>{ball_circles}
        </div>
        <div style="display: flex; align-items: center; white-space: nowrap;">
            <span style="margin-right: 6px; color: #eab308; font-size: 18px;">S</span>{strike_circles}
        </div>
        <div style="font-size: 14px; color: #374151; background-color: #ffffff; border: 1px solid #d1d5db; padding: 2px 12px; line-height: 1.3; border-radius: 12px; margin-left: auto; white-space: nowrap;">
            球数: <b style="font-size: 16px;">{pitch_count}</b> 球
        </div>
    </div>
    """


# --- 🏆 責任投手設定コンポーネント ---

def render_game_result_popover(
    df_pitching: pd.DataFrame,
    selected_date_str: str,
    match_type: str,
    ground_name: str,
    opp_team: str,
    ALL_PLAYERS: list,
    conn,
    ws_pitching: str,
    SPREADSHEET_URL: str,
    key_prefix: str = "pitching"
):
    """勝利・敗戦・セーブ・ホールド投手の一括設定ポップオーバーを描画"""
    opp_pitcher_options = []
    
    for i in range(20):
        pos = st.session_state.get(f"opp_sp_{i}")
        name = st.session_state.get(f"opp_sn_{i}")
        if name and name not in ["選手", "nan", "None", "", "未選択", "相手投手"]:
            if pos in ["投", "投手", "P"] or name not in opp_pitcher_options:
                opp_pitcher_options.append(name)
            
    dh_p = st.session_state.get("opp_sn_dh_pitcher")
    if dh_p and dh_p not in ["相手投手", "選手", "未選択", "nan", "None", ""]:
        opp_pitcher_options.append(dh_p)

    today_p = filter_today_df(df_pitching, selected_date_str, opp_team)
    p_col = "投手名" if "投手名" in df_pitching.columns else "選手名"

    if not today_p.empty and p_col in today_p.columns:
        existing_p = today_p[p_col].dropna().astype(str).str.strip().tolist()
        opp_pitcher_options.extend([p for p in existing_p if p not in ALL_PLAYERS and p not in ["相手投手"]])

    default_opps = [f"選手{i}" for i in range(1, 10)]
    opp_pitcher_options = list(dict.fromkeys([p for p in opp_pitcher_options + default_opps if p and p not in ["nan", "None", "", "相手投手"]]))

    init_win, init_lose, init_save = "なし", "なし", "なし"
    init_holds = []
    init_opp_win, init_opp_lose, init_opp_save = "なし", "なし", "なし"
    init_opp_holds = []

    if not today_p.empty and "勝敗" in today_p.columns:
        for _, r in today_p.iterrows():
            p_name = str(r.get(p_col, "")).strip()
            dec = str(r.get("勝敗", "")).strip()
            if not p_name or dec in ["", "ー", "nan", "None"]:
                continue

            is_my_team = any(clean_player_name(p) == p_name or p == p_name for p in ALL_PLAYERS)

            if is_my_team:
                matched_p = next((p for p in ALL_PLAYERS if clean_player_name(p) == p_name or p == p_name), p_name)
                if dec in ["勝利", "勝", "○"]:
                    init_win = matched_p
                elif dec in ["敗戦", "敗", "●"]:
                    init_lose = matched_p
                elif dec in ["セーブ", "S"]:
                    init_save = matched_p
                elif dec in ["ホールド", "H"]:
                    if matched_p not in init_holds:
                        init_holds.append(matched_p)
            else:
                if dec in ["勝利", "勝", "○"]:
                    init_opp_win = p_name
                elif dec in ["敗戦", "敗", "●"]:
                    init_opp_lose = p_name
                elif dec in ["セーブ", "S"]:
                    init_opp_save = p_name
                elif dec in ["ホールド", "H"]:
                    if p_name not in init_opp_holds:
                        init_opp_holds.append(p_name)

    summary_parts = []
    if init_win != "なし":
        summary_parts.append(f"勝:{clean_player_name(init_win)}")
    if init_lose != "なし":
        summary_parts.append(f"敗:{clean_player_name(init_lose)}")
    if init_opp_win != "なし":
        summary_parts.append(f"相手勝:{init_opp_win}")
    if init_opp_lose != "なし":
        summary_parts.append(f"相手敗:{init_opp_lose}")

    summary_str = f" ({' / '.join(summary_parts)})" if summary_parts else ""

    k_win = f"{key_prefix}_dec_my_win"
    k_lose = f"{key_prefix}_dec_my_lose"
    k_save = f"{key_prefix}_dec_my_save"
    k_holds = f"{key_prefix}_dec_my_holds"

    k_opp_win = f"{key_prefix}_dec_opp_win"
    k_opp_lose = f"{key_prefix}_dec_opp_lose"
    k_opp_save = f"{key_prefix}_dec_opp_save"
    k_opp_holds = f"{key_prefix}_dec_opp_holds"
    k_btn_save = f"{key_prefix}_btn_save_dec_pills"

    with st.expander(f"🏆 責任投手（勝・敗・S・H）を一括設定{summary_str} 🔽", expanded=False):
        t_my, t_opp = st.tabs(["🏠 自チーム", f"⚾ 相手チーム ({opp_team})"])

        w_opts = ["なし"] + ALL_PLAYERS
        ow_opts = ["なし"] + opp_pitcher_options

        with t_my:
            st.markdown("##### 🏠 自チーム責任投手")
            c1, c2 = st.columns(2)
            
            with c1:
                cur_win = st.session_state.get(k_win, init_win if init_win in w_opts else "なし")
                lbl_win = f"🟢 勝: {clean_player_name(cur_win)} 🔽" if cur_win != "なし" else "勝利投手 (W) 選択 🔽"
                with st.popover(lbl_win, width="stretch"):
                    st.markdown("##### 勝利投手 (W) を選択")
                    st.pills("勝利投手", w_opts, default=init_win if init_win in w_opts else "なし", format_func=local_fmt, key=k_win, label_visibility="collapsed")

                cur_save = st.session_state.get(k_save, init_save if init_save in w_opts else "なし")
                lbl_save = f"🟢 S: {clean_player_name(cur_save)} 🔽" if cur_save != "なし" else "セーブ投手 (S) 選択 🔽"
                with st.popover(lbl_save, width="stretch"):
                    st.markdown("##### セーブ投手 (S) を選択")
                    st.pills("セーブ投手", w_opts, default=init_save if init_save in w_opts else "なし", format_func=local_fmt, key=k_save, label_visibility="collapsed")

            with c2:
                cur_lose = st.session_state.get(k_lose, init_lose if init_lose in w_opts else "なし")
                lbl_lose = f"🟢 敗: {clean_player_name(cur_lose)} 🔽" if cur_lose != "なし" else "敗戦投手 (L) 選択 🔽"
                with st.popover(lbl_lose, width="stretch"):
                    st.markdown("##### 敗戦投手 (L) を選択")
                    st.pills("敗戦投手", w_opts, default=init_lose if init_lose in w_opts else "なし", format_func=local_fmt, key=k_lose, label_visibility="collapsed")

                cur_holds = st.session_state.get(k_holds, [h for h in init_holds if h in ALL_PLAYERS])
                holds_str = ", ".join([clean_player_name(h) for h in cur_holds]) if cur_holds else ""
                lbl_holds = f"🟢 H: {holds_str} 🔽" if cur_holds else "ホールド投手 (H) 選択 🔽"
                with st.popover(lbl_holds, width="stretch"):
                    st.markdown("##### ホールド投手 (H) を選択（複数可）")
                    st.pills("ホールド投手", ALL_PLAYERS, selection_mode="multi", default=[h for h in init_holds if h in ALL_PLAYERS], format_func=local_fmt, key=k_holds, label_visibility="collapsed")

        with t_opp:
            st.markdown(f"##### ⚾ 相手チーム ({opp_team}) 責任投手")
            c1, c2 = st.columns(2)
            
            with c1:
                cur_opp_win = st.session_state.get(k_opp_win, init_opp_win if init_opp_win in ow_opts else "なし")
                lbl_opp_win = f"🟢 勝: {cur_opp_win} 🔽" if cur_opp_win != "なし" else "相手勝利投手 (W) 選択 🔽"
                with st.popover(lbl_opp_win, width="stretch"):
                    st.markdown("##### 相手 勝利投手 (W) を選択")
                    st.pills("相手 勝利投手", ow_opts, default=init_opp_win if init_opp_win in ow_opts else "なし", key=k_opp_win, label_visibility="collapsed")

                cur_opp_save = st.session_state.get(k_opp_save, init_opp_save if init_opp_save in ow_opts else "なし")
                lbl_opp_save = f"🟢 S: {cur_opp_save} 🔽" if cur_opp_save != "なし" else "相手セーブ投手 (S) 選択 🔽"
                with st.popover(lbl_opp_save, width="stretch"):
                    st.markdown("##### 相手 セーブ投手 (S) を選択")
                    st.pills("相手 セーブ投手", ow_opts, default=init_opp_save if init_opp_save in ow_opts else "なし", key=k_opp_save, label_visibility="collapsed")

            with c2:
                cur_opp_lose = st.session_state.get(k_opp_lose, init_opp_lose if init_opp_lose in ow_opts else "なし")
                lbl_opp_lose = f"🟢 敗: {cur_opp_lose} 🔽" if cur_opp_lose != "なし" else "相手敗戦投手 (L) 選択 🔽"
                with st.popover(lbl_opp_lose, width="stretch"):
                    st.markdown("##### 相手 敗戦投手 (L) を選択")
                    st.pills("相手 敗戦投手", ow_opts, default=init_opp_lose if init_opp_lose in ow_opts else "なし", key=k_opp_lose, label_visibility="collapsed")

                cur_opp_holds = st.session_state.get(k_opp_holds, [h for h in init_opp_holds if h in opp_pitcher_options])
                opp_holds_str = ", ".join(cur_opp_holds) if cur_opp_holds else ""
                lbl_opp_holds = f"🟢 H: {opp_holds_str} 🔽" if cur_opp_holds else "相手ホールド投手 (H) 選択 🔽"
                with st.popover(lbl_opp_holds, width="stretch"):
                    st.markdown("##### 相手 ホールド投手 (H) を選択（複数可）")
                    st.pills("相手 ホールド投手", opp_pitcher_options, selection_mode="multi", default=[h for h in init_opp_holds if h in opp_pitcher_options], key=k_opp_holds, label_visibility="collapsed")

        st.markdown("---")
        if st.button("💾 責任投手を一括保存", type="primary", width="stretch", key=k_btn_save):
            sel_win_val = st.session_state.get(k_win, "なし")
            sel_lose_val = st.session_state.get(k_lose, "なし")
            sel_save_val = st.session_state.get(k_save, "なし")
            sel_holds_val = st.session_state.get(k_holds, [])

            sel_opp_win_val = st.session_state.get(k_opp_win, "なし")
            sel_opp_lose_val = st.session_state.get(k_opp_lose, "なし")
            sel_opp_save_val = st.session_state.get(k_opp_save, "なし")
            sel_opp_holds_val = st.session_state.get(k_opp_holds, [])

            dec_map = {}
            if sel_win_val and sel_win_val != "なし":
                dec_map[clean_player_name(sel_win_val)] = "勝利"
            if sel_lose_val and sel_lose_val != "なし":
                dec_map[clean_player_name(sel_lose_val)] = "敗戦"
            if sel_save_val and sel_save_val != "なし":
                dec_map[clean_player_name(sel_save_val)] = "セーブ"
            for h in sel_holds_val:
                dec_map[clean_player_name(h)] = "ホールド"

            if sel_opp_win_val and sel_opp_win_val != "なし":
                dec_map[sel_opp_win_val.strip()] = "勝利"
            if sel_opp_lose_val and sel_opp_lose_val != "なし":
                dec_map[sel_opp_lose_val.strip()] = "敗戦"
            if sel_opp_save_val and sel_opp_save_val != "なし":
                dec_map[sel_opp_save_val.strip()] = "セーブ"
            for h in sel_opp_holds_val:
                dec_map[h.strip()] = "ホールド"

            updated_df = df_pitching.copy() if not df_pitching.empty else pd.DataFrame(columns=[
                "ID", "日付", "グラウンド", "対戦相手", "試合種別", "イニング", p_col, "結果", "自責点", "勝敗"
            ])

            if "日付" in updated_df.columns and "対戦相手" in updated_df.columns:
                target_dt = pd.to_datetime(selected_date_str, errors="coerce")
                target_d_str = target_dt.strftime("%Y-%m-%d") if pd.notna(target_dt) else str(selected_date_str).strip()
                row_d_str = pd.to_datetime(updated_df["日付"], errors="coerce").dt.strftime("%Y-%m-%d")
                today_mask = (
                    (row_d_str == target_d_str) &
                    (updated_df["対戦相手"].astype(str).str.strip() == str(opp_team).strip())
                )
                if "試合種別" in updated_df.columns:
                    today_mask = today_mask & (updated_df["試合種別"].astype(str).str.strip() == str(match_type).strip())
                updated_df.loc[today_mask, "勝敗"] = "ー"

                current_max_id = int(pd.to_numeric(updated_df["ID"], errors="coerce").fillna(0).max()) if not updated_df.empty and "ID" in updated_df.columns else 0

                for p_name, dec_val in dec_map.items():
                    p_mask = today_mask & (updated_df[p_col].astype(str).str.strip() == p_name)
                    if p_mask.any():
                        updated_df.loc[p_mask, "勝敗"] = dec_val
                    else:
                        current_max_id += 1
                        new_row = {
                            "ID": current_max_id,
                            "日付": selected_date_str,
                            "グラウンド": ground_name,
                            "対戦相手": opp_team,
                            "試合種別": match_type,
                            "イニング": "試合終了",
                            p_col: p_name,
                            "結果": "ー",
                            "打点": 0,
                            "自責点": 0,
                            "勝敗": dec_val,
                            "エラー野手": ""
                        }
                        updated_df = pd.concat([updated_df, pd.DataFrame([new_row])], ignore_index=True)

            for col in TARGET_COLUMNS:
                if col not in updated_df.columns:
                    updated_df[col] = 0 if col in ["ID", "打点", "自責点", "球数", "ストライク", "ファールボール", "ボール"] else ""

            save_df = updated_df[TARGET_COLUMNS].copy()

            try:
                target_url = str(st.session_state.get("my_spreadsheet_url", SPREADSHEET_URL)).strip() or SPREADSHEET_URL
                update_sheet_with_retry(conn, target_url, ws_pitching, save_df)

                if "日付" in updated_df.columns:
                    updated_df["Year"] = pd.to_datetime(updated_df["日付"], errors="coerce").dt.strftime("%Y").fillna("不明")

                st.session_state["cached_df_pitching"] = updated_df
                st.session_state.pop(f"cache_pitching_{target_url}_{selected_date_str}_{opp_team}_{match_type}", None)
                clear_game_data_cache()

                st.success("✅ 責任投手情報を保存しました！")
                time.sleep(0.5)
                st.rerun()
            except Exception as e:
                st.error(f"保存失敗: {e}")


# --- 直近の投手スコア登録を取り消す（Undo）関数 ---
def undo_last_pitching_entry(df_pitching, selected_date_str, opp_team, match_type, ws_pitching, conn):
    target_date_str = pd.to_datetime(selected_date_str, errors='coerce').strftime('%Y-%m-%d')
    if "日付" in df_pitching.columns:
        df_pitching_copy = df_pitching.copy()
        df_pitching_copy["_date_str"] = pd.to_datetime(df_pitching_copy["日付"], errors='coerce').dt.strftime('%Y-%m-%d')
        today_pit = df_pitching_copy[
            (df_pitching_copy["_date_str"] == target_date_str) & 
            (df_pitching_copy["対戦相手"].astype(str).str.strip() == str(opp_team).strip()) & 
            (df_pitching_copy["試合種別"].astype(str).str.strip() == str(match_type).strip())
        ]
    else:
        today_pit = pd.DataFrame()

    if today_pit.empty:
        st.warning("⚠️ 取り消し可能な本日の投手スコア登録データがありません。")
        return

    last_ids = st.session_state.get("last_added_ids_pitching", [])
    if not last_ids:
        max_id = pd.to_numeric(today_pit["ID"], errors="coerce").max()
        if pd.notna(max_id):
            last_ids = [int(max_id)]

    if not last_ids:
        st.warning("⚠️ 取り消し対象のデータが見つかりませんでした。")
        return

    last_numeric_ids = set(pd.to_numeric(pd.Series(last_ids), errors="coerce").dropna().tolist())
    df_numeric_ids = pd.to_numeric(df_pitching["ID"], errors="coerce")
    df_filtered = df_pitching[~df_numeric_ids.isin(last_numeric_ids)].copy()
    
    if "_date_str" in df_filtered.columns:
        df_filtered = df_filtered.drop(columns=["_date_str"])

    for col in TARGET_COLUMNS:
        if col not in df_filtered.columns:
            df_filtered[col] = 0 if col in ["ID", "打点", "自責点", "球数", "ストライク", "ファールボール", "ボール"] else ""

    df_to_save = df_filtered[TARGET_COLUMNS].copy()

    try:
        target_url = str(st.session_state.get("my_spreadsheet_url", SPREADSHEET_URL)).strip() or SPREADSHEET_URL
        update_sheet_with_retry(conn, target_url, ws_pitching, df_to_save)

        if "日付" in df_filtered.columns:
            df_filtered["Year"] = pd.to_datetime(df_filtered["日付"], errors="coerce").dt.strftime("%Y").fillna("不明")

        st.session_state["cached_df_pitching"] = df_filtered
        cache_key = f"cache_pitching_{target_url}_{selected_date_str}_{opp_team}_{match_type}"
        st.session_state[cache_key] = df_filtered
        st.session_state.pop("last_added_ids_pitching", None)
        clear_game_data_cache()

        st.session_state["p_persistent_runners"] = {"1b": None, "2b": None, "3b": None}
        st.session_state["p_clear_counter"] = st.session_state.get("p_clear_counter", 0) + 1

        keys_to_clear = [k for k in list(st.session_state.keys()) if any(k.startswith(p) for p in [
            "p_runner_", "pitching_quick_", "p_b_count_", "p_s_count_", "p_f_count_", "p_pitch_count_"
        ])]
        for k in keys_to_clear:
            del st.session_state[k]

        st.success("✅ 直近のスコア登録を取り消しました！")
        time.sleep(0.5)
        st.rerun()
    except Exception as e:
        st.error(f"取り消しに失敗しました: {e}")


# --- メインページ表示関数 ---
def show_pitching_page(df_batting: pd.DataFrame, df_pitching: pd.DataFrame, selected_date_str: str, match_type: str, ground_name: str, opp_team: str, kagura_order: str):
    my_url = str(st.session_state.get("my_spreadsheet_url", SPREADSHEET_URL)).strip() or SPREADSHEET_URL
    fetched_players, fetched_numbers = get_active_players(spreadsheet_url=my_url)
    ALL_PLAYERS = fetched_players
    PLAYER_NUMBERS = fetched_numbers

    st.session_state["shared_player_numbers"] = PLAYER_NUMBERS

    if not ALL_PLAYERS:
        st.error("⚠️ 選手データの取得に一時的に失敗しました。通信環境を確認し、画面を再読み込みしてください。")
        st.stop()

    ws_pitching = "投手成績"
    conn = get_connection()

    pos_options = ["未選択", "DH", "投", "捕", "一", "二", "三", "遊", "左", "中", "右", "打", "走"]

    # ★ ここを追加（本日のデータを絞り込んで定義）
    today_batting_df = filter_today_df(df_batting, selected_date_str, opp_team)
    today_pitching_df = filter_today_df(df_pitching, selected_date_str, opp_team)

    # 自チームが先攻かどうかの判定（表記揺れに対応）
    is_kagura_top = "先攻" in str(kagura_order)
    
    # 自チーム守備イニング（攻撃が先攻(表)なら投手成績は「裏」、後攻(裏)なら「表」）
    p_inning_suffix = "裏" if is_kagura_top else "表"
    target_default_p_inn = f"1回{p_inning_suffix}"

    # ★ 1回表〜12回裏まで表・裏の両方を生成（チェックより前に定義）
    inn_options = [f"{i}回{half}" for i in range(1, 13) for half in ["表", "裏"]]

    if "persistent_enable_pitch_count" not in st.session_state:
        st.session_state["persistent_enable_pitch_count"] = True

    current_match_id = f"{selected_date_str}_{opp_team}_{match_type}_{kagura_order}"

    # セッション状態のデフォルト値を安全に初期化
    if "opp_batter_count" not in st.session_state:
        st.session_state["opp_batter_count"] = 9
    if "opp_batter_index" not in st.session_state:
        st.session_state["opp_batter_index"] = 1

    if st.session_state.get("last_p_match_id") != current_match_id:
        keys_to_reset = [
            "p_det_inn", "opp_batter_index", "p_persistent_runners", "opp_sn_dh_pitcher", "opp_lineup_states", "opp_dh_pitcher_name_state"
        ]
        for k in list(st.session_state.keys()):
            if k in keys_to_reset or k.startswith("sync_") or k.startswith("opp_sp_") or k.startswith("opp_sn_") or k.startswith("pill_opp_") or "pitching_quick" in k or "p_runner" in k or "p_b_count" in k or "p_s_count" in k or "p_f_count" in k or "p_pitch_count" in k:
                del st.session_state[k]
        st.session_state["last_p_match_id"] = current_match_id
        st.session_state["p_clear_counter"] = 0
        st.session_state["p_det_inn"] = target_default_p_inn
        curr_counter = 0

    if "p_det_inn" not in st.session_state or st.session_state["p_det_inn"] not in inn_options:
        st.session_state["p_det_inn"] = target_default_p_inn

    # 同期キーに current_match_id を含めるよう修正
    sync_key = f"sync_pitching_{current_match_id}"
    if sync_key not in st.session_state:
        if not today_pitching_df.empty:
            if "種別" in today_pitching_df.columns:
                history_details = today_pitching_df[
                    today_pitching_df["種別"].astype(str).str.contains("詳細", na=False) |
                    (~today_pitching_df["イニング"].astype(str).isin(["試合終了", "まとめ入力", "", "nan"]) & today_pitching_df["打順"].notna())
                ]
            else:
                history_details = today_pitching_df[
                    ~today_pitching_df["イニング"].astype(str).isin(["試合終了", "まとめ入力", "", "nan"]) & today_pitching_df["打順"].notna()
                ]
        else:
            history_details = pd.DataFrame()

        if not history_details.empty:
            last_rec = history_details.iloc[-1]
            last_inn = str(last_rec.get("イニング", "")).strip()
            if last_inn and last_inn in inn_options:
                st.session_state["p_det_inn"] = last_inn
            else:
                st.session_state["p_det_inn"] = target_default_p_inn
            try:
                last_order = last_rec.get("打順")
                if pd.notna(last_order) and str(last_order).strip() not in ["", "nan"]:
                    last_idx = int(float(last_order))
                elif "種別" in last_rec and ":" in str(last_rec.get("種別", "")):
                    last_idx = int(str(last_rec.get("種別", "")).split(":")[1].replace("番打者", ""))
                else:
                    last_idx = 1
                st.session_state["opp_batter_index"] = (last_idx % st.session_state.get("opp_batter_count", 9)) + 1
            except (IndexError, ValueError):
                pass
        else:
            st.session_state["p_det_inn"] = target_default_p_inn
            st.session_state["opp_batter_index"] = 1
            
        st.session_state[sync_key] = True

    current_inn_val = st.session_state.get("p_det_inn", f"1回{p_inning_suffix}")

    if current_inn_val.endswith(p_inning_suffix) and not today_pitching_df.empty and "イニング" in today_pitching_df.columns:
        p_inn_df_check = today_pitching_df[today_pitching_df["イニング"] == current_inn_val]
        existing_outs = calculate_outs(p_inn_df_check)
        if existing_outs >= 3:
            next_inn = get_next_inning_with_suffix(current_inn_val, p_inning_suffix, inn_options)
            if next_inn != current_inn_val:
                current_inn_val = next_inn
                st.session_state["p_det_inn"] = current_inn_val

    # 1. スコアボード用データの準備と描画
    scoreboard_df = today_batting_df[today_batting_df["イニング"] != "まとめ入力"] if not today_batting_df.empty else today_batting_df
    render_scoreboard(scoreboard_df, today_pitching_df, selected_date_str, match_type, ground_name, opp_team, is_kagura_top)

    # 📍 責任投手設定 と データ共有ボタンを横並び (1 : 1) に配置
    col_top_act1, col_top_act2 = st.columns([1, 1])

    with col_top_act1:
        # 2. 責任投手（勝・敗・S・H）を一括設定
        render_game_result_popover(df_pitching, selected_date_str, match_type, ground_name, opp_team, ALL_PLAYERS, conn, ws_pitching, SPREADSHEET_URL, key_prefix="pitching")

    with col_top_act2:
        # 3. 相手チームへのデータ共有・送信
        with st.popover(f"📤 この試合データを対戦相手【{opp_team}】に共有・送信する", width="stretch"):
            st.markdown(f"##### 🤝 対戦相手【{opp_team}】へのデータ共有")
            st.caption("ホストチームとして記録したこの試合のスコア（打撃・投手データ）を反転させ、相手チームのスプレッドシートへ自動登録します。")
            st.warning("※ 相手チーム側に同じ日付・同じ対戦相手のデータが既に存在する場合は、最新データで上書き更新されます。")
            
            if st.button(f"🚀 【{opp_team}】のスプレッドシートに送信する", type="primary", width="stretch", key=f"share_btn_pitching_{selected_date_str}_{opp_team}"):
                with st.spinner("相手チームのデータベースへ送信中..."):
                    conn_db = get_connection()
                    success, msg = share_match_data_to_opponent(
                        conn=conn_db,
                        host_team_name=st.session_state.get("my_team_name", MY_TEAM),
                        target_opp=opp_team,
                        match_date_str=selected_date_str,
                        match_type=match_type,
                        match_bat=today_batting_df,
                        match_pit=today_pitching_df
                    )
                    if success:
                        st.success(msg)
                        st.balloons()
                    else:
                        st.error(msg)

    if "opp_batter_offset" not in st.session_state:
        st.session_state["opp_batter_offset"] = 0

    if "opp_lineup_states" not in st.session_state:
        st.session_state["opp_lineup_states"] = {}

    if not today_pitching_df.empty and "結果" in today_pitching_df.columns:
        opp_b_col = "打者名" if "打者名" in today_pitching_df.columns else "選手名"
        opp_pos_col = "守備位置" if "守備位置" in today_pitching_df.columns else ("位置" if "位置" in today_pitching_df.columns else "守備位置")
        opp_lineup_df = today_pitching_df[today_pitching_df["結果"].astype(str).isin(["スタメン", "守備変更", "交代", "試合前"])]
        for i in range(20):
            order_num = i + 1
            order_rows = opp_lineup_df[pd.to_numeric(opp_lineup_df["打順"], errors="coerce") == order_num]
            if not order_rows.empty:
                latest_row = order_rows.iloc[-1]
                latest_name = str(latest_row.get(opp_b_col, "")).strip()
                latest_pos = str(latest_row.get(opp_pos_col, "")).strip()
                if latest_name and latest_name not in ["nan", "None", ""]:
                    st.session_state["opp_lineup_states"][i] = {
                        "name": latest_name,
                        "pos": latest_pos if latest_pos and latest_pos != "nan" else "未選択"
                    }

        opp_dh_rows = opp_lineup_df[
            (opp_lineup_df[opp_pos_col].astype(str) == "投") &
            (
                opp_lineup_df["打順"].isna() |
                (opp_lineup_df["打順"].astype(str).str.strip() == "") |
                (opp_lineup_df["打順"].astype(str).str.strip() == "nan")
            )
        ]
        if not opp_dh_rows.empty:
            opp_dh_latest = str(opp_dh_rows.iloc[-1].get(opp_b_col, "")).strip()
            if opp_dh_latest and opp_dh_latest not in ["nan", "None", ""]:
                st.session_state["opp_dh_pitcher_name_state"] = opp_dh_latest

    for idx_sync, info in st.session_state.get("opp_lineup_states", {}).items():
        sp_k = f"opp_sp_{idx_sync}"
        sn_k = f"opp_sn_{idx_sync}"
        if sp_k not in st.session_state and info.get("pos") in pos_options:
            st.session_state[sp_k] = info["pos"]
        if sn_k not in st.session_state and info.get("name"):
            st.session_state[sn_k] = info["name"]

    if "opp_dh_pitcher_name_state" in st.session_state and "opp_sn_dh_pitcher" not in st.session_state:
        st.session_state["opp_sn_dh_pitcher"] = st.session_state["opp_dh_pitcher_name_state"]

    # ★ チーム共有タブから渡されたオーダーを、ウィジェット描画前に反映する
    if "pending_opp_order_data" in st.session_state:
        pending = st.session_state.pop("pending_opp_order_data")
        starters = pending["starters"]
        bench_players = pending["bench_players"]
        opp_name = pending["opp_name"]

        st.session_state["opp_batter_count"] = max(9, len(starters))

        for idx, s in enumerate(starters):
            st.session_state[f"opp_sp_{idx}"] = s["pos"]
            st.session_state[f"opp_sn_{idx}"] = s["name"]

        for idx in range(len(starters), 20):
            st.session_state.pop(f"opp_sp_{idx}", None)
            st.session_state.pop(f"opp_sn_{idx}", None)

        st.session_state["persistent_opp_bench"] = bench_players
        st.session_state["opp_bench_selection_widget"] = bench_players

        st.success(
            f"✅ {opp_name} のオーダー（スタメン {len(starters)}名 ＋ ベンチ控え {len(bench_players)}名）を反映しました！控え選手は選手選択肢から選択可能です。"
        )

    # 🏃 走者・相手選手選択用リスト（opp_player_options）を上位スコープで事前に構築
    default_opp_players = [f"選手{i}" for i in range(1, 21)]
    opp_player_options = []

    if "fetched_opp_players" in st.session_state:
        df_opp_p = st.session_state["fetched_opp_players"]
        p_col_opp = "打者名" if "打者名" in df_opp_p.columns else "選手名"
        if isinstance(df_opp_p, pd.DataFrame) and not df_opp_p.empty and p_col_opp in df_opp_p.columns:
            opp_player_options.extend(df_opp_p[p_col_opp].dropna().astype(str).str.strip().tolist())

    if "fetched_opp_order" in st.session_state:
        df_opp_o = st.session_state["fetched_opp_order"]
        if isinstance(df_opp_o, pd.DataFrame) and not df_opp_o.empty:
            o_col_p = "打者名" if "打者名" in df_opp_o.columns else "選手名"
            if o_col_p in df_opp_o.columns:
                opp_player_options.extend(df_opp_o[o_col_p].dropna().astype(str).str.strip().tolist())

    opp_bench_list = st.session_state.get("persistent_opp_bench", [])
    for b_name in opp_bench_list:
        if b_name and str(b_name) not in ["None", "nan", ""]:
            opp_player_options.append(str(b_name).strip())

    for k, v in list(st.session_state.items()):
        if k.startswith("opp_sn_") and v and str(v) not in ["None", "nan", "選手", "相手投手", "未選択"]:
            opp_player_options.append(str(v).strip())

    default_names = {f"選手{i}" for i in range(1, 21)}
    real_players = [p for p in opp_player_options if p and p not in default_names and not p.startswith("選手") and p not in ["相手投手", "未選択"]]

    if real_players:
        active_sn = [str(st.session_state.get(f"opp_sn_{i}")).strip() for i in range(20) if st.session_state.get(f"opp_sn_{i}")]
        opp_player_options = list(dict.fromkeys(real_players + [p for p in active_sn if p and p not in ["None", "nan", "", "相手投手", "未選択"]]))
    else:
        opp_player_options = list(default_opp_players)

    opp_player_options = list(dict.fromkeys([p for p in opp_player_options if p and p not in ["nan", "None", "", "相手投手", "未選択"]]))

    # ==================================================
    # ⚾ 投手成績入力用フラグメント
    # ==================================================
    @st.fragment
    def pitching_input_fragment():
        # Fragment単独実行時のキー欠損を完全に防ぐ安全策
        if "opp_batter_count" not in st.session_state:
            st.session_state["opp_batter_count"] = 9
        if "opp_batter_index" not in st.session_state:
            st.session_state["opp_batter_index"] = 1
        curr_counter = st.session_state.get("p_clear_counter", 0)

        # 1. スコア登録実行 & 取り消しボタン
        c_sub1, c_sub2 = st.columns([3, 2])
        with c_sub1:
            submit_detail = st.button("スコア登録実行", type="primary", width="stretch", key="submit_pitching_action")
        with c_sub2:
            undo_submit_detail = st.button("↺ 直近の登録を取り消す", type="secondary", width="stretch", key="undo_pitching_action", help="直前に登録した投手スコアデータを取り消して登録前の状態に戻します")
        if undo_submit_detail:
            st.session_state["pitching_error_msg"] = None  # 取り消し時にクリア
            undo_last_pitching_entry(df_pitching, selected_date_str, opp_team, match_type, ws_pitching, conn)

        # ★ エラーメッセージ表示
        if st.session_state.get("pitching_error_msg"):
            st.error(st.session_state["pitching_error_msg"])
            st.session_state["pitching_error_msg"] = None

        # イニング選択とBSO・球数インジケーターのカラム比率を微調整 (1.3 : 3.7)
        c_inn, c_outs = st.columns([1.3, 3.7])

        with c_inn:
            try:
                def_inn_ix = inn_options.index(current_inn_val)
            except (ValueError, TypeError):
                def_inn_ix = 0

            current_inn = st.selectbox(
                "イニング選択", 
                inn_options, 
                index=def_inn_ix, 
                key=f"p_select_inn_{curr_counter}",
                label_visibility="collapsed"
            )
            st.session_state["p_det_inn"] = current_inn

            # 📍 相手打順調整（オフセット）をイニング選択の下にコンパクト埋め込み
            opp_offset_val = st.session_state.get('opp_batter_offset', 0)
            st.markdown(
                f"<div style='font-size:12px; font-weight:bold; color:#555; height:22px; line-height:22px; text-align:center;'>"
                f"📍 打順調整 ({opp_offset_val})</div>", 
                unsafe_allow_html=True
            )
            
            adj_c1, adj_c2, adj_c3 = st.columns([1, 1, 1])
            with adj_c1:
                if st.button("◀", key=f"btn_p_adj_prev_{curr_counter}", width="stretch", help="打順を1つ戻す"):
                    st.session_state["opp_batter_offset"] = opp_offset_val - 1
                    st.rerun()
            with adj_c2:
                if st.button("🔄", key=f"btn_p_adj_reset_{curr_counter}", width="stretch", help="打順オフセットをリセット"):
                    st.session_state["opp_batter_offset"] = 0
                    st.rerun()
            with adj_c3:
                if st.button("▶", key=f"btn_p_adj_next_{curr_counter}", width="stretch", help="打順を1つ進める"):
                    st.session_state["opp_batter_offset"] = opp_offset_val + 1
                    st.rerun()

        with c_outs:
            p_inn_df_disp = (
                today_pitching_df[today_pitching_df["イニング"] == current_inn]
                if not today_pitching_df.empty and "イニング" in today_pitching_df.columns
                else pd.DataFrame()
            )
            disp_outs = calculate_outs(p_inn_df_disp) % 3

            toggle_p_key = f"toggle_p_pitch_count_{curr_counter}"
            persisted_enable = st.session_state.get("persistent_enable_pitch_count", True)
            st.session_state[toggle_p_key] = persisted_enable
            if not persisted_enable:
                st.session_state[f"p_b_count_{curr_counter}"] = 0
                st.session_state[f"p_s_count_{curr_counter}"] = 0
                st.session_state[f"p_f_count_{curr_counter}"] = 0
                st.session_state[f"p_pitch_count_{curr_counter}"] = 0

            def _sync_p_pitch_toggle():
                val = st.session_state.get(toggle_p_key, True)
                st.session_state["persistent_enable_pitch_count"] = val
                if not val:
                    st.session_state[f"p_b_count_{curr_counter}"] = 0
                    st.session_state[f"p_s_count_{curr_counter}"] = 0
                    st.session_state[f"p_f_count_{curr_counter}"] = 0
                    st.session_state[f"p_pitch_count_{curr_counter}"] = 0

            bso_col_left, bso_col_right = st.columns([2.5, 1.2], vertical_alignment="center")
            with bso_col_right:
                enable_pitch_count = st.toggle(
                    "ボールカウント・球数を登録する",
                    key=toggle_p_key,
                    on_change=_sync_p_pitch_toggle,
                    help="OFFにするとBSF・球数の記録を無効にし、投球結果に伴う1球追加も行いません。"
                )

            b_cnt = st.session_state.get(f"p_b_count_{curr_counter}", 0)
            s_cnt = st.session_state.get(f"p_s_count_{curr_counter}", 0)
            p_cnt = st.session_state.get(f"p_pitch_count_{curr_counter}", 0)

            with bso_col_left:
                st.markdown(render_bso_indicator(disp_outs, b_cnt, s_cnt, p_cnt, show_count=enable_pitch_count), unsafe_allow_html=True)

            if enable_pitch_count:
                b_col1, b_col2, b_col3, b_col4 = st.columns([1.1, 1.1, 1.1, 0.8])

                with b_col1:
                    st.markdown("<div style='font-size:12px; font-weight:bold; text-align:center; color:#22c55e; height:22px; line-height:22px;'>🟢 ボール</div>", unsafe_allow_html=True)
                    bc1, bc2 = st.columns(2)
                    with bc1:
                        if st.button("➖", key=f"btn_p_b_sub_{curr_counter}", width="stretch", disabled=(b_cnt <= 0)):
                            st.session_state[f"p_pitch_count_{curr_counter}"] = max(0, p_cnt - 1)
                            st.session_state[f"p_b_count_{curr_counter}"] = max(0, b_cnt - 1)
                            st.rerun()
                    with bc2:
                        if st.button("➕", key=f"btn_p_b_add_{curr_counter}", width="stretch", disabled=(b_cnt >= 3)):
                            st.session_state[f"p_pitch_count_{curr_counter}"] = p_cnt + 1
                            if b_cnt < 3:
                                st.session_state[f"p_b_count_{curr_counter}"] = b_cnt + 1
                            st.rerun()

                with b_col2:
                    st.markdown("<div style='font-size:12px; font-weight:bold; text-align:center; color:#eab308; height:22px; line-height:22px;'>🟡 ストライク</div>", unsafe_allow_html=True)
                    sc1, sc2 = st.columns(2)
                    with sc1:
                        if st.button("➖", key=f"btn_p_s_sub_{curr_counter}", width="stretch", disabled=(s_cnt <= 0)):
                            st.session_state[f"p_pitch_count_{curr_counter}"] = max(0, p_cnt - 1)
                            st.session_state[f"p_s_count_{curr_counter}"] = max(0, s_cnt - 1)
                            st.rerun()
                    with sc2:
                        if st.button("➕", key=f"btn_p_s_add_{curr_counter}", width="stretch", disabled=(s_cnt >= 2)):
                            st.session_state[f"p_pitch_count_{curr_counter}"] = p_cnt + 1
                            if s_cnt < 2:
                                st.session_state[f"p_s_count_{curr_counter}"] = s_cnt + 1
                            st.rerun()

                f_cnt = st.session_state.get(f"p_f_count_{curr_counter}", 0)

                with b_col3:
                    st.markdown("<div style='font-size:12px; font-weight:bold; text-align:center; color:#6b7280; height:22px; line-height:22px;'>⚪ ファール</div>", unsafe_allow_html=True)
                    fc1, fc2 = st.columns(2)
                    with fc1:
                        if st.button("➖", key=f"btn_p_f_sub_{curr_counter}", width="stretch", disabled=(f_cnt <= 0)):
                            st.session_state[f"p_pitch_count_{curr_counter}"] = max(0, p_cnt - 1)
                            st.session_state[f"p_f_count_{curr_counter}"] = max(0, f_cnt - 1)
                            st.rerun()
                    with fc2:
                        if st.button("➕", key=f"btn_p_f_add_{curr_counter}", width="stretch"):
                            st.session_state[f"p_pitch_count_{curr_counter}"] = p_cnt + 1
                            st.session_state[f"p_f_count_{curr_counter}"] = f_cnt + 1
                            if s_cnt < 2:
                                st.session_state[f"p_s_count_{curr_counter}"] = s_cnt + 1
                            st.rerun()

                with b_col4:
                    st.markdown("<div style='font-size:12px; font-weight:bold; text-align:center; color:#374151; height:22px; line-height:22px;'>リセット</div>", unsafe_allow_html=True)
                    if st.button("🔄", key=f"btn_p_reset_bso_{curr_counter}", width="stretch"):
                        st.session_state[f"p_b_count_{curr_counter}"] = 0
                        st.session_state[f"p_s_count_{curr_counter}"] = 0
                        st.session_state[f"p_f_count_{curr_counter}"] = 0
                        st.session_state[f"p_pitch_count_{curr_counter}"] = 0
                        st.rerun()

        # 3. 打順・打者名 & 投球結果選択部
        PA_RESULTS_PITCHING = [
            "凡退(ゴロ)", "凡退(フライ)", "三振", "単打", "二塁打", "三塁打", "本塁打",
            "四球", "死球", "犠打(ゴロ)", "犠打(フライ)", "犠飛", "併殺打", "三重殺", "振り逃げ三振",
            "失策(ゴロ)", "失策(フライ)", "野選", "打撃妨害"
        ]

        active_opp_orders = 9
        opp_display_count = st.session_state.get("opp_batter_count", 9)
        for idx_check in range(opp_display_count - 1, -1, -1):
            if st.session_state.get(f"opp_sn_{idx_check}"):
                active_opp_orders = idx_check + 1
                break

        if not today_pitching_df.empty and "結果" in today_pitching_df.columns:
            valid_opp_pa = today_pitching_df[today_pitching_df["結果"].astype(str).isin(PA_RESULTS_PITCHING)]
            total_opp_pa = len(valid_opp_pa)
        else:
            total_opp_pa = 0

        current_opp_batter_index = (total_opp_pa + st.session_state.get("opp_batter_offset", 0)) % active_opp_orders
        current_opp_order_num = current_opp_batter_index + 1

        raw_opp_batter = st.session_state.get(f"opp_sn_{current_opp_batter_index}", "")
        if raw_opp_batter and str(raw_opp_batter).strip() not in ["None", "nan", "", "未選択", "相手投手"]:
            formatted_opp_batter_name = str(raw_opp_batter).strip()
        else:
            formatted_opp_batter_name = f"選手{current_opp_order_num}"

        q_cols = [4.0, 5.0]
        qc = st.columns(q_cols)

        with qc[0]:
            st.markdown(f"""
            <div style="background-color: #f8f9fa; padding: 0px 12px; border-radius: 8px; border-left: 8px solid #ff4b4b; height: 50px; display: flex; align-items: center; justify-content: flex-start; gap: 10px; box-sizing: border-box;">
                <span style="color: #555; font-weight: bold; white-space: nowrap;">📍 打順</span>
                <span style="color: #111; font-weight: bold; white-space: nowrap;">{current_opp_order_num}番</span>
                <span style="color: #ff4b4b; font-weight: bold; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;">{formatted_opp_batter_name}</span>
            </div>
            """, unsafe_allow_html=True)

        with qc[1]:
            # ⭕ カウンター付きキーから安全に値を取得
            current_res = st.session_state.get(f"pitching_quick_sr_{curr_counter}")
            current_dirs = st.session_state.get(f"pitching_quick_sd_{curr_counter}", [])
            current_ef = st.session_state.get(f"pitching_quick_ef_{curr_counter}")
            current_rbi = st.session_state.get(f"pitching_quick_si_{curr_counter}")
            current_er = st.session_state.get(f"pitching_quick_er_{curr_counter}")
            er_val = current_er if current_er is not None else 0

            res_label = f" 🟢 {current_res}" if current_res else ""
            dir_label = f" ({''.join(current_dirs)})" if current_dirs else ""
            ef_label = f" [E:{current_ef}]" if current_ef else ""
            rbi_label = f" [打点{current_rbi}]" if current_rbi is not None else ""
            run_er_label = f" [自責{er_val}]" if (er_val > 0 or current_res) else ""

            summary_btn_label = f"投球結果{res_label}{dir_label}{ef_label}{rbi_label}{run_er_label} 🔽"

            with st.popover(summary_btn_label, width="stretch"):
                st.markdown("##### ⚾ 投球結果を選択")
                res_options = [
                    "凡退(ゴロ)", "凡退(フライ)", "三振", "単打", "二塁打", "三塁打", "本塁打",
                    "四球", "死球", "犠打(ゴロ)", "犠打(フライ)", "犠飛", "併殺打", "三重殺", "振り逃げ三振",
                    "失策(ゴロ)", "失策(フライ)", "野選", "打撃妨害", "ボーク", "暴投", "捕逸"
                ]
                # ⭕ key に _{curr_counter} を付与
                st.pills("投球結果", res_options, key=f"pitching_quick_sr_{curr_counter}", label_visibility="collapsed")

                st.markdown("---")
                # 📍 打球方向 と エラー野手 を横並び（2列）配置
                c_dir, c_ef = st.columns(2)
                with c_dir:
                    st.markdown("##### ⚾ 打球方向・送球経路（複数可）")
                    dir_options = ["投", "捕", "一", "二", "三", "遊", "左", "中", "右"]
                    st.pills("打球方向", dir_options, selection_mode="multi", key=f"pitching_quick_sd_{curr_counter}", label_visibility="collapsed")

                with c_ef:
                    st.markdown("##### ⚠️ エラー野手（エラー時）")
                    ef_options = ["投", "捕", "一", "二", "三", "遊", "左", "中", "右"]
                    st.pills("エラー野手", ef_options, key=f"pitching_quick_ef_{curr_counter}", label_visibility="collapsed")

                st.markdown("---")
                c_rbi, c_er = st.columns(2)
                with c_rbi:
                    st.markdown("##### ⚾ 打点 (0〜4)")
                    rbi_options = [0, 1, 2, 3, 4]
                    st.pills("打点", rbi_options, key=f"pitching_quick_si_{curr_counter}", label_visibility="collapsed")
                with c_er:
                    st.markdown("##### ⚾ 自責点 (0〜4)")
                    er_options = [0, 1, 2, 3, 4]
                    st.pills("自責点", er_options, key=f"pitching_quick_er_{curr_counter}", label_visibility="collapsed")

                st.markdown("---")
                # ⭕ カウンターを加算して再描画（キー直接操作エラーを防止）
                if st.button("🔄 入力をすべてクリア", width="stretch", key=f"pitching_all_clear_btn_{curr_counter}"):
                    st.session_state["p_clear_counter"] = curr_counter + 1
                    st.session_state["p_persistent_runners"] = {"1b": None, "2b": None, "3b": None}
                    st.rerun()

        st.divider()

        # 4. 🏃 走者状況
        st.markdown("##### 🏃 走者状況")

        runner_options = ["なし"] + opp_player_options
        p_runners = st.session_state.get("p_persistent_runners", {"1b": None, "2b": None, "3b": None})

        for p_val in p_runners.values():
            if p_val and p_val not in runner_options and p_val not in ["なし", "None", "nan", ""]:
                runner_options.append(p_val)

        for b_key in ["1b", "2b", "3b"]:
            sel_key = f"p_runner_{b_key}_{curr_counter}"
            if sel_key not in st.session_state:
                val = p_runners.get(b_key)
                st.session_state[sel_key] = val if (val and val in runner_options) else "なし"

        r1_res_options = ["進塁1", "進塁2", "得点", "走塁死", "盗塁", "盗塁死", "牽制死", "併殺死", "残塁"]
        r2_res_options = ["進塁1", "進塁2", "得点", "走塁死", "盗塁", "盗塁死", "牽制死", "併殺死", "残塁"]
        r3_res_options = ["得点", "走塁死", "盗塁", "盗塁死", "牽制死", "併殺死", "残塁"]
        out_fielder_options = ["投", "捕", "一", "二", "三", "遊", "左", "中", "右"]

        r_cols = st.columns(3)

        # 3塁走者
        with r_cols[0]:
            st.markdown("<div style='text-align:center; font-weight:bold; background:#e0ebff; padding:2px; border-radius:4px;'>3塁</div>", unsafe_allow_html=True)
            
            r3_val = st.session_state.get(f"p_runner_3b_{curr_counter}", "なし")
            r3_label = f"🟢 {r3_val} 🔽" if r3_val and r3_val != "なし" else "走者選択 🔽"
            with st.popover(r3_label, width="stretch"):
                st.markdown("##### 3塁走者を選択")
                st.pills("3塁走者", runner_options, key=f"p_runner_3b_{curr_counter}", label_visibility="collapsed")
                
            r3_res = st.session_state.get(f"p_runner_3b_res_{curr_counter}")
            r3_f = st.session_state.get(f"p_runner_3b_fielder_{curr_counter}")
            r3_reason = st.session_state.get(f"p_runner_3b_reason_{curr_counter}")
            
            if r3_res in ["走塁死", "盗塁死", "牽制死", "併殺死"] and r3_f:
                r3_btn = f"🟢 {r3_res}({r3_f}) 🔽"
            elif r3_res in ["進塁1", "進塁2", "得点", "進塁"] and r3_reason:
                r3_btn = f"🟢 {r3_res}({r3_reason}) 🔽"
            elif r3_res:
                r3_btn = f"🟢 {r3_res} 🔽"
            else:
                r3_btn = "走塁結果 🔽"
            
            with st.popover(r3_btn, width="stretch"):
                st.markdown("##### 3塁 走塁結果を選択")
                cur_r3_res = st.pills("3塁結果ピル", r3_res_options, key=f"p_runner_3b_res_{curr_counter}", label_visibility="collapsed")
                if cur_r3_res in ["走塁死", "盗塁死", "牽制死", "併殺死"]:
                    st.markdown("---")
                    st.markdown("##### 🎯 処理野手（補殺）を選択")
                    st.pills("3塁処理野手ピル", out_fielder_options, key=f"p_runner_3b_fielder_{curr_counter}", label_visibility="collapsed")
                elif cur_r3_res in ["進塁1", "進塁2", "得点", "進塁"]:
                    st.markdown("---")
                    st.markdown("##### ⚾ 理由（任意）を選択")
                    cur_r3_reason = st.pills("3塁理由ピル", ["暴投", "捕逸", "悪送球", "落球"], key=f"p_runner_3b_reason_{curr_counter}", label_visibility="collapsed")
                    
                    if cur_r3_reason in ["悪送球", "落球"]:
                        st.markdown("---")
                        st.markdown(f"##### 🎯 対象野手（{cur_r3_reason}）を選択")
                        st.pills("3塁処理野手ピル", out_fielder_options, key=f"p_runner_3b_fielder_{curr_counter}", label_visibility="collapsed")

        # 2塁走者
        with r_cols[1]:
            st.markdown("<div style='text-align:center; font-weight:bold; background:#e0ebff; padding:2px; border-radius:4px;'>2塁</div>", unsafe_allow_html=True)

            r2_val = st.session_state.get(f"p_runner_2b_{curr_counter}", "なし")
            r2_label = f"🟢 {r2_val} 🔽" if r2_val and r2_val != "なし" else "走者選択 🔽"
            with st.popover(r2_label, width="stretch"):
                st.markdown("##### 2塁走者を選択")
                st.pills("2塁走者", runner_options, key=f"p_runner_2b_{curr_counter}", label_visibility="collapsed")

            r2_res = st.session_state.get(f"p_runner_2b_res_{curr_counter}")
            r2_f = st.session_state.get(f"p_runner_2b_fielder_{curr_counter}")
            r2_reason = st.session_state.get(f"p_runner_2b_reason_{curr_counter}")

            if r2_res in ["走塁死", "盗塁死", "牽制死", "併殺死"] and r2_f:
                r2_btn = f"🟢 {r2_res}({r2_f}) 🔽"
            elif r2_res in ["進塁1", "進塁2", "得点", "進塁"] and r2_reason:
                r2_btn = f"🟢 {r2_res}({r2_reason}) 🔽"
            elif r2_res:
                r2_btn = f"🟢 {r2_res} 🔽"
            else:
                r2_btn = "走塁結果 🔽"

            with st.popover(r2_btn, width="stretch"):
                st.markdown("##### 2塁 走塁結果を選択")
                cur_r2_res = st.pills("2塁結果ピル", r2_res_options, key=f"p_runner_2b_res_{curr_counter}", label_visibility="collapsed")
                if cur_r2_res in ["走塁死", "盗塁死", "牽制死", "併殺死"]:
                    st.markdown("---")
                    st.markdown("##### 🎯 処理野手（補殺）を選択")
                    st.pills("2塁処理野手ピル", out_fielder_options, key=f"p_runner_2b_fielder_{curr_counter}", label_visibility="collapsed")
                elif cur_r2_res in ["進塁1", "進塁2", "得点", "進塁"]:
                    st.markdown("---")
                    st.markdown("##### ⚾ 理由（任意）を選択")
                    cur_r2_reason = st.pills("2塁理由ピル", ["暴投", "捕逸", "悪送球", "落球"], key=f"p_runner_2b_reason_{curr_counter}", label_visibility="collapsed")
                    
                    if cur_r2_reason in ["悪送球", "落球"]:
                        st.markdown("---")
                        st.markdown(f"##### 🎯 対象野手（{cur_r2_reason}）を選択")
                        st.pills("2塁処理野手ピル", out_fielder_options, key=f"p_runner_2b_fielder_{curr_counter}", label_visibility="collapsed")

        # 1塁走者
        with r_cols[2]:
            st.markdown("<div style='text-align:center; font-weight:bold; background:#e0ebff; padding:2px; border-radius:4px;'>1塁</div>", unsafe_allow_html=True)

            r1_val = st.session_state.get(f"p_runner_1b_{curr_counter}", "なし")
            r1_label = f"🟢 {r1_val} 🔽" if r1_val and r1_val != "なし" else "走者選択 🔽"
            with st.popover(r1_label, width="stretch"):
                st.markdown("##### 1塁走者を選択")
                st.pills("1塁走者", runner_options, key=f"p_runner_1b_{curr_counter}", label_visibility="collapsed")

            r1_res = st.session_state.get(f"p_runner_1b_res_{curr_counter}")
            r1_f = st.session_state.get(f"p_runner_1b_fielder_{curr_counter}")
            r1_reason = st.session_state.get(f"p_runner_1b_reason_{curr_counter}")

            if r1_res in ["走塁死", "盗塁死", "牽制死", "併殺死"] and r1_f:
                r1_btn = f"🟢 {r1_res}({r1_f}) 🔽"
            elif r1_res in ["進塁1", "進塁2", "得点", "進塁"] and r1_reason:
                r1_btn = f"🟢 {r1_res}({r1_reason}) 🔽"
            elif r1_res:
                r1_btn = f"🟢 {r1_res} 🔽"
            else:
                r1_btn = "走塁結果 🔽"

            with st.popover(r1_btn, width="stretch"):
                st.markdown("##### 1塁 走塁結果を選択")
                cur_r1_res = st.pills("1塁結果ピル", r1_res_options, key=f"p_runner_1b_res_{curr_counter}", label_visibility="collapsed")
                if cur_r1_res in ["走塁死", "盗塁死", "牽制死", "併殺死"]:
                    st.markdown("---")
                    st.markdown("##### 🎯 処理野手（補殺）を選択")
                    st.pills("1塁処理野手ピル", out_fielder_options, key=f"p_runner_1b_fielder_{curr_counter}", label_visibility="collapsed")
                elif cur_r1_res in ["進塁1", "進塁2", "得点", "進塁"]:
                    st.markdown("---")
                    st.markdown("##### ⚾ 理由（任意）を選択")
                    cur_r1_reason = st.pills("1塁理由ピル", ["暴投", "捕逸", "悪送球", "落球"], key=f"p_runner_1b_reason_{curr_counter}", label_visibility="collapsed")
                    
                    if cur_r1_reason in ["悪送球", "落球"]:
                        st.markdown("---")
                        st.markdown(f"##### 🎯 対象野手（{cur_r1_reason}）を選択")
                        st.pills("1塁処理野手ピル", out_fielder_options, key=f"p_runner_1b_fielder_{curr_counter}", label_visibility="collapsed")

        st.divider()

        # 5. 相手打順・守備選択リスト
        fetched_order_applied_key = f"applied_opp_order_{selected_date_str}_{opp_team}"
        if "fetched_opp_order" in st.session_state and not st.session_state.get(fetched_order_applied_key):
            df_opp_o = st.session_state["fetched_opp_order"]
            if isinstance(df_opp_o, pd.DataFrame) and not df_opp_o.empty:
                starters_from_order = []
                bench_from_order = []

                for _, row in df_opp_o.iterrows():
                    order_str = str(row.get("打順", "")).strip()
                    pos_str = str(row.get("守備位置", row.get("位置", "未選択"))).strip()
                    name_str = str(row.get("打者名", row.get("選手名", ""))).strip()

                    if name_str and name_str not in ["nan", "None", "", "選手"]:
                        if order_str == "控え" or pos_str == "控え":
                            if name_str not in bench_from_order:
                                bench_from_order.append(name_str)
                        else:
                            starters_from_order.append({"name": name_str, "pos": pos_str})

                for idx, s in enumerate(starters_from_order):
                    sn_k = f"opp_sn_{idx}"
                    sp_k = f"opp_sp_{idx}"
                    cur_pos = s["pos"] if s["pos"] in pos_options else "未選択"
                    cur_name = s["name"]

                    st.session_state[sp_k] = cur_pos
                    st.session_state[sn_k] = cur_name

                if bench_from_order:
                    st.session_state["persistent_opp_bench"] = bench_from_order
                    st.session_state["opp_bench_selection_widget"] = bench_from_order
                
                st.session_state[fetched_order_applied_key] = True

        RES_SHORT_MAP = {
            "本塁打": "本", "三塁打": "三", "二塁打": "二", "単打": "安", "三振": "振",
            "凡退(ゴロ)": "ゴ", "凡退(フライ)": "飛", "四球": "球", "死球": "死", "犠打(ゴロ)": "犠",
            "犠打(フライ)": "犠", "犠飛": "犠飛", "失策(ゴロ)": "失", "失策(フライ)": "失",
            "野選": "野", "併殺打": "併", "三重殺": "三殺", "振り逃げ三振": "逃", "打撃妨害": "妨",
        }

        opp_history_dict = {}
        opp_count = st.session_state.get("opp_batter_count", 9)
        curr_opp_idx = current_opp_order_num

        if not today_pitching_df.empty:
            non_at_bat_events = ["スタメン", "スタ", "スタメン登録", "守備変更", "交代", "ベンチ", "試合前", "まとめ入力", "", "nan", "None"]
            
            detail_df = today_pitching_df[
                ~today_pitching_df["イニング"].astype(str).isin(["試合終了", "まとめ入力", "", "nan"]) &
                ~today_pitching_df["結果"].astype(str).str.strip().isin(non_at_bat_events)
            ].copy()

            for b_num in range(1, opp_count + 1):
                if "打順" in detail_df.columns:
                    rows = detail_df[pd.to_numeric(detail_df["打順"], errors="coerce") == b_num]
                elif "種別" in detail_df.columns:
                    rows = detail_df[detail_df["種別"] == f"詳細:{b_num}番打者"]
                else:
                    rows = pd.DataFrame()

                if rows.empty:
                    continue

                history_html = []
                count = 0
                stolen_base_count = 0
                total_runs = 0

                for _, row in rows.iterrows():
                    res = str(row.get("結果", "")).strip()
                    
                    if res in non_at_bat_events or "スタ" in res:
                        continue
                    
                    if res in ["本塁打", "得点"]:
                        total_runs += 1

                    if res in ["盗塁", "盗塁成功"]:
                        stolen_base_count += 1
                        continue
                    elif res in ["盗塁死", "走塁死", "牽制死", "走塁記録", "進塁1", "進塁2", "進塁", "得点"]:
                        continue

                    count += 1
                    res_short = RES_SHORT_MAP.get(res, res[:2] if len(res) >= 2 else res)

                    raw_dir = str(row.get("打球方向", ""))
                    p_dir = raw_dir if raw_dir not in ["---", "nan", "None", "ー", ""] else ""

                    disp_text = f"{p_dir}{res_short}"

                    color_style = ""
                    is_hit = res in ["単打", "二塁打", "三塁打", "本塁打"]

                    if is_hit or res == "本塁打":
                        color_style = "color: red;" if res == "本塁打" else "color: blue;"

                    history_html.append(f"<span style='{color_style}'>{count}({disp_text})</span>")

                if stolen_base_count > 0:
                    history_html.append(f"<span style='color: #800080;'>盗{stolen_base_count}</span>")

                if total_runs > 0:
                    history_html.append(f"<span style='color: green;'>得{total_runs}</span>")

                opp_history_dict[b_num] = " ".join(history_html)

        for i in range(opp_count):
            order_num = i + 1
            pos_key = f"opp_sp_{i}"
            name_key = f"opp_sn_{i}"

            if pos_key not in st.session_state or st.session_state[pos_key] not in pos_options:
                st.session_state[pos_key] = "未選択"
            cur_pos = st.session_state[pos_key]

            if name_key not in st.session_state or not st.session_state[name_key] or st.session_state[name_key] == "相手投手":
                if i < len(opp_player_options):
                    st.session_state[name_key] = opp_player_options[i]
                else:
                    default_name = f"選手{order_num}"
                    st.session_state[name_key] = default_name

            cur_name = st.session_state[name_key]

            if cur_name and cur_name not in opp_player_options:
                opp_player_options.append(cur_name)

            is_current = (order_num == curr_opp_idx)

            with st.container(border=True):
                c_row = st.columns([0.8, 2.5, 3.5, 5.2])

                with c_row[0]:
                    prefix = "📍 " if is_current else ""
                    st.markdown(
                        f"<div style='text-align:center; font-size:16px; font-weight:bold; padding-top:10px;"
                        f" color:{'#22c55e' if is_current else '#333'};'>{prefix}{order_num}</div>",
                        unsafe_allow_html=True,
                    )

                with c_row[1]:
                    pos_btn_label = f"🟢 {cur_pos} 🔽" if cur_pos != "未選択" else "未選択 🔽"
                    with st.popover(pos_btn_label, width="stretch"):
                        st.markdown(f"##### {order_num}番 守備位置を選択")
                        st.pills(
                            f"相手守備_{i}",
                            pos_options,
                            key=pos_key,
                            label_visibility="collapsed",
                        )

                with c_row[2]:
                    name_btn_label = f"🟢 {cur_name} 🔽"
                    with st.popover(name_btn_label, width="stretch"):
                        st.markdown(f"##### {order_num}番 選手を選択")
                        st.pills(
                            f"相手選手_{i}",
                            opp_player_options,
                            key=name_key,
                            label_visibility="collapsed",
                        )

                with c_row[3]:
                    history_text = opp_history_dict.get(order_num, "")
                    st.markdown(
                        f"<div style='font-size:15px; line-height:1.4; padding-top:6px; color:#444; overflow-x:auto; white-space:nowrap;'>{history_text}</div>",
                        unsafe_allow_html=True,
                    )

        dh_player_options = list(dict.fromkeys(["未選択"] + opp_player_options))
        dh_p_key = "opp_sn_dh_pitcher"

        saved_dh_p = st.session_state.get(dh_p_key)
        if saved_dh_p and str(saved_dh_p).strip() not in ["nan", "None", "", "相手投手", "未選択"] and saved_dh_p not in dh_player_options:
            dh_player_options.append(saved_dh_p)

        default_dh_p = "未選択"
        for i in range(20):
            if st.session_state.get(f"opp_sp_{i}") in ["投", "投手", "P"]:
                p_n = st.session_state.get(f"opp_sn_{i}")
                if p_n and p_n in dh_player_options:
                    default_dh_p = p_n
                    break

        if dh_p_key not in st.session_state or st.session_state[dh_p_key] not in dh_player_options or st.session_state[dh_p_key] == "相手投手":
            st.session_state[dh_p_key] = default_dh_p

        cur_opp_dh_p = st.session_state[dh_p_key]

        with st.container(border=True):
            c_dh_row = st.columns([0.8, 2.5, 3.5, 5.2])
            with c_dh_row[0]:
                st.markdown("<div style='text-align:center; font-size:16px; font-weight:bold; padding-top:10px;'>投</div>", unsafe_allow_html=True)
            with c_dh_row[1]:
                st.markdown("<div style='text-align:center; font-size:14px; font-weight:bold; padding-top:10px; color:#4f46e5;'>🟢 投 (DH時)</div>", unsafe_allow_html=True)
            with c_dh_row[2]:
                name_btn_label = f"🟢 {cur_opp_dh_p} 🔽" if cur_opp_dh_p != "未選択" else "投手 (DH時) 選択 🔽"
                with st.popover(name_btn_label, width="stretch"):
                    st.markdown("##### ⚾ 相手投手を選択")
                    st.pills(
                        "相手DH投手ピル",
                        dh_player_options,
                        key=dh_p_key,
                        label_visibility="collapsed",
                    )
            with c_dh_row[3]:
                st.markdown("<div style='font-size:13px; color:#6b7280; padding-top:10px;'>※ DH制で打順に入らない相手投手を設定</div>", unsafe_allow_html=True)

        # 6. 「スコア登録実行」ボタンが押された時のバリデーション＆データ保存処理
        if submit_detail:
            st.session_state["pitching_error_msg"] = None
            sub_validation_error = None
            opp_rows_to_add = []

            final_ground = ground_name or st.session_state.get("ground_name", "")
            final_opp = opp_team or st.session_state.get("opp_team", "")
            final_match_type = match_type or st.session_state.get("match_type", "")

            if not today_pitching_df.empty:
                if not final_ground and "グラウンド" in today_pitching_df.columns:
                    valid_g = today_pitching_df["グラウンド"].dropna().astype(str).str.strip()
                    valid_g = valid_g[~valid_g.isin(["", "nan", "None"])]
                    if not valid_g.empty:
                        final_ground = valid_g.iloc[-1]
                if not final_opp and "対戦相手" in today_pitching_df.columns:
                    valid_o = today_pitching_df["対戦相手"].dropna().astype(str).str.strip()
                    valid_o = valid_o[~valid_o.isin(["", "nan", "None"])]
                    if not valid_o.empty:
                        final_opp = valid_o.iloc[-1]
                if not final_match_type and "試合種別" in today_pitching_df.columns:
                    valid_m = today_pitching_df["試合種別"].dropna().astype(str).str.strip()
                    valid_m = valid_m[~valid_m.isin(["", "nan", "None"])]
                    if not valid_m.empty:
                        final_match_type = valid_m.iloc[-1]

            # --------------------------------------------------
            # ★ 登録投手名（自チーム登板投手）の検索・特定ロジック
            # --------------------------------------------------
            POS_ALIASES = {
                "投": ["投", "投手", "P", "1"],
                "捕": ["捕", "捕手", "C", "2"],
                "一": ["一", "一塁", "一塁手", "ファースト", "1B", "3"],
                "二": ["二", "二塁", "二塁手", "セカンド", "2B", "4"],
                "三": ["三", "三塁", "三塁手", "サード", "3B", "5"],
                "遊": ["遊", "遊撃", "遊撃手", "ショート", "SS", "6"],
                "左": ["左", "左翼", "左翼手", "レフト", "LF", "7"],
                "中": ["中", "中堅", "中堅手", "センター", "CF", "8"],
                "右": ["右", "右翼", "右翼手", "ライト", "RF", "9"],
                "指": ["指", "DH", "指名打者", "10"],
                "打": ["打", "代打", "PH"],
                "走": ["走", "代走", "PR"],
            }

            def is_same_pos(p1, p2):
                s1, s2 = str(p1).strip(), str(p2).strip()
                if not s1 or not s2:
                    return False
                if s1 == s2:
                    return True
                for aliases in POS_ALIASES.values():
                    if s1 in aliases and s2 in aliases:
                        return True
                return False

            invalid_player_names = {"nan", "None", "", "－", "ー", "未選択", "なし", "不明"}

            def get_player_by_position(target_pos):
                if not target_pos:
                    return ""

                for dict_key in ["shared_lineup", "lineup_states", "saved_lineup"]:
                    data = st.session_state.get(dict_key, {})
                    if isinstance(data, dict):
                        for v in data.values():
                            if isinstance(v, dict):
                                p_pos = v.get("pos", "")
                                p_name = v.get("name", "")
                                if p_pos and p_name and is_same_pos(p_pos, target_pos):
                                    clean_n = clean_player_name(p_name)
                                    if clean_n not in invalid_player_names:
                                        return clean_n
                        for i in range(20):
                            p_pos = data.get(f"pos_{i}", "")
                            p_name = data.get(f"name_{i}", "")
                            if p_pos and p_name and is_same_pos(p_pos, target_pos):
                                clean_n = clean_player_name(p_name)
                                if clean_n not in invalid_player_names:
                                    return clean_n

                display_count = st.session_state.get("display_order_count", 20)
                for i in range(display_count):
                    p_pos = st.session_state.get(f"sp{i}", "")
                    p_name = st.session_state.get(f"sn{i}", "")
                    if p_pos and p_name and is_same_pos(p_pos, target_pos):
                        clean_n = clean_player_name(p_name)
                        if clean_n not in invalid_player_names:
                            return clean_n

                if not today_batting_df.empty:
                    b_col_p = "打者名" if "打者名" in today_batting_df.columns else "選手名"
                    for col in ["守備位置", "位置"]:
                        if col in today_batting_df.columns and b_col_p in today_batting_df.columns:
                            matched = today_batting_df[
                                today_batting_df[col].astype(str).apply(lambda x: is_same_pos(x, target_pos))
                            ]
                            if not matched.empty:
                                for name_val in reversed(matched[b_col_p].dropna().tolist()):
                                    clean_n = clean_player_name(name_val)
                                    if clean_n not in invalid_player_names:
                                        return clean_n

                if is_same_pos(target_pos, "投"):
                    dh_p = st.session_state.get("sn_dh_pitcher", "")
                    if dh_p:
                        clean_n = clean_player_name(dh_p)
                        if clean_n not in invalid_player_names:
                            return clean_n

                return ""

            def_pitcher = get_player_by_position("投")
            if not def_pitcher:
                fallback_p = clean_player_name(st.session_state.get("shared_starting_pitcher", ""))
                def_pitcher = "" if fallback_p in invalid_player_names else fallback_p

            matched_p = next(
                (p for p in ALL_PLAYERS if clean_player_name(p) == def_pitcher.strip() or p == def_pitcher),
                None,
            )
            input_name = matched_p if matched_p else (def_pitcher if def_pitcher else "不明")
            target_pitcher_name = clean_player_name(input_name)

            # --------------------------------------------------
            # ★ スタメン未登録時のデータ自動追加処理
            # --------------------------------------------------
            has_starter_records = False
            if not today_pitching_df.empty and "イニング" in today_pitching_df.columns and "結果" in today_pitching_df.columns:
                starter_check = today_pitching_df[
                    (today_pitching_df["イニング"].astype(str) == "試合前") &
                    (today_pitching_df["結果"].astype(str) == "スタメン")
                ]
                if not starter_check.empty:
                    has_starter_records = True

            pending_opp_lineup_updates = {}
            pending_opp_dh_pitcher_update = None

            if not has_starter_records:
                opp_cnt = st.session_state.get("opp_batter_count", 9)
                for idx_s in range(opp_cnt):
                    o_num = idx_s + 1
                    s_pos = st.session_state.get(f"opp_sp_{idx_s}", "未選択")
                    s_name = st.session_state.get(f"opp_sn_{idx_s}", f"選手{o_num}")
                    
                    if s_name and s_name not in ["nan", "None", "", "未選択", "相手投手"]:
                        rec_st = {
                            "日付": selected_date_str,
                            "グラウンド": final_ground,
                            "対戦相手": final_opp,
                            "試合種別": final_match_type,
                            "イニング": "試合前",
                            "投手名": target_pitcher_name if target_pitcher_name else "不明",
                            "打順": o_num,
                            "打者名": s_name,
                            "守備位置": s_pos,
                            "打球方向": "ー",
                            "処理野手": "ー",
                            "エラー野手": "ー",
                            "結果": "スタメン",
                            "打点": 0,
                            "自責点": 0,
                            "勝敗": "ー",
                            "球数": 0,
                            "ストライク": 0,
                            "ファールボール": 0,
                            "ボール": 0,
                            "ランナー状況": "ー"
                        }
                        opp_rows_to_add.append(rec_st)
                        pending_opp_lineup_updates[idx_s] = {"name": clean_player_name(s_name), "pos": s_pos}

                # 打順内に投手がいない場合のみDH投手もスタメン登録
                has_pitcher_in_order = any(
                    st.session_state.get(f"opp_sp_{i}") in ["投", "投手", "P"] for i in range(opp_cnt)
                )
                opp_dh_p_val = st.session_state.get("opp_sn_dh_pitcher", "未選択")
                if not has_pitcher_in_order and opp_dh_p_val and opp_dh_p_val not in ["nan", "None", "", "未選択", "相手投手"]:
                    clean_dh = clean_player_name(opp_dh_p_val)
                    opp_rows_to_add.append({
                        "日付": selected_date_str,
                        "グラウンド": final_ground,
                        "対戦相手": final_opp,
                        "試合種別": final_match_type,
                        "イニング": "試合前",
                        "投手名": target_pitcher_name if target_pitcher_name else "不明",
                        "打順": "",
                        "打者名": clean_dh,
                        "守備位置": "投",
                        "打球方向": "ー",
                        "処理野手": "ー",
                        "エラー野手": "ー",
                        "結果": "スタメン",
                        "打点": 0,
                        "自責点": 0,
                        "勝敗": "ー",
                        "球数": 0,
                        "ストライク": 0,
                        "ファールボール": 0,
                        "ボール": 0,
                        "ランナー状況": "ー"
                    })
                    pending_opp_dh_pitcher_update = clean_dh
            else:
                opp_cnt = st.session_state.get("opp_batter_count", 9)
                for idx_s in range(opp_cnt):
                    o_num = idx_s + 1
                    cur_pos = st.session_state.get(f"opp_sp_{idx_s}", "未選択")
                    cur_name = clean_player_name(st.session_state.get(f"opp_sn_{idx_s}", ""))
                    if not cur_name or cur_name in ["未選択", "相手投手"]:
                        continue

                    prev_state = st.session_state.get("opp_lineup_states", {}).get(idx_s, {})
                    prev_name = prev_state.get("name", "")
                    prev_pos = prev_state.get("pos", "")

                    if prev_name and prev_name != cur_name:
                        opp_rows_to_add.append({
                            "日付": selected_date_str,
                            "グラウンド": final_ground,
                            "対戦相手": final_opp,
                            "試合種別": final_match_type,
                            "イニング": current_inn,
                            "投手名": target_pitcher_name if target_pitcher_name else "不明",
                            "打順": o_num,
                            "打者名": cur_name,
                            "守備位置": cur_pos,
                            "打球方向": "ー",
                            "処理野手": "ー",
                            "エラー野手": "ー",
                            "結果": "交代",
                            "打点": 0,
                            "自責点": 0,
                            "勝敗": "ー",
                            "球数": 0,
                            "ストライク": 0,
                            "ファールボール": 0,
                            "ボール": 0,
                            "ランナー状況": "ー"
                        })
                        next_pos = prev_pos if cur_pos in ["打", "走"] and prev_pos else cur_pos
                        pending_opp_lineup_updates[idx_s] = {"name": cur_name, "pos": next_pos}
                    elif prev_name == cur_name and prev_pos and prev_pos != cur_pos:
                        opp_rows_to_add.append({
                            "日付": selected_date_str,
                            "グラウンド": final_ground,
                            "対戦相手": final_opp,
                            "試合種別": final_match_type,
                            "イニング": current_inn,
                            "投手名": target_pitcher_name if target_pitcher_name else "不明",
                            "打順": o_num,
                            "打者名": cur_name,
                            "守備位置": cur_pos,
                            "打球方向": "ー",
                            "処理野手": "ー",
                            "エラー野手": "ー",
                            "結果": "守備変更",
                            "打点": 0,
                            "自責点": 0,
                            "勝敗": "ー",
                            "球数": 0,
                            "ストライク": 0,
                            "ファールボール": 0,
                            "ボール": 0,
                            "ランナー状況": "ー"
                        })
                        pending_opp_lineup_updates[idx_s] = {"name": cur_name, "pos": cur_pos}

                opp_dh_p_val = st.session_state.get("opp_sn_dh_pitcher", "未選択")
                if opp_dh_p_val and opp_dh_p_val not in ["nan", "None", "", "未選択", "相手投手"]:
                    clean_opp_dh_p = clean_player_name(opp_dh_p_val)
                    prev_opp_dh_p = st.session_state.get("opp_dh_pitcher_name_state", "")
                    if prev_opp_dh_p and prev_opp_dh_p != clean_opp_dh_p:
                        opp_rows_to_add.append({
                            "日付": selected_date_str,
                            "グラウンド": final_ground,
                            "対戦相手": final_opp,
                            "試合種別": final_match_type,
                            "イニング": current_inn,
                            "投手名": target_pitcher_name if target_pitcher_name else "不明",
                            "打順": "",
                            "打者名": clean_opp_dh_p,
                            "守備位置": "投",
                            "打球方向": "ー",
                            "処理野手": "ー",
                            "エラー野手": "ー",
                            "結果": "交代",
                            "打点": 0,
                            "自責点": 0,
                            "勝敗": "ー",
                            "球数": 0,
                            "ストライク": 0,
                            "ファールボール": 0,
                            "ボール": 0,
                            "ランナー状況": "ー"
                        })
                        pending_opp_dh_pitcher_update = clean_opp_dh_p

            # 相手チームの交代・守備変更の表裏バリデーション
            is_opp_attack = current_inn.endswith(p_inning_suffix)
            for row in opp_rows_to_add:
                res_type = row.get("結果")
                c_pos = row.get("守備位置")
                if res_type in ["交代", "守備変更"]:
                    if is_opp_attack:
                        if res_type == "守備変更" or (res_type == "交代" and c_pos not in ["打", "走"]):
                            sub_validation_error = "⚠️ 相手チームの攻撃回のため、「守備交代・守備位置変更」を登録することはできません（代打・代走のみ設定可能）。"
                            break
                    else:
                        if c_pos in ["打", "走"]:
                            sub_validation_error = "⚠️ 相手チームの守備回のため、「代打・代走」を登録することはできません。"
                            break

            require_dir_results = [
                "凡退(ゴロ)", "凡退(フライ)", "単打", "二塁打", "三塁打", "本塁打",
                "犠打(ゴロ)", "犠打(フライ)", "犠飛", "失策(ゴロ)", "失策(フライ)",
                "野選", "併殺打", "三重殺"
            ]

            must_advance_results = [
                "単打", "二塁打", "三塁打", 
                "失策(ゴロ)", "失策(フライ)", "野選", "打撃妨害", "振り逃げ三振"
            ]

            POS_ALIASES = {
                "投": ["投", "投手", "P", "1"],
                "捕": ["捕", "捕手", "C", "2"],
                "一": ["一", "一塁", "一塁手", "ファースト", "1B", "3"],
                "二": ["二", "二塁", "二塁手", "セカンド", "2B", "4"],
                "三": ["三", "三塁", "三塁手", "サード", "3B", "5"],
                "遊": ["遊", "遊撃", "遊撃手", "ショート", "SS", "6"],
                "左": ["左", "左翼", "左翼手", "レフト", "LF", "7"],
                "中": ["中", "中堅", "中堅手", "センター", "CF", "8"],
                "右": ["右", "右翼", "右翼手", "ライト", "RF", "9"],
                "指": ["指", "DH", "指名打者", "10"],
                "打": ["打", "代打", "PH"],
                "走": ["走", "代走", "PR"],
            }

            def is_same_pos(p1, p2):
                s1, s2 = str(p1).strip(), str(p2).strip()
                if not s1 or not s2:
                    return False
                if s1 == s2:
                    return True
                for aliases in POS_ALIASES.values():
                    if s1 in aliases and s2 in aliases:
                        return True
                return False

            def get_player_by_position(target_pos):
                if not target_pos:
                    return ""

                for dict_key in ["shared_lineup", "lineup_states", "saved_lineup"]:
                    data = st.session_state.get(dict_key, {})
                    if isinstance(data, dict):
                        for v in data.values():
                            if isinstance(v, dict):
                                p_pos = v.get("pos", "")
                                p_name = v.get("name", "")
                                if p_pos and p_name and is_same_pos(p_pos, target_pos):
                                    clean_n = clean_player_name(p_name)
                                    if clean_n and clean_n not in ["nan", "None", "", "－"]:
                                        return clean_n
                        for i in range(20):
                            p_pos = data.get(f"pos_{i}", "")
                            p_name = data.get(f"name_{i}", "")
                            if p_pos and p_name and is_same_pos(p_pos, target_pos):
                                clean_n = clean_player_name(p_name)
                                if clean_n and clean_n not in ["nan", "None", "", "－"]:
                                    return clean_n

                display_count = st.session_state.get("display_order_count", 20)
                for i in range(display_count):
                    p_pos = st.session_state.get(f"sp{i}", "")
                    p_name = st.session_state.get(f"sn{i}", "")
                    if p_pos and p_name and is_same_pos(p_pos, target_pos):
                        clean_n = clean_player_name(p_name)
                        if clean_n and clean_n not in ["nan", "None", "", "－"]:
                            return clean_n

                if not today_batting_df.empty:
                    b_col_p = "打者名" if "打者名" in today_batting_df.columns else "選手名"
                    for col in ["守備位置", "位置"]:
                        if col in today_batting_df.columns and b_col_p in today_batting_df.columns:
                            matched = today_batting_df[
                                today_batting_df[col].astype(str).apply(lambda x: is_same_pos(x, target_pos))
                            ]
                            if not matched.empty:
                                for name_val in reversed(matched[b_col_p].dropna().tolist()):
                                    clean_n = clean_player_name(name_val)
                                    if clean_n and clean_n not in ["nan", "None", "", "－"]:
                                        return clean_n

                if is_same_pos(target_pos, "投"):
                    dh_p = st.session_state.get("sn_dh_pitcher", "")
                    if dh_p:
                        clean_n = clean_player_name(dh_p)
                        if clean_n and clean_n not in ["nan", "None", "", "－"]:
                            return clean_n

                return ""

            def_pitcher = get_player_by_position("投")
            if not def_pitcher:
                def_pitcher = str(st.session_state.get("shared_starting_pitcher", ""))

            matched_p = next(
                (p for p in ALL_PLAYERS if clean_player_name(p) == def_pitcher.strip() or p == def_pitcher),
                None,
            )
            input_name = matched_p if matched_p else (def_pitcher if def_pitcher else "不明")

            def_catcher = get_player_by_position("捕")
            matched_c = next(
                (p for p in ALL_PLAYERS if clean_player_name(p) == def_catcher.strip() or p == def_catcher),
                None,
            )
            target_catcher_disp = matched_c if matched_c else (def_catcher if def_catcher else "不明")

            # ⭕ カウンター付きキーから安全に値を取得
            p_res = st.session_state.get(f"pitching_quick_sr_{curr_counter}")
            target_fielder_pos_list = st.session_state.get(f"pitching_quick_sd_{curr_counter}", [])
            p_ef = st.session_state.get(f"pitching_quick_ef_{curr_counter}", "") or ""
            current_rbi = st.session_state.get(f"pitching_quick_si_{curr_counter}")
            current_er = st.session_state.get(f"pitching_quick_er_{curr_counter}")

            def get_clean_runner(val):
                """走者名から背番号やカッコ表記を取り除き、純粋な氏名のみを取得"""
                if not val or str(val).strip() in ["なし", "None", "nan", ""]:
                    return None
                return str(val).split(" (")[0].strip()

            cur_1b_runner_name = get_clean_runner(st.session_state.get(f"p_runner_1b_{curr_counter}"))
            cur_2b_runner_name = get_clean_runner(st.session_state.get(f"p_runner_2b_{curr_counter}"))
            cur_3b_runner_name = get_clean_runner(st.session_state.get(f"p_runner_3b_{curr_counter}"))

            cur_1b = cur_1b_runner_name is not None
            cur_2b = cur_2b_runner_name is not None
            cur_3b = cur_3b_runner_name is not None

            res_1b = st.session_state.get(f"p_runner_1b_res_{curr_counter}")
            res_2b = st.session_state.get(f"p_runner_2b_res_{curr_counter}")
            res_3b = st.session_state.get(f"p_runner_3b_res_{curr_counter}")

            if p_res == "本塁打":
                if cur_1b and not res_1b: res_1b = "得点"
                if cur_2b and not res_2b: res_2b = "得点"
                if cur_3b and not res_3b: res_3b = "得点"

            r3_res_val = res_3b
            r1_is_run = (res_1b == "得点")
            r2_is_run = (res_2b == "得点")
            r3_is_run = (r3_res_val == "得点" or r3_res_val == "盗塁")
            p_run = (1 if r1_is_run else 0) + (1 if r2_is_run else 0) + (1 if r3_is_run else 0) + (1 if p_res == "本塁打" else 0)

            if p_res == "本塁打" and (current_rbi is None or current_rbi == 0):
                p_rbi = p_run
            else:
                p_rbi = int(current_rbi) if current_rbi is not None else 0

            p_er = current_er if current_er is not None else 0

            has_runner = bool(cur_1b or cur_2b or cur_3b)
            has_dp_out_runner = any(r in ["併殺死", "走塁死"] for r in [res_1b, res_2b, res_3b])

            if sub_validation_error:
                st.session_state["pitching_error_msg"] = sub_validation_error
                st.rerun()
            elif p_res == "併殺打" and not has_runner:
                st.session_state["pitching_error_msg"] = "⚠️ 併殺打を登録するには、ランナーが1人以上必要です。"
                st.rerun()
            elif p_res == "併殺打" and not has_dp_out_runner:
                st.session_state["pitching_error_msg"] = "⚠️ 併殺打が選択されています。アウトになった走者の走塁結果に「併殺死」を選択してください。"
                st.rerun()
            elif not p_res and not (res_1b or res_2b or res_3b) and not opp_rows_to_add:
                st.session_state["pitching_error_msg"] = "⚠️ 登録する内容（投球結果・走塁結果・メンバー変更等）を選択してください。"
                st.rerun()
            elif p_res and p_res in require_dir_results and not target_fielder_pos_list:
                st.session_state["pitching_error_msg"] = f"⚠️ 「{p_res}」を登録するには、打球方向を選択してください。"
                st.rerun()
            elif p_res and p_res in ["失策(ゴロ)", "失策(フライ)"] and not p_ef:
                st.session_state["pitching_error_msg"] = f"⚠️ 「{p_res}」を登録するには、エラー野手を選択してください。"
                st.rerun()
            elif p_res == "野選" and ((cur_1b and not res_1b) or (cur_2b and not res_2b) or (cur_3b and not res_3b)):
                st.session_state["pitching_error_msg"] = "⚠️ 野選が選択されています。ランナーの走塁結果（得点・進塁・走塁死）を選択してください。"
                st.rerun()
            elif cur_1b and p_res in must_advance_results and not res_1b:
                st.session_state["pitching_error_msg"] = "⚠️ 1塁走者がいます。走塁結果を選択してください。"
                st.rerun()
            elif cur_2b and p_res in must_advance_results and not res_2b:
                st.session_state["pitching_error_msg"] = "⚠️ 2塁走者がいます。走塁結果を選択してください。"
                st.rerun()
            elif cur_3b and p_res in must_advance_results and not res_3b:
                st.session_state["pitching_error_msg"] = "⚠️ 3塁走者がいます。走塁結果を選択してください。"
                st.rerun()
            else:
                target_pitcher_name = clean_player_name(input_name)
                batter_idx_int = current_opp_order_num

                default_b_name = f"選手{batter_idx_int}"
                raw_batter_name = st.session_state.get(f"opp_sn_{batter_idx_int - 1}", default_b_name)
                current_batter_name = raw_batter_name if raw_batter_name not in ["None", "nan", "", "相手投手"] else default_b_name

                runners_on = []
                if cur_1b:
                    runners_on.append("1")
                if cur_2b:
                    runners_on.append("2")
                if cur_3b:
                    runners_on.append("3")

                runner_status = "".join(runners_on) if runners_on else "0"

                records_to_save = list(opp_rows_to_add)
                add_outs_total = 0

                enable_pitch_count = st.session_state.get("persistent_enable_pitch_count", True)

                # ★ カウント・球数の計算（OFF時は投球結果に伴う1球追加も一切行わない）
                if enable_pitch_count:
                    s_cnt_val = st.session_state.get(f"p_s_count_{curr_counter}", 0)
                    f_cnt_val = st.session_state.get(f"p_f_count_{curr_counter}", 0)
                    b_cnt_val = st.session_state.get(f"p_b_count_{curr_counter}", 0)

                    final_strike_count = s_cnt_val + f_cnt_val
                    final_ball_count = b_cnt_val

                    if p_res in ["四球", "死球"]:
                        final_ball_count += 1
                    elif p_res:
                        final_strike_count += 1

                    final_foul_count = f_cnt_val
                    final_pitch_count = final_ball_count + final_strike_count
                else:
                    s_cnt_val = 0
                    f_cnt_val = 0
                    b_cnt_val = 0
                    final_strike_count = 0
                    final_ball_count = 0
                    final_foul_count = 0
                    final_pitch_count = 0

                # ★ アウト数およびチェンジ（3アウト）判定の事前計算
                dp_runner_outs = sum(
                    1 for b_key in ["1b", "2b", "3b"]
                    if st.session_state.get(f"p_runner_{b_key}_res_{curr_counter}") in ["併殺死", "走塁死"]
                )

                add_outs_total = 0
                if p_res:
                    if p_res == "併殺打":
                        if dp_runner_outs < 2:
                            add_outs_total += 1
                    elif p_res == "三重殺":
                        add_outs_total += 1
                    elif p_res in [
                        "三振", "凡退(ゴロ)", "凡退(フライ)", "犠打(ゴロ)", "犠打(フライ)",
                        "犠飛", "牽制死", "盗塁死", "走塁死"
                    ]:
                        add_outs_total += 1

                for b_key in ["1b", "2b", "3b"]:
                    r_res_check = st.session_state.get(f"p_runner_{b_key}_res_{curr_counter}")
                    if r_res_check in ["走塁死", "盗塁死", "牽制死", "併殺死"]:
                        add_outs_total += 1

                p_inn_df = (
                    today_pitching_df[today_pitching_df["イニング"] == current_inn]
                    if not today_pitching_df.empty and "イニング" in today_pitching_df.columns
                    else pd.DataFrame()
                )
                existing_outs = calculate_outs(p_inn_df)
                total_outs_after = existing_outs + add_outs_total
                is_change = (total_outs_after >= 3) and current_inn.endswith(p_inning_suffix)

                records_to_save = list(opp_rows_to_add)

                if p_res:
                    target_fielder_pos_str = "-".join(target_fielder_pos_list)

                    fielder_display = ""
                    if target_fielder_pos_list:
                        name_parts = [get_player_by_position(pos) or f"({pos})" for pos in target_fielder_pos_list]
                        fielder_display = "-".join(name_parts)

                    if p_res in ["盗塁", "盗塁死"]:
                        target_fielder_pos_str = "捕"
                        fielder_display = clean_player_name(target_catcher_disp) if target_catcher_disp else ""

                    ef_player_name = get_player_by_position(p_ef) if p_ef else ""
                    error_fielder_disp = ef_player_name if ef_player_name else p_ef

                    rec = {
                        "日付": selected_date_str,
                        "グラウンド": final_ground,
                        "対戦相手": final_opp,
                        "試合種別": final_match_type,
                        "イニング": current_inn,
                        "投手名": target_pitcher_name,
                        "打順": batter_idx_int,
                        "打者名": current_batter_name,
                        "守備位置": target_fielder_pos_str,
                        "打球方向": target_fielder_pos_str,
                        "処理野手": fielder_display,
                        "エラー野手": error_fielder_disp,
                        "結果": p_res,
                        "打点": p_rbi,
                        "自責点": p_er,
                        "勝敗": "ー",
                        "球数": final_pitch_count,
                        "ストライク": final_strike_count,
                        "ファールボール": final_foul_count,
                        "ボール": final_ball_count,
                        "ランナー状況": runner_status
                    }
                    records_to_save.append(rec)

                for b_key in ["1b", "2b", "3b"]:
                    r_name_raw = st.session_state.get(f"p_runner_{b_key}_{curr_counter}")
                    r_res = st.session_state.get(f"p_runner_{b_key}_res_{curr_counter}")
                    r_fielder = st.session_state.get(f"p_runner_{b_key}_fielder_{curr_counter}", "")
                    r_reason = st.session_state.get(f"p_runner_{b_key}_reason_{curr_counter}", "")

                    if p_res == "本塁打" and r_name_raw not in [None, "なし", ""] and not r_res:
                        r_res = "得点"

                    if r_res:
                        if r_reason == "暴投":
                            auto_f = "投"
                        elif r_reason == "捕逸":
                            auto_f = "捕"
                        else:
                            auto_f = r_fielder

                        fielder_disp = ""
                        if auto_f:
                            found_f_name = get_player_by_position(auto_f)
                            fielder_disp = found_f_name if found_f_name else auto_f

                        if r_reason:
                            res_val = r_reason                        # 暴投 / 捕逸 / 悪送球 / 落球
                            proc_fielder = fielder_disp if fielder_disp else auto_f
                            pos_val = "ー"                            # 👈 相手守備を入れず "ー" に固定
                            dir_val = "ー"
                            err_fielder = proc_fielder if r_reason in ["悪送球", "落球"] else ""
                        else:
                            res_val = r_res
                            proc_fielder = fielder_disp if r_res in ["走塁死", "盗塁死", "牽制死", "併殺死"] else ""
                            pos_val = "ー"                            # 👈 r_fielder ではなく "ー" に固定
                            err_fielder = ""
                            if fielder_disp:
                                dir_val = fielder_disp
                            elif r_fielder:
                                dir_val = r_fielder
                            else:
                                dir_val = "ー"

                        r_runner_name = r_name_raw if (r_name_raw and r_name_raw not in ["なし", "None", "nan", ""]) else current_batter_name
                        r_order_num = batter_idx_int
                        if r_name_raw and r_name_raw not in ["なし", "None", "nan", ""]:
                            clean_r = clean_player_name(r_name_raw)
                            for i in range(opp_count):
                                sn_val = st.session_state.get(f"opp_sn_{i}")
                                if sn_val and clean_player_name(sn_val) == clean_r:
                                    r_order_num = i + 1
                                    break

                        # 走塁アウトで3アウト目（チェンジ）となった場合のみ球数・カウント情報を保持
                        is_runner_out_change = is_change and (res_val in ["走塁死", "盗塁死", "牽制死", "併殺死"])

                        runner_rec = {
                            "日付": selected_date_str,
                            "グラウンド": final_ground,
                            "対戦相手": final_opp,
                            "試合種別": final_match_type,
                            "イニング": current_inn,
                            "投手名": target_pitcher_name,
                            "打順": r_order_num,
                            "打者名": clean_player_name(r_runner_name),
                            "守備位置": pos_val,
                            "打球方向": dir_val,
                            "処理野手": proc_fielder,
                            "エラー野手": err_fielder,
                            "結果": res_val,
                            "打点": 0,
                            "自責点": 0,
                            "勝敗": "ー",
                            "球数": final_pitch_count if is_runner_out_change else 0,
                            "ストライク": final_strike_count if is_runner_out_change else 0,
                            "ファールボール": final_foul_count if is_runner_out_change else 0,
                            "ボール": final_ball_count if is_runner_out_change else 0,
                        }
                        records_to_save.append(runner_rec)

                if records_to_save:
                    current_max_id = int(pd.to_numeric(df_pitching["ID"], errors="coerce").fillna(0).max()) if not df_pitching.empty and "ID" in df_pitching.columns else 0
                    added_p_ids = []
                    for rec in records_to_save:
                        current_max_id += 1
                        rec["ID"] = current_max_id
                        added_p_ids.append(current_max_id)

                    updated_p_df = pd.concat([df_pitching, pd.DataFrame(records_to_save)], ignore_index=True)

                    for col in TARGET_COLUMNS:
                        if col not in updated_p_df.columns:
                            updated_p_df[col] = 0 if col in ["ID", "打点", "自責点", "球数", "ストライク", "ファールボール", "ボール"] else ""

                    try:
                        target_url = str(st.session_state.get("my_spreadsheet_url", SPREADSHEET_URL)).strip() or SPREADSHEET_URL
                        cache_key = f"cache_pitching_{target_url}_{selected_date_str}_{opp_team}_{match_type}"
                        save_df = updated_p_df[TARGET_COLUMNS].copy()

                        with st.spinner("データを保存しています..."):
                            update_sheet_with_retry(conn, target_url, ws_pitching, save_df)

                        if "日付" in updated_p_df.columns:
                            updated_p_df["Year"] = pd.to_datetime(updated_p_df["日付"], errors="coerce").dt.strftime("%Y").fillna("不明")

                        st.session_state["cached_df_pitching"] = updated_p_df
                        st.session_state[cache_key] = updated_p_df
                        st.session_state["last_added_ids_pitching"] = added_p_ids
                        clear_game_data_cache()

                        for idx_u, info_u in pending_opp_lineup_updates.items():
                            st.session_state.setdefault("opp_lineup_states", {})[idx_u] = info_u
                        if pending_opp_dh_pitcher_update is not None:
                            st.session_state["opp_dh_pitcher_name_state"] = pending_opp_dh_pitcher_update
                    except Exception as e:
                        st.session_state["pitching_error_msg"] = f"保存に失敗しました: {e}"
                        st.rerun()

                if p_res and p_res in PA_RESULTS_PITCHING and p_res not in ["盗塁", "盗塁死", "牽制死", "暴投", "捕逸", "ボーク", "走塁死"]:
                    curr_idx = st.session_state.get("opp_batter_index", 1)
                    curr_count = st.session_state.get("opp_batter_count", 9)
                    st.session_state["opp_batter_index"] = (curr_idx % curr_count) + 1

                if is_change:
                    st.session_state["p_persistent_runners"] = {"1b": None, "2b": None, "3b": None}
                    st.session_state["p_det_inn"] = get_next_inning_with_suffix(current_inn, p_inning_suffix, inn_options)
                else:
                    r1_next = "1b" if cur_1b_runner_name else None
                    r2_next = "2b" if cur_2b_runner_name else None
                    r3_next = "3b" if cur_3b_runner_name else None

                    if cur_1b_runner_name:
                        if res_1b in ["盗塁", "進塁1", "進塁"] or (p_res == "盗塁" and not res_1b):
                            r1_next = "2b"
                        elif res_1b == "進塁2":
                            r1_next = "3b"
                        elif res_1b in ["得点", "走塁死", "盗塁死", "牽制死", "併殺死"]:
                            r1_next = None
                        elif res_1b == "残塁":
                            r1_next = "1b"

                    if cur_2b_runner_name:
                        if res_2b in ["盗塁", "進塁1", "進塁"] or (p_res == "盗塁" and not res_2b):
                            r2_next = "3b"
                        elif res_2b in ["進塁2", "得点", "走塁死", "盗塁死", "牽制死", "併殺死"]:
                            r2_next = None
                        elif res_2b == "残塁":
                            r2_next = "2b"

                    if cur_3b_runner_name:
                        if res_3b in ["得点", "走塁死", "盗塁死", "牽制死", "併殺死", "盗塁", "進塁1", "進塁2", "進塁"]:
                            r3_next = None
                        elif res_3b == "残塁":
                            r3_next = "3b"

                    if p_res in ["四球", "死球"]:
                        r1_next = "2b" if cur_1b_runner_name else None
                        r2_next = "3b" if (cur_2b_runner_name and cur_1b_runner_name) else ("2b" if cur_2b_runner_name else None)
                        r3_next = None if (cur_3b_runner_name and cur_2b_runner_name and cur_1b_runner_name) else ("3b" if cur_3b_runner_name else None)

                    b_next = None
                    if p_res in ["単打", "四球", "死球", "失策(ゴロ)", "失策(フライ)", "野選", "打撃妨害", "振り逃げ三振"]:
                        b_next = "1b"
                    elif p_res == "二塁打":
                        b_next = "2b"
                    elif p_res == "三塁打":
                        b_next = "3b"
                    elif p_res == "併殺打" and dp_runner_outs >= 2:
                        b_next = "1b"

                    next_runners = {"1b": None, "2b": None, "3b": None}

                    if r1_next and cur_1b_runner_name:
                        next_runners[r1_next] = cur_1b_runner_name
                    if r2_next and cur_2b_runner_name:
                        next_runners[r2_next] = cur_2b_runner_name
                    if r3_next and cur_3b_runner_name:
                        next_runners[r3_next] = cur_3b_runner_name
                    if b_next and current_batter_name and (p_res != "併殺打" or dp_runner_outs >= 2):
                        next_runners[b_next] = current_batter_name

                    seen_players = set()
                    for base in ["1b", "2b", "3b"]:
                        p_name = next_runners[base]
                        if p_name:
                            if p_name in seen_players:
                                next_runners[base] = None
                            else:
                                seen_players.add(p_name)

                    st.session_state["p_persistent_runners"] = next_runners

                # ⭕ 直接代入を削除し、カウンターのみ更新
                next_counter = curr_counter + 1
                st.session_state["p_clear_counter"] = next_counter

                p_keys_to_clear = [k for k in list(st.session_state.keys()) if any(k.startswith(p) for p in [
                    "p_runner_1b_", "p_runner_2b_", "p_runner_3b_"
                ])]
                for k in p_keys_to_clear:
                    del st.session_state[k]

                PA_RESULTS = [
                    "凡退(ゴロ)", "凡退(フライ)", "三振", "単打", "二塁打", "三塁打", "本塁打",
                    "四球", "死球", "犠打(ゴロ)", "犠打(フライ)", "犠飛", "併殺打", "三重殺", "振り逃げ三振",
                    "失策(ゴロ)", "失策(フライ)", "野選", "打撃妨害"
                ]
                is_pa_completed = bool(p_res and p_res in PA_RESULTS)

                # 💡 打席未完了であっても、3アウト（チェンジ）になった場合やOFF時はカウントを引き継がない
                if enable_pitch_count and not is_pa_completed and not is_change:
                    st.session_state[f"p_b_count_{next_counter}"] = b_cnt_val
                    st.session_state[f"p_s_count_{next_counter}"] = s_cnt_val
                    st.session_state[f"p_f_count_{next_counter}"] = f_cnt_val
                    st.session_state[f"p_pitch_count_{next_counter}"] = st.session_state.get(f"p_pitch_count_{curr_counter}", 0)

                st.success(f"✅ 記録を保存しました")
                time.sleep(0.5)
                st.rerun()

    pitching_input_fragment()

    st.divider()
    valid_opp_bench = [b for b in opp_bench_list if b in opp_player_options]

    if "opp_bench_selection_widget" not in st.session_state or (not st.session_state["opp_bench_selection_widget"] and valid_opp_bench):
        st.session_state["opp_bench_selection_widget"] = valid_opp_bench

    with st.expander(" 🚌 相手チーム ベンチ入りメンバー（控え）", expanded=True):
        selected_opp_bench = st.multiselect(
            "相手ベンチメンバー", 
            options=opp_player_options, 
            key="opp_bench_selection_widget"
        )
        st.session_state["persistent_opp_bench"] = selected_opp_bench

    st.divider()
    col_disp1, col_disp2, col_disp3 = st.columns([2.0, 1.0, 1.0])
    with col_disp1:
        st.markdown(
            f"<div style='font-weight:bold; font-size:16px; line-height:2.4;'>👥 相手打順の表示人数: {st.session_state.get('opp_batter_count', 9)}人</div>",
            unsafe_allow_html=True,
        )
    with col_disp2:
        if st.button("➖ 減らす", key="btn_opp_dec", width="stretch"):
            if st.session_state["opp_batter_count"] > 9:
                st.session_state["opp_batter_count"] -= 1
                idx = st.session_state["opp_batter_count"]
                for k in [f"opp_sn_{idx}", f"opp_sp_{idx}"]:
                    st.session_state.pop(k, None)
                st.rerun()
    with col_disp3:
        if st.button("➕ 追加 (最大20)", key="btn_opp_inc", width="stretch"):
            if st.session_state["opp_batter_count"] < 20:
                st.session_state["opp_batter_count"] += 1
                st.rerun()