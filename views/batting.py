import datetime
import re
import time
import pandas as pd
import streamlit as st
from config.settings import ALL_POSITIONS, SPREADSHEET_URL, TARGET_COLUMNS, MY_TEAM
from utils.players import get_active_players
from utils.ui import fmt_player_name, render_out_indicator_3, render_scoreboard, show_homerun_effect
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


# --- ヘルパー関数 ---
def local_fmt(name):
    if not name:
        return ""
    return fmt_player_name(name, st.session_state.get("shared_player_numbers", {}))


def get_clean_runner(val):
    """走者名から背番号やカッコ表記を取り除き、純粋な氏名のみを取得"""
    if not val or str(val).strip() in ["なし", "None", "nan", "", "選手選択"]:
        return None
    # "10 田中太郎 (10)" や "田中太郎 (10)" から氏名部分のみ抽出
    clean_val = str(val).split(" (")[0].strip()
    return clean_val


# ★ 打席としてカウントする（打順を進める）結果のリスト
PA_RESULTS = [
    "凡退(ゴロ)", "凡退(フライ)", "単打", "二塁打", "三塁打", "本塁打", 
    "三振", "四球", "死球", "犠打(ゴロ)", "犠打(フライ)", "犠飛", 
    "失策(ゴロ)", "失策(フライ)", "野選", "併殺打", "三重殺", "振り逃げ三振", "打撃妨害"
]


def calculate_outs(df: pd.DataFrame) -> int:
    if df.empty or "結果" not in df.columns:
        return 0
    
    single_out_list = [
        "三振", "凡退(ゴロ)", "凡退(フライ)", "犠打(ゴロ)", "犠打(フライ)",
        "犠飛", "牽制死", "盗塁死", "走塁死", "併殺死"
    ]
    
    s_outs = len(df[df["結果"].isin(single_out_list)])
    
    dp_rows = df[df["結果"] == "併殺打"]
    dp_outs = 0
    if not dp_rows.empty:
        dp_runner_outs = len(df[df["結果"] == "併殺死"])
        if dp_runner_outs < 2 * len(dp_rows):
            dp_outs = len(dp_rows)
            
    t_outs = len(df[df["結果"] == "三重殺"]) * 3
    
    return s_outs + dp_outs + t_outs


def get_next_inning_with_suffix(curr_inn_str: str, suffix: str, full_list: list) -> str:
    """表裏混在のリストから、同じ表裏（自チーム攻撃回）の次のイニングを返す"""
    try:
        idx = full_list.index(curr_inn_str)
        for nxt in full_list[idx + 1:]:
            if nxt.endswith(suffix):
                return nxt
    except ValueError:
        pass
    return curr_inn_str


# --- BSOおよび球数インジケーターのHTML描画関数 ---
def render_bso_indicator(outs, balls, strikes, pitch_count, show_count=True):
    out_circles = "".join([
        f'<span style="display:inline-block; width:22px; height:22px; border-radius:50%; background-color:{"#ef4444" if i < outs else "#d1d5db"}; margin-right:5px;"></span>'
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
        f'<span style="display:inline-block; width:22px; height:22px; border-radius:50%; background-color:{"#22c55e" if i < balls else "#d1d5db"}; margin-right:5px;"></span>'
        for i in range(3)
    ])
    strike_circles = "".join([
        f'<span style="display:inline-block; width:22px; height:22px; border-radius:50%; background-color:{"#eab308" if i < strikes else "#d1d5db"}; margin-right:5px;"></span>'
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


# --- 🏆 責任投手共通描画関数 ---
def render_game_result_popover(df_pitching, selected_date_str, match_type, ground_name, opp_team, ALL_PLAYERS, conn, ws_pitching, SPREADSHEET_URL, key_prefix="batting"):
    opp_pitcher_options = []
    for i in range(20):
        pos = st.session_state.get(f"opp_sp_{i}")
        name = st.session_state.get(f"opp_sn_{i}")
        if pos in ["投", "投手", "P"] and name and str(name).strip() not in ["選手", "nan", "None", "", "未選択"]:
            opp_pitcher_options.append(str(name).strip())
            
    dh_p = st.session_state.get("opp_sn_dh_pitcher")
    if dh_p and str(dh_p).strip() not in ["相手投手", "nan", "None", ""]:
        opp_pitcher_options.append(str(dh_p).strip())

    if not df_pitching.empty:
        p_col = "投手名" if "投手名" in df_pitching.columns else "選手名"
        if "日付" in df_pitching.columns and "対戦相手" in df_pitching.columns:
            today_p = df_pitching[
                (df_pitching["日付"].astype(str) == selected_date_str) &
                (df_pitching["対戦相手"].astype(str).str.strip() == str(opp_team).strip())
            ]
            if not today_p.empty and p_col in today_p.columns:
                existing_p = today_p[p_col].dropna().astype(str).str.strip().tolist()
                opp_pitcher_options.extend([p for p in existing_p if p not in ALL_PLAYERS])

    default_opps = [f"相手投手{i}" for i in range(1, 10)]
    opp_pitcher_options = list(dict.fromkeys([p for p in opp_pitcher_options + default_opps if p and p not in ["nan", "None", ""]]))

    init_win, init_lose, init_save = "なし", "なし", "なし"
    init_holds = []
    init_opp_win, init_opp_lose, init_opp_save = "なし", "なし", "なし"
    init_opp_holds = []

    if not df_pitching.empty and "勝敗" in df_pitching.columns:
        p_col = "投手名" if "投手名" in df_pitching.columns else "選手名"
        if "日付" in df_pitching.columns and "対戦相手" in df_pitching.columns:
            today_p = df_pitching[
                (df_pitching["日付"].astype(str) == selected_date_str) &
                (df_pitching["対戦相手"].astype(str).str.strip() == str(opp_team).strip())
            ]
            for _, r in today_p.iterrows():
                p_name = str(r.get(p_col, "")).strip()
                dec = str(r.get("勝敗", "")).strip()
                if not p_name or dec in ["", "ー", "nan", "None"]:
                    continue

                is_my_team = any(p.split(" (")[0].strip() == p_name or p == p_name for p in ALL_PLAYERS)

                if is_my_team:
                    matched_p = next((p for p in ALL_PLAYERS if p.split(" (")[0].strip() == p_name or p == p_name), p_name)
                    if dec in ["勝利", "勝", "○"]: init_win = matched_p
                    elif dec in ["敗戦", "敗", "●"]: init_lose = matched_p
                    elif dec in ["セーブ", "S"]: init_save = matched_p
                    elif dec in ["ホールド", "H"]:
                        if matched_p not in init_holds: init_holds.append(matched_p)
                else:
                    if dec in ["勝利", "勝", "○"]: init_opp_win = p_name
                    elif dec in ["敗戦", "敗", "●"]: init_opp_lose = p_name
                    elif dec in ["セーブ", "S"]: init_opp_save = p_name
                    elif dec in ["ホールド", "H"]:
                        if p_name not in init_opp_holds: init_opp_holds.append(p_name)

    summary_parts = []
    if init_win != "なし": summary_parts.append(f"勝:{local_fmt(init_win).split(' (')[0]}")
    if init_lose != "なし": summary_parts.append(f"敗:{local_fmt(init_lose).split(' (')[0]}")
    if init_opp_win != "なし": summary_parts.append(f"相手勝:{init_opp_win}")
    if init_opp_lose != "なし": summary_parts.append(f"相手敗:{init_opp_lose}")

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

    my_team_label = st.session_state.get("my_team_name", MY_TEAM)
    with st.expander(f"🏆 責任投手（勝・敗・S・H）を一括設定{summary_str} 🔽", expanded=False):
        t_my, t_opp = st.tabs([f"🏠 自チーム ({my_team_label})", f"⚾ 相手チーム ({opp_team})"])

        w_opts = ["なし"] + ALL_PLAYERS
        ow_opts = ["なし"] + opp_pitcher_options

        with t_my:
            st.markdown("##### 🏠 自チーム責任投手")
            c1, c2 = st.columns(2)
            
            with c1:
                cur_win = st.session_state.get(k_win, init_win if init_win in w_opts else "なし")
                lbl_win = f"🟢 勝: {local_fmt(cur_win).split(' (')[0]} 🔽" if cur_win != "なし" else "勝利投手 (W) 選択 🔽"
                with st.popover(lbl_win, width="stretch"):
                    st.markdown("##### 勝利投手 (W) を選択")
                    st.pills("勝利投手", w_opts, default=init_win if init_win in w_opts else "なし", format_func=local_fmt, key=k_win, label_visibility="collapsed")

                cur_save = st.session_state.get(k_save, init_save if init_save in w_opts else "なし")
                lbl_save = f"🟢 S: {local_fmt(cur_save).split(' (')[0]} 🔽" if cur_save != "なし" else "セーブ投手 (S) 選択 🔽"
                with st.popover(lbl_save, width="stretch"):
                    st.markdown("##### セーブ投手 (S) を選択")
                    st.pills("セーブ投手", w_opts, default=init_save if init_save in w_opts else "なし", format_func=local_fmt, key=k_save, label_visibility="collapsed")

            with c2:
                cur_lose = st.session_state.get(k_lose, init_lose if init_lose in w_opts else "なし")
                lbl_lose = f"🟢 敗: {local_fmt(cur_lose).split(' (')[0]} 🔽" if cur_lose != "なし" else "敗戦投手 (L) 選択 🔽"
                with st.popover(lbl_lose, width="stretch"):
                    st.markdown("##### 敗戦投手 (L) を選択")
                    st.pills("敗戦投手", w_opts, default=init_lose if init_lose in w_opts else "なし", format_func=local_fmt, key=k_lose, label_visibility="collapsed")

                cur_holds = st.session_state.get(k_holds, [h for h in init_holds if h in ALL_PLAYERS])
                holds_str = ", ".join([local_fmt(h).split(" (")[0] for h in cur_holds]) if cur_holds else ""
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
            p_col = "投手名" if "投手名" in df_pitching.columns else "選手名"

            sel_win_val = st.session_state.get(k_win, "なし")
            sel_lose_val = st.session_state.get(k_lose, "なし")
            sel_save_val = st.session_state.get(k_save, "なし")
            sel_holds_val = st.session_state.get(k_holds, [])

            sel_opp_win_val = st.session_state.get(k_opp_win, "なし")
            sel_opp_lose_val = st.session_state.get(k_opp_lose, "なし")
            sel_opp_save_val = st.session_state.get(k_opp_save, "なし")
            sel_opp_holds_val = st.session_state.get(k_opp_holds, [])

            dec_map = {}
            if sel_win_val and sel_win_val != "なし": dec_map[sel_win_val.split(" (")[0].strip()] = "勝利"
            if sel_lose_val and sel_lose_val != "なし": dec_map[sel_lose_val.split(" (")[0].strip()] = "敗戦"
            if sel_save_val and sel_save_val != "なし": dec_map[sel_save_val.split(" (")[0].strip()] = "セーブ"
            for h in sel_holds_val: dec_map[h.split(" (")[0].strip()] = "ホールド"

            if sel_opp_win_val and sel_opp_win_val != "なし": dec_map[sel_opp_win_val.strip()] = "勝利"
            if sel_opp_lose_val and sel_opp_lose_val != "なし": dec_map[sel_opp_lose_val.strip()] = "敗戦"
            if sel_opp_save_val and sel_opp_save_val != "なし": dec_map[sel_opp_save_val.strip()] = "セーブ"
            for h in sel_opp_holds_val: dec_map[h.strip()] = "ホールド"

            updated_df = df_pitching.copy() if not df_pitching.empty else pd.DataFrame(columns=[
                "ID", "日付", "グラウンド", "対戦相手", "試合種別", "イニング", p_col, "結果", "自責点", "勝敗", "種別"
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
                            "自責点": 0,
                            "勝敗": dec_val,
                            "エラー野手": "",
                            "種別": "責任投手"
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


# ==========================================
# メイン表示関数
# ==========================================
def undo_last_batting_entry(df_batting, selected_date_str, opp_team, match_type, ws_batting, conn, cache_key):
    target_date_str = pd.to_datetime(selected_date_str, errors='coerce').strftime('%Y-%m-%d')
    if "日付" in df_batting.columns:
        df_batting_copy = df_batting.copy()
        df_batting_copy["_date_str"] = pd.to_datetime(df_batting_copy["日付"], errors='coerce').dt.strftime('%Y-%m-%d')
        today_bat = df_batting_copy[
            (df_batting_copy["_date_str"] == target_date_str) & 
            (df_batting_copy["対戦相手"].astype(str).str.strip() == str(opp_team).strip()) & 
            (df_batting_copy["試合種別"].astype(str).str.strip() == str(match_type).strip())
        ]
    else:
        today_bat = pd.DataFrame()

    if today_bat.empty:
        st.warning("⚠️ 取り消し可能な本日のスコア登録データがありません。")
        return

    last_ids = st.session_state.get("last_added_ids_batting", [])
    if not last_ids:
        max_id = pd.to_numeric(today_bat["ID"], errors="coerce").max()
        if pd.notna(max_id):
            last_ids = [int(max_id)]

    if not last_ids:
        st.warning("⚠️ 取り消し対象のデータが見つかりませんでした。")
        return

    last_numeric_ids = set(pd.to_numeric(pd.Series(last_ids), errors="coerce").dropna().tolist())
    df_numeric_ids = pd.to_numeric(df_batting["ID"], errors="coerce")
    df_filtered = df_batting[~df_numeric_ids.isin(last_numeric_ids)].copy()
    
    if "_date_str" in df_filtered.columns:
        df_filtered = df_filtered.drop(columns=["_date_str"])

    for col in TARGET_COLUMNS:
        if col not in df_filtered.columns:
            df_filtered[col] = 0 if col in ["ID", "打点", "自責点", "球数", "ストライク", "ファールボール", "ボール"] else ""

    df_to_save = df_filtered[TARGET_COLUMNS].copy()

    try:
        target_url = str(st.session_state.get("my_spreadsheet_url", SPREADSHEET_URL)).strip() or SPREADSHEET_URL
        update_sheet_with_retry(conn, target_url, ws_batting, df_to_save)

        if "日付" in df_filtered.columns:
            df_filtered["Year"] = pd.to_datetime(df_filtered["日付"], errors="coerce").dt.strftime("%Y").fillna("不明")

        st.session_state["cached_df_batting"] = df_filtered
        st.session_state[cache_key] = df_filtered
        st.session_state.pop("last_added_ids_batting", None)
        clear_game_data_cache()

        st.session_state["persistent_runners"] = {"1b": None, "2b": None, "3b": None}
        st.session_state["quick_clear_counter"] = st.session_state.get("quick_clear_counter", 0) + 1

        keys_to_clear = [k for k in list(st.session_state.keys()) if any(k.startswith(p) for p in [
            "runner_1b_", "runner_2b_", "runner_3b_", 
            "quick_sr_", "quick_sd_", "quick_ef_", "quick_si_", "quick_er_", 
            "b_count_", "s_count_", "f_count_", "pitch_count_"
        ])]
        for k in keys_to_clear:
            del st.session_state[k]
        
        st.success("✅ 直近のスコア登録を取り消しました！")
        time.sleep(0.5)
        st.rerun()
    except Exception as e:
        st.error(f"取り消しに失敗しました: {e}")

def show_batting_page(df_batting, df_pitching, selected_date_str, match_type, ground_name, opp_team, kagura_order, is_test_mode=False):
    my_url = str(st.session_state.get("my_spreadsheet_url", SPREADSHEET_URL)).strip() or SPREADSHEET_URL
    fetched_players, fetched_numbers = get_active_players(spreadsheet_url=my_url)
    ALL_PLAYERS = fetched_players
    PLAYER_NUMBERS = fetched_numbers

    st.session_state["shared_player_numbers"] = PLAYER_NUMBERS

    if not ALL_PLAYERS:
        st.error("⚠️ 選手データの取得に一時的に失敗しました。通信環境を確認し、画面を再読み込みしてください。")
        st.stop()

    # --------------------------------------------------
    # ★ ここに挿入します（選択肢用リストの定義）
    # --------------------------------------------------
    pos_options = [p for p in ALL_POSITIONS if p != ""]
    for extra_pos in ["DH", "打", "走"]:
        if extra_pos not in pos_options:
            pos_options.append(extra_pos)

    player_options = [p for p in ALL_PLAYERS if p != ""]
    # --------------------------------------------------

    conn = get_connection()
    
    ws_batting = "打撃成績"
    ws_pitching = "投手成績"
    
    # 試合設定（先攻/後攻）に応じた自チーム攻撃イニングの表裏判定
    is_kagura_top = "先攻" in str(kagura_order)
    b_inning_suffix = "表" if is_kagura_top else "裏"
    target_default_inn = f"1回{b_inning_suffix}"

    # ★ 1回表〜12回裏まで表・裏の両方を生成
    inn_list = [f"{i}回{half}" for i in range(1, 13) for half in ["表", "裏"]]

    if "persistent_enable_pitch_count" not in st.session_state:
        st.session_state["persistent_enable_pitch_count"] = True

    current_match_id = f"{selected_date_str}_{opp_team}_{match_type}_{kagura_order}"
    
    if "last_match_id" not in st.session_state:
        st.session_state["last_match_id"] = current_match_id
    
    match_changed = (st.session_state["last_match_id"] != current_match_id)
    
    if match_changed:
        all_keys = list(st.session_state.keys())
        target_prefixes = [
            "sn", "sp", "sr", "si", "st", "sd", "row_sr", "quick_", "persistent_",
            "batting_inning_select", "scorer_name_ui", "saved_lineup", "batter_offset",
            "lineup_states", "batting_error_msg", "sn_dh_pitcher", "dh_pitcher_name_state",
            "b_count_", "s_count_", "f_count_", "pitch_count_",
            "runner_1b_", "runner_2b_", "runner_3b_", "toggle_b_pitch_count_", "sync_batting_"
        ]
        for key in all_keys:
            if key == "persistent_enable_pitch_count":
                continue
            if any(key.startswith(prefix) for prefix in target_prefixes):
                del st.session_state[key]
        
        st.session_state["persistent_inn"] = target_default_inn
        st.session_state["last_match_id"] = current_match_id

    # 表・裏の両方を許容し、リストに存在しない場合のみデフォルトへリセット
    if "persistent_inn" not in st.session_state or st.session_state["persistent_inn"] not in inn_list:
        st.session_state["persistent_inn"] = target_default_inn

    if "batter_offset" not in st.session_state:
        st.session_state["batter_offset"] = 0
        
    if "display_order_count" not in st.session_state:
        st.session_state["display_order_count"] = 9
    target_date_str = pd.to_datetime(selected_date_str, errors='coerce').strftime('%Y-%m-%d')

    cache_key = f"cache_batting_{my_url}_{selected_date_str}_{opp_team}_{match_type}"
    if cache_key in st.session_state:
        df_batting = st.session_state[cache_key]

    expected_batting_cols = TARGET_COLUMNS
    
    if not df_batting.empty and "守備位置" not in df_batting.columns and "位置" in df_batting.columns:
        df_batting["守備位置"] = df_batting["位置"]

    if df_batting.empty:
        df_batting = pd.DataFrame(columns=expected_batting_cols)
    else:
        for col in expected_batting_cols:
            if col not in df_batting.columns:
                df_batting[col] = ""

    if not df_pitching.empty:
        expected_pitching_cols = ["ID", "日付", "イニング", "投手名", "打順", "打者名", "結果", "自責点", "対戦相手", "試合種別", "エラー野手"]
        for col in expected_pitching_cols:
            if col not in df_pitching.columns:
                df_pitching[col] = ""

    if "日付" in df_batting.columns:
        b_date_str = pd.to_datetime(df_batting["日付"], errors="coerce").dt.strftime("%Y-%m-%d")
        today_batting_df = df_batting[
            (b_date_str == target_date_str) &
            (df_batting["対戦相手"].astype(str).str.strip() == str(opp_team).strip()) &
            (df_batting["試合種別"].astype(str).str.strip() == str(match_type).strip())
        ].copy()
    else:
        today_batting_df = pd.DataFrame(columns=expected_batting_cols)

    if not df_pitching.empty and "日付" in df_pitching.columns:
        p_date_str = pd.to_datetime(df_pitching["日付"], errors="coerce").dt.strftime("%Y-%m-%d")
        today_pitching_df = df_pitching[
            (p_date_str == target_date_str) &
            (df_pitching["対戦相手"].astype(str).str.strip() == str(opp_team).strip()) &
            (df_pitching["試合種別"].astype(str).str.strip() == str(match_type).strip())
        ].copy()
    else:
        today_pitching_df = pd.DataFrame()

    if "lineup_states" not in st.session_state:
        st.session_state["lineup_states"] = {}

    b_col_name = "打者名" if "打者名" in today_batting_df.columns else "選手名"
    pos_col_name = "守備位置" if "守備位置" in today_batting_df.columns else ("位置" if "位置" in today_batting_df.columns else "守備位置")

    if not today_batting_df.empty:
        lineup_event_df = today_batting_df[today_batting_df["結果"].astype(str).isin(["スタメン", "守備変更", "交代", "試合前"])]
        for i in range(20):
            order_num = i + 1
            order_rows = lineup_event_df[pd.to_numeric(lineup_event_df["打順"], errors='coerce') == order_num]
            if not order_rows.empty:
                latest_row = order_rows.iloc[-1]
                latest_name = str(latest_row.get(b_col_name, "")).strip()
                latest_pos = str(latest_row.get(pos_col_name, "")).strip()
                if latest_name and latest_name not in ["nan", "チーム記録", ""]:
                    st.session_state["lineup_states"][i] = {
                        "name": latest_name,
                        "pos": latest_pos if latest_pos and latest_pos != "nan" else "－"
                    }
        
        dh_p_rows = lineup_event_df[
            (lineup_event_df[pos_col_name].astype(str) == "投") & 
            (
                lineup_event_df["打順"].isna() | 
                (lineup_event_df["打順"].astype(str).str.strip() == "") |
                (lineup_event_df["打順"].astype(str).str.strip() == "nan")
            )
        ]
        if not dh_p_rows.empty:
            dh_p_latest = str(dh_p_rows.iloc[-1].get(b_col_name, "")).strip()
            if dh_p_latest and dh_p_latest not in ["nan", ""]:
                st.session_state["dh_pitcher_name_state"] = dh_p_latest

    # ★ 初回データ同期キー
    sync_key = f"sync_batting_{current_match_id}"
    if sync_key not in st.session_state:
        if not today_batting_df.empty:
            valid_inn_df = today_batting_df[~today_batting_df["イニング"].astype(str).isin(["まとめ入力", "試合終了", "試合前", "", "nan"])]
            if not valid_inn_df.empty:
                last_inn = str(valid_inn_df.iloc[-1]["イニング"]).strip()
                if last_inn in inn_list:
                    st.session_state["persistent_inn"] = last_inn

            if "scorer_name_ui" not in st.session_state:
                valid_scorer_df = today_batting_df[
                    (today_batting_df["スコアラー"].astype(str).str.strip() != "") & 
                    (today_batting_df["スコアラー"].astype(str).str.strip() != "0") &
                    (today_batting_df["スコアラー"].astype(str).str.strip() != "nan")
                ]
                if not valid_scorer_df.empty:
                    st.session_state["scorer_name_ui"] = valid_scorer_df.iloc[-1]["スコアラー"]
        st.session_state[sync_key] = True

    if not match_changed and not today_batting_df.empty:
        for idx in range(20):
            name_key = f"sn{idx}"
            pos_key = f"sp{idx}"
            
            if idx in st.session_state["lineup_states"]:
                latest_info = st.session_state["lineup_states"][idx]
                name_val = latest_info["name"]
                pos_val = latest_info["pos"]
                
                if name_val and name_val not in ["nan", "チーム記録", ""]:
                    matched_name = next((p for p in player_options if p.split(" (")[0].strip() == name_val or p == name_val), None)
                    if matched_name and (name_key not in st.session_state or not st.session_state[name_key]):
                        st.session_state[name_key] = matched_name
                        
                if pos_val and pos_val in pos_options and pos_val not in ["nan", "－"]:
                    if pos_key not in st.session_state or not st.session_state[pos_key]:
                        st.session_state[pos_key] = pos_val

        if "dh_pitcher_name_state" in st.session_state and ("sn_dh_pitcher" not in st.session_state or not st.session_state["sn_dh_pitcher"]):
            dh_p_val = st.session_state["dh_pitcher_name_state"]
            matched_dh_p = next((p for p in player_options if p.split(" (")[0].strip() == dh_p_val or p == dh_p_val), None)
            if matched_dh_p:
                st.session_state["sn_dh_pitcher"] = matched_dh_p

    scoreboard_df = today_batting_df[today_batting_df["イニング"] != "まとめ入力"] if not today_batting_df.empty else today_batting_df

    # スコアボード描画
    render_scoreboard(scoreboard_df, today_pitching_df, selected_date_str, match_type, ground_name, opp_team, is_kagura_top)
    
    # 📍 責任投手設定 と データ共有ボタンを横並び (1 : 1) に配置
    col_top_act1, col_top_act2 = st.columns([1, 1])

    with col_top_act1:
        render_game_result_popover(df_pitching, selected_date_str, match_type, ground_name, opp_team, ALL_PLAYERS, conn, ws_pitching, SPREADSHEET_URL, key_prefix="batting")

    with col_top_act2:
        with st.popover(f"📤 この試合データを対戦相手【{opp_team}】に共有・送信する", width="stretch"):
            st.markdown(f"##### 🤝 対戦相手【{opp_team}】へのデータ共有")
            st.caption("ホストチームとして記録したこの試合のスコア（打撃・投手データ）を反転させ、相手チームのスプレッドシートへ自動登録します。")
            st.warning("※ 相手チーム側に同じ日付・同じ対戦相手のデータが既に存在する場合は、最新データで上書き更新されます。")
            
            if st.button(f"🚀 【{opp_team}】のスプレッドシートに送信する", type="primary", width="stretch", key=f"share_btn_batting_{selected_date_str}_{opp_team}"):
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

    player_history_dict = {}
    if not today_batting_df.empty:
        valid_history_df = today_batting_df[~today_batting_df["結果"].isin(["スタメン", "守備変更", "交代", "ベンチ"])].copy()
        if not valid_history_df.empty and b_col_name in valid_history_df.columns:
            # groupby の前に打者名の前後の空白を除去して統一する
            valid_history_df[b_col_name] = valid_history_df[b_col_name].astype(str).str.strip()  # ★ この行を追加
            for clean_name, group in valid_history_df.groupby(b_col_name):
                history_html = []
                count = 0
                stolen_base_count = 0
                total_runs = 0
                
                for _, row in group.iterrows():
                    res = str(row['結果']).strip()
                    rbi_val = pd.to_numeric(row.get('打点', 0), errors='coerce')
                    
                    if res in ["本塁打", "得点"]:
                        total_runs += 1
                    
                    if res in ["盗塁", "盗塁成功"]:
                        stolen_base_count += 1
                        continue
                    elif res in ["盗塁死", "走塁死", "牽制死", "併殺死", "走塁記録", "残塁", "進塁1", "進塁2", "進塁", "得点"]:
                        continue
                    
                    count += 1
                    res_short = {
                        "本塁打":"本", "三塁打":"三", "二塁打":"二", "単打":"安", 
                        "三振":"振", "凡退(ゴロ)":"ゴ", "凡退(フライ)":"飛", "四球":"球", "死球":"死", "犠打(ゴロ)":"犠", "犠打(フライ)":"犠", "犠飛":"犠飛", "失策(ゴロ)":"失", "失策(フライ)":"失", "野選":"野", "併殺打":"併", "三重殺":"三殺",
                        "振り逃げ三振":"逃", "打撃妨害":"妨"
                    }.get(res, res[:2])
                    
                    raw_dir = row['打球方向']
                    p_dir = str(raw_dir) if pd.notna(raw_dir) and raw_dir != "---" else ""
                    rbi_num = int(rbi_val) if pd.notna(rbi_val) else 0
                    
                    if rbi_num > 0:
                        disp_text = f"{p_dir}{res_short}・{rbi_num}" if p_dir else f"{res_short}・{rbi_num}"
                    else:
                        disp_text = f"{p_dir}{res_short}" if p_dir else f"{res_short}"
                    
                    color_style = ""
                    is_hit = res in ["単打", "二塁打", "三塁打", "本塁打"]
                    
                    if is_hit and rbi_num > 0:
                        color_style = "color: red;"
                    elif is_hit:
                        color_style = "color: blue;"
                        
                    history_html.append(f"<span style='{color_style}'>{count}({disp_text})</span>")
                
                if stolen_base_count > 0:
                    history_html.append(f"<span style='color: #800080;'>盗{stolen_base_count}</span>")
                
                if total_runs > 0:
                    history_html.append(f"<span style='color: green;'>得{total_runs}</span>")
                
                player_history_dict[str(clean_name).strip()] = " ".join(history_html)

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
    }

    def is_same_pos(p1, p2):
        s1, s2 = str(p1).strip(), str(p2).strip()
        if not s1 or not s2: return False
        if s1 == s2: return True
        for aliases in POS_ALIASES.values():
            if s1 in aliases and s2 in aliases: return True
        return False

    def get_opp_player_by_position(target_pos):
        if not target_pos: return ""
        for i in range(20):
            pos = st.session_state.get(f"opp_sp_{i}")
            name = st.session_state.get(f"opp_sn_{i}")
            if pos and name and is_same_pos(pos, target_pos):
                clean_n = str(name).split(" (")[0].strip()
                if clean_n and clean_n not in ["選手", "nan", "None", "", "未選択", "相手投手"]:
                    return clean_n
        if is_same_pos(target_pos, "投"):
            dh_p = st.session_state.get("opp_sn_dh_pitcher")
            if dh_p:
                clean_n = str(dh_p).split(" (")[0].strip()
                if clean_n and clean_n not in ["相手投手", "選手", "未選択", "nan", "None", ""]:
                    return clean_n
        return ""

    def submit_everything(inn_val):
        rows_to_add = []
        is_change = False
        current_date_formatted = pd.to_datetime(selected_date_str).strftime('%Y-%m-%d')
        
        curr_counter = st.session_state.get("quick_clear_counter", 0)
        
        pitch_count_val = st.session_state.get(f"pitch_count_{curr_counter}", 0)
        strike_count_val = st.session_state.get(f"s_count_{curr_counter}", 0)
        ball_count_val = st.session_state.get(f"b_count_{curr_counter}", 0)
        foul_count_val = st.session_state.get(f"f_count_{curr_counter}", 0)  
        
        final_ground = ground_name or st.session_state.get("ground_name", "")
        final_opp = opp_team or st.session_state.get("opp_team", "")
        final_match_type = match_type or st.session_state.get("match_type", "")

        opp_pitcher_name = "不明"
        for i in range(20):
            if st.session_state.get(f"opp_sp_{i}") in ["投", "投手", "P"]:
                p_n = st.session_state.get(f"opp_sn_{i}")
                if p_n and p_n not in ["選手", "nan", "None", ""]:
                    opp_pitcher_name = p_n
                    break
        if opp_pitcher_name == "不明" and st.session_state.get("opp_sn_dh_pitcher"):
            dh_p = st.session_state.get("opp_sn_dh_pitcher")
            if dh_p and dh_p not in ["選手", "nan", "None", ""]:
                opp_pitcher_name = dh_p
        if opp_pitcher_name == "不明" and not today_batting_df.empty and "投手名" in today_batting_df.columns:
            valid_p = today_batting_df["投手名"].dropna().astype(str).str.strip()
            valid_p = valid_p[~valid_p.isin(["", "nan", "None", "不明"])]
            if not valid_p.empty:
                opp_pitcher_name = valid_p.iloc[-1]

        if not today_batting_df.empty:
            if not final_ground and "グラウンド" in today_batting_df.columns:
                valid_g = today_batting_df["グラウンド"].dropna().astype(str).str.strip()
                valid_g = valid_g[~valid_g.isin(["", "nan", "None"])]
                if not valid_g.empty: final_ground = valid_g.iloc[-1]
            if not final_opp and "対戦相手" in today_batting_df.columns:
                valid_o = today_batting_df["対戦相手"].dropna().astype(str).str.strip()
                valid_o = valid_o[~valid_o.isin(["", "nan", "None"])]
                if not valid_o.empty: final_opp = valid_o.iloc[-1]
            if not final_match_type and "試合種別" in today_batting_df.columns:
                valid_m = today_batting_df["試合種別"].dropna().astype(str).str.strip()
                valid_m = valid_m[~valid_m.isin(["", "nan", "None"])]
                if not valid_m.empty: final_match_type = valid_m.iloc[-1]

        raw_scorer = st.session_state.get("scorer_name_ui", "") or st.session_state.get("persistent_scorer", "")
        scorer = raw_scorer.split(" (")[0].strip() if raw_scorer else ""
        display_count = st.session_state.get("display_order_count", 9)
        
        if "saved_lineup" not in st.session_state:
            st.session_state["saved_lineup"] = {}

        pending_lineup_updates = {}
        pending_dh_pitcher_update = None
        enable_pitch_count = st.session_state.get("persistent_enable_pitch_count", True)

        # ★ 投手成績ページと同等のスタメン判定（イニング: 試合前 && 結果: スタメン）
        has_today_lineup = False
        if not today_batting_df.empty and "イニング" in today_batting_df.columns and "結果" in today_batting_df.columns:
            starter_check = today_batting_df[
                (today_batting_df["イニング"].astype(str) == "試合前") &
                (today_batting_df["結果"].astype(str) == "スタメン")
            ]
            if not starter_check.empty:
                has_today_lineup = True

        if not has_today_lineup:
            for i in range(display_count):
                name_val = st.session_state.get(f"sn{i}")
                pos_val = st.session_state.get(f"sp{i}")
                if name_val:
                    clean_name = name_val.split(" (")[0].strip()
                    current_pos = pos_val if pos_val else "－"
                    
                    st.session_state["saved_lineup"][f"name_{i}"] = clean_name
                    st.session_state["saved_lineup"][f"pos_{i}"] = current_pos

                    rows_to_add.append({
                        "日付": current_date_formatted,
                        "対戦相手": final_opp,
                        "試合種別": final_match_type,
                        "イニング": "試合前",
                        "打順": i + 1,
                        "打者名": clean_name,
                        "投手名": opp_pitcher_name,
                        "守備位置": current_pos,
                        "結果": "スタメン",
                        "打球方向": "---",
                        "エラー野手": "",
                        "打点": 0,
                        "スコアラー": scorer,
                        "グラウンド": final_ground
                    })
                    pending_lineup_updates[i] = {
                        "name": clean_name,
                        "pos": current_pos
                    }
            
            dh_pitcher_val = st.session_state.get("sn_dh_pitcher")
            if dh_pitcher_val:
                clean_dh_p_name = dh_pitcher_val.split(" (")[0].strip()
                rows_to_add.append({
                    "日付": current_date_formatted,
                    "対戦相手": final_opp,
                    "試合種別": final_match_type,
                    "イニング": "試合前",
                    "打順": "",
                    "打者名": clean_dh_p_name,
                    "投手名": opp_pitcher_name,
                    "守備位置": "投",
                    "結果": "スタメン",
                    "打球方向": "---",
                    "エラー野手": "",
                    "打点": 0,
                    "スコアラー": scorer,
                    "グラウンド": final_ground
                })
                pending_dh_pitcher_update = clean_dh_p_name
        else:
            for i in range(display_count):
                name_val = st.session_state.get(f"sn{i}")
                pos_val = st.session_state.get(f"sp{i}")
                if name_val:
                    clean_name = name_val.split(" (")[0].strip()
                    current_pos = pos_val if pos_val else "－"
                    
                    prev_state = st.session_state.get("lineup_states", {}).get(i, {})
                    prev_name = prev_state.get("name", "")
                    prev_pos = prev_state.get("pos", "")
                    
                    if prev_name and prev_name != clean_name:
                        rows_to_add.append({
                            "日付": current_date_formatted,
                            "対戦相手": final_opp,
                            "試合種別": final_match_type,
                            "イニング": inn_val,
                            "打順": i + 1,
                            "打者名": clean_name,
                            "投手名": opp_pitcher_name,
                            "守備位置": current_pos,
                            "結果": "交代",
                            "打球方向": "---",
                            "エラー野手": "",
                            "打点": 0,
                            "スコアラー": scorer,
                            "グラウンド": final_ground
                        })
                        next_state_pos = prev_pos if current_pos in ["打", "走"] and prev_pos else current_pos
                        pending_lineup_updates[i] = {"name": clean_name, "pos": next_state_pos}
                    
                    elif prev_name == clean_name and prev_pos and prev_pos != current_pos:
                        rows_to_add.append({
                            "日付": current_date_formatted,
                            "対戦相手": final_opp,
                            "試合種別": final_match_type,
                            "イニング": inn_val,
                            "打順": i + 1,
                            "打者名": clean_name,
                            "投手名": opp_pitcher_name,
                            "守備位置": current_pos,
                            "結果": "守備変更",
                            "打球方向": "---",
                            "エラー野手": "",
                            "打点": 0,
                            "スコアラー": scorer,
                            "グラウンド": final_ground
                        })
                        pending_lineup_updates[i] = {"name": clean_name, "pos": current_pos}

            dh_pitcher_val = st.session_state.get("sn_dh_pitcher")
            if dh_pitcher_val:
                clean_dh_p_name = dh_pitcher_val.split(" (")[0].strip()
                prev_dh_p = st.session_state.get("dh_pitcher_name_state", "")
                if prev_dh_p != clean_dh_p_name:
                    rows_to_add.append({
                        "日付": current_date_formatted,
                        "対戦相手": final_opp,
                        "試合種別": final_match_type,
                        "イニング": inn_val,
                        "打順": "",
                        "打者名": clean_dh_p_name,
                        "投手名": opp_pitcher_name,
                        "守備位置": "投",
                        "結果": "交代",
                        "打球方向": "---",
                        "エラー野手": "",
                        "打点": 0,
                        "スコアラー": scorer,
                        "グラウンド": final_ground
                    })
                    pending_dh_pitcher_update = clean_dh_p_name

        is_kagura_attack = ("表" in inn_val) if ("先攻" in str(kagura_order)) else ("裏" in inn_val)
        sub_validation_error = None

        for row in rows_to_add:
            res_type = row.get("結果")
            c_pos = row.get("守備位置")

            if res_type in ["交代", "守備変更"]:
                if is_kagura_attack:
                    if res_type == "守備変更" or (res_type == "交代" and c_pos not in ["打", "走"]):
                        sub_validation_error = "⚠️ 自チーム攻撃回のため、自チームに「守備交代・守備位置変更」を登録することはできません（代打・代走のみ設定可能）。"
                        break
                else:
                    if c_pos in ["打", "走"]:
                        sub_validation_error = "⚠️ 自チーム守備回のため、自チームに「代打・代走」を登録することはできません。"
                        break

        if sub_validation_error:
            st.session_state["batting_error_msg"] = sub_validation_error
            st.rerun()
            return

        selected_bench = st.session_state.get("persistent_bench", [])
        registered_bench_names = set()
        if not today_batting_df.empty and b_col_name in today_batting_df.columns:
            registered_bench_names = set(
                today_batting_df[today_batting_df["結果"].astype(str) == "ベンチ"][b_col_name]
                .astype(str).str.strip()
            )

        for b_name in selected_bench:
            clean_b_name = b_name.split(" (")[0].strip()
            if clean_b_name and clean_b_name not in registered_bench_names:
                rows_to_add.append({
                    "日付": current_date_formatted,
                    "対戦相手": final_opp,
                    "試合種別": final_match_type,
                    "イニング": "試合前",
                    "打順": "",
                    "打者名": clean_b_name,
                    "投手名": opp_pitcher_name,
                    "守備位置": "－",
                    "結果": "ベンチ",
                    "打球方向": "---",
                    "エラー野手": "",
                    "打点": 0,
                    "スコアラー": scorer,
                    "グラウンド": final_ground
                })
                registered_bench_names.add(clean_b_name)

        curr_counter = st.session_state.get("quick_clear_counter", 0)
        quick_res = st.session_state.get(f"quick_sr_{curr_counter}")
        quick_dirs = st.session_state.get(f"quick_sd_{curr_counter}", [])
        quick_ef = st.session_state.get(f"quick_ef_{curr_counter}")
        quick_rbi = st.session_state.get(f"quick_si_{curr_counter}")
        quick_er = st.session_state.get(f"quick_er_{curr_counter}")
        
        active_orders = 9
        display_count = st.session_state.get("display_order_count", 9)
        for idx_check in range(display_count - 1, -1, -1):
            if st.session_state.get(f"sn{idx_check}"):
                active_orders = idx_check + 1
                break

        valid_pa_df = today_batting_df[today_batting_df["結果"].astype(str).isin(PA_RESULTS)] if not today_batting_df.empty else pd.DataFrame()
        total_pa_count = len(valid_pa_df)

        current_batter_index = (total_pa_count + st.session_state.get("batter_offset", 0)) % active_orders
        current_order_num = current_batter_index + 1
        
        raw_batter_name = st.session_state.get(f"sn{current_batter_index}", "")
        target_batter_name = raw_batter_name.split(" (")[0].strip() if raw_batter_name else f"選手{current_order_num}"

        cur_1b_name = get_clean_runner(st.session_state.get(f"runner_1b_{curr_counter}"))
        cur_2b_name = get_clean_runner(st.session_state.get(f"runner_2b_{curr_counter}"))
        cur_3b_name = get_clean_runner(st.session_state.get(f"runner_3b_{curr_counter}"))

        # ★ カウント・球数の計算（OFF時は打席結果に伴う1球追加も一切行わない）
        if enable_pitch_count:
            final_strike_count = strike_count_val + foul_count_val
            final_ball_count = ball_count_val

            if quick_res in ["四球", "死球"]:
                final_ball_count += 1
            elif quick_res:
                final_strike_count += 1

            final_foul_count = foul_count_val
            final_pitch_count = final_ball_count + final_strike_count
        else:
            final_strike_count = 0
            final_ball_count = 0
            final_foul_count = 0
            final_pitch_count = 0

        # ★ アウト数およびチェンジ（3アウト）判定の事前計算
        dp_runner_outs = sum(
            1 for base in ["1b", "2b", "3b"]
            if st.session_state.get(f"runner_{base}_res_{curr_counter}") in ["併殺死", "走塁死"]
        )

        add_outs = 0
        if quick_res == "併殺打":
            if dp_runner_outs >= 2:
                add_outs = 0
            else:
                add_outs = 1
        elif quick_res == "三重殺":
            add_outs = 1
        elif quick_res in ["凡退(ゴロ)", "凡退(フライ)", "三振", "犠打(ゴロ)", "犠打(フライ)", "犠飛", "牽制死", "盗塁死", "走塁死"]:
            add_outs = 1

        for base in ["1b", "2b", "3b"]:
            r_res = st.session_state.get(f"runner_{base}_res_{curr_counter}")
            if r_res in ["走塁死", "盗塁死", "牽制死", "併殺死"]:
                add_outs += 1

        inn_df_check = today_batting_df[today_batting_df["イニング"] == inn_val] if not today_batting_df.empty else pd.DataFrame()
        existing_outs = calculate_outs(inn_df_check)

        is_change = inn_val.endswith(b_inning_suffix) and ((existing_outs + add_outs) >= 3)

        if quick_res:
            dir_str = "-".join(quick_dirs) if quick_dirs else "---"

            if quick_res == "本塁打" and (quick_rbi is None or quick_rbi == 0):
                runner_count = (1 if cur_1b_name else 0) + (1 if cur_2b_name else 0) + (1 if cur_3b_name else 0)
                rbi_val = 1 + runner_count
            else:
                rbi_val = int(quick_rbi) if quick_rbi is not None else 0

            er_val = int(quick_er) if quick_er is not None else 0

            ef_player_name = get_opp_player_by_position(quick_ef) if quick_ef else ""
            error_fielder_disp = ef_player_name if ef_player_name else quick_ef

            # ランナー状況のコード生成 (0, 1, 2, 3, 12, 13, 23, 123)
            runners_on = []
            if cur_1b_name:
                runners_on.append("1")
            if cur_2b_name:
                runners_on.append("2")
            if cur_3b_name:
                runners_on.append("3")
            runner_status = "".join(runners_on) if runners_on else "0"

            rows_to_add.append({
                "日付": current_date_formatted,
                "対戦相手": final_opp,
                "試合種別": final_match_type,
                "イニング": inn_val,
                "打順": current_order_num,
                "打者名": target_batter_name,
                "投手名": opp_pitcher_name,
                "守備位置": "－",
                "結果": quick_res,
                "打球方向": dir_str,
                "エラー野手": error_fielder_disp,
                "打点": rbi_val,
                "自責点": er_val,
                "球数": final_pitch_count,
                "ストライク": final_strike_count,
                "ファールボール": final_foul_count,
                "ボール": final_ball_count,
                "ランナー状況": runner_status,
                "スコアラー": scorer,
                "グラウンド": final_ground
            })

        # --------------------------------------------------
        # 走者の登録レコード生成ループ
        # --------------------------------------------------
        for base in ["1b", "2b", "3b"]:
            r_name_raw = st.session_state.get(f"runner_{base}_{curr_counter}")
            r_res = st.session_state.get(f"runner_{base}_res_{curr_counter}")
            r_fielder = st.session_state.get(f"runner_{base}_fielder_{curr_counter}", "")
            r_reason = st.session_state.get(f"runner_{base}_reason_{curr_counter}", "")
            
            clean_r_name = get_clean_runner(r_name_raw)
            if clean_r_name:
                order_num = ""
                for i in range(display_count):
                    n = st.session_state.get(f"sn{i}")
                    if n and n.split(" (")[0].strip() == clean_r_name:
                        order_num = i + 1
                        break

                if quick_res == "本塁打" and not r_res:
                    r_res = "得点"

                if r_res:
                    is_home_steal = (base == "3b" and r_res == "盗塁")
                    is_score = (r_res == "得点") or is_home_steal

                    if r_reason == "暴投":
                        auto_f = "投"
                    elif r_reason == "捕逸":
                        auto_f = "捕"
                    else:
                        auto_f = r_fielder

                    fielder_player_name = get_opp_player_by_position(auto_f) if auto_f else ""
                    f_disp = fielder_player_name if fielder_player_name else auto_f

                    if r_reason:
                        res_val = r_reason                        # 結果列：暴投 / 捕逸 / 悪送球 / 落球
                        proc_fielder = f_disp                     # 処理野手欄：選手名（またはポジション）
                        pos_val = "－"                            # 👈 相手守備を入れず "－" に固定
                        dir_val = "---"
                        err_fielder = f_disp if r_reason in ["悪送球", "落球"] else ""
                    else:
                        res_val = "得点" if is_score else r_res
                        proc_fielder = f_disp if r_res in ["走塁死", "盗塁死", "牽制死", "併殺死"] else ""
                        pos_val = "－"                            # 👈 "－" に固定
                        err_fielder = ""
                        if fielder_player_name and r_res in ["走塁死", "盗塁死", "牽制死", "併殺死"]:
                            dir_val = fielder_player_name
                        elif r_fielder and r_res in ["走塁死", "盗塁死", "牽制死", "併殺死"]:
                            dir_val = r_fielder
                        else:
                            dir_val = "---"
                    
                    # 走塁アウトで3アウト目（チェンジ）となった場合のみ球数・カウント情報を保持
                    is_runner_out_change = is_change and (res_val in ["走塁死", "盗塁死", "牽制死", "併殺死"])

                    rows_to_add.append({
                        "日付": current_date_formatted,
                        "対戦相手": final_opp,
                        "試合種別": final_match_type,
                        "イニング": inn_val,
                        "打順": order_num,
                        "打者名": clean_r_name,
                        "投手名": opp_pitcher_name,
                        "守備位置": pos_val,
                        "結果": res_val,
                        "打球方向": dir_val,
                        "処理野手": proc_fielder,
                        "エラー野手": err_fielder,
                        "打点": 0,
                        "自責点": 0,
                        "球数": final_pitch_count if is_runner_out_change else 0,
                        "ストライク": final_strike_count if is_runner_out_change else 0,
                        "ファールボール": final_foul_count if is_runner_out_change else 0,
                        "ボール": final_ball_count if is_runner_out_change else 0,
                        "スコアラー": scorer,
                        "グラウンド": final_ground
                    })

        # --------------------------------------------------
        # 次打者への走者状態更新処理 (next_runners) ＆ イニング自動更新
        # --------------------------------------------------
        if is_change:
            st.session_state["persistent_runners"] = {"1b": None, "2b": None, "3b": None}
            # ★ 自チーム攻撃回の次のイニングへ自動繰り上げ（相手攻撃回はスキップ）
            st.session_state["persistent_inn"] = get_next_inning_with_suffix(inn_val, b_inning_suffix, inn_list)
        else:
            res_1b = st.session_state.get(f"runner_1b_res_{curr_counter}")
            res_2b = st.session_state.get(f"runner_2b_res_{curr_counter}")
            res_3b = st.session_state.get(f"runner_3b_res_{curr_counter}")

            if quick_res == "本塁打":
                if cur_1b_name and not res_1b: res_1b = "得点"
                if cur_2b_name and not res_2b: res_2b = "得点"
                if cur_3b_name and not res_3b: res_3b = "得点"

            r1_next = "1b" if cur_1b_name else None
            r2_next = "2b" if cur_2b_name else None
            r3_next = "3b" if cur_3b_name else None

            if cur_1b_name:
                if res_1b in ["盗塁", "進塁1", "進塁"]:
                    r1_next = "2b"
                elif res_1b == "進塁2":
                    r1_next = "3b"
                elif res_1b in ["得点", "走塁死", "盗塁死", "牽制死", "併殺死"]:
                    r1_next = None
                elif res_1b == "残塁":
                    r1_next = "1b"

            if cur_2b_name:
                if res_2b in ["盗塁", "進塁1", "進塁"]:
                    r2_next = "3b"
                elif res_2b in ["進塁2", "得点", "走塁死", "盗塁死", "牽制死", "併殺死"]:
                    r2_next = None
                elif res_2b == "残塁":
                    r2_next = "2b"

            if cur_3b_name:
                if res_3b in ["得点", "走塁死", "盗塁死", "牽制死", "併殺死", "盗塁", "進塁1", "進塁2", "進塁"]:
                    r3_next = None
                elif res_3b == "残塁":
                    r3_next = "3b"

            if quick_res in ["四球", "死球"]:
                r1_next = "2b" if cur_1b_name else None
                r2_next = "3b" if (cur_2b_name and cur_1b_name) else ("2b" if cur_2b_name else None)
                r3_next = None if (cur_3b_name and cur_2b_name and cur_1b_name) else ("3b" if cur_3b_name else None)

            b_next = None
            if quick_res in ["単打", "四球", "死球", "失策(ゴロ)", "失策(フライ)", "野選", "打撃妨害", "振り逃げ三振"]:
                b_next = "1b"
            elif quick_res == "二塁打":
                b_next = "2b"
            elif quick_res == "三塁打":
                b_next = "3b"
            elif quick_res == "併殺打" and dp_runner_outs >= 2:
                b_next = "1b"

            next_runners = {"1b": None, "2b": None, "3b": None}

            def clean_and_match(name_str):
                if not name_str: return None
                return next((p for p in player_options if p == name_str or p.split(" (")[0].strip() == name_str.split(" (")[0].strip()), name_str)

            clean_batter = clean_and_match(target_batter_name)

            if r1_next and cur_1b_name: next_runners[r1_next] = clean_and_match(cur_1b_name)
            if r2_next and cur_2b_name: next_runners[r2_next] = clean_and_match(cur_2b_name)
            if r3_next and cur_3b_name: next_runners[r3_next] = clean_and_match(cur_3b_name)
            
            if b_next and target_batter_name and (quick_res != "併殺打" or dp_runner_outs >= 2):
                next_runners[b_next] = clean_batter

            seen_players = set()
            for base in ["1b", "2b", "3b"]:
                p_name = next_runners[base]
                if p_name:
                    if p_name in seen_players:
                        next_runners[base] = None
                    else:
                        seen_players.add(p_name)

            st.session_state["persistent_runners"] = next_runners

        if rows_to_add:
            current_max_id = int(pd.to_numeric(df_batting["ID"], errors="coerce").fillna(0).max()) if not df_batting.empty and "ID" in df_batting.columns else 0
            added_ids = []
            for r in rows_to_add:
                current_max_id += 1
                r["ID"] = current_max_id
                added_ids.append(current_max_id)

            new_df_to_append = pd.DataFrame(rows_to_add)
            updated_full_df = pd.concat([df_batting, new_df_to_append], ignore_index=True)
            
            for col in TARGET_COLUMNS:
                if col not in updated_full_df.columns:
                    updated_full_df[col] = 0 if col in ["ID", "打点", "自責点", "球数", "ストライク", "ファールボール", "ボール"] else ""

            df_to_save = updated_full_df[TARGET_COLUMNS].copy()

            try:
                target_url = str(st.session_state.get("my_spreadsheet_url", SPREADSHEET_URL)).strip() or SPREADSHEET_URL

                with st.spinner("データを保存しています..."):
                    update_sheet_with_retry(conn, target_url, ws_batting, df_to_save)

                if "日付" in updated_full_df.columns:
                    updated_full_df["Year"] = pd.to_datetime(updated_full_df["日付"], errors="coerce").dt.strftime("%Y").fillna("不明")

                st.session_state["cached_df_batting"] = updated_full_df
                st.session_state[cache_key] = updated_full_df
                st.session_state["last_added_ids_batting"] = added_ids
                clear_game_data_cache()

                # ★ 保存成功後にラインアップ状態を確定更新
                for idx_u, info_u in pending_lineup_updates.items():
                    st.session_state.setdefault("lineup_states", {})[idx_u] = info_u
                if pending_dh_pitcher_update is not None:
                    st.session_state["dh_pitcher_name_state"] = pending_dh_pitcher_update
                
                # ⭕ 直接の代入を削除し、カウンターを加算して更新
                next_counter = curr_counter + 1
                st.session_state["quick_clear_counter"] = next_counter

                keys_to_clear = [k for k in list(st.session_state.keys()) if any(k.startswith(p) for p in [
                    "runner_1b_", "runner_2b_", "runner_3b_"
                ])]
                for k in keys_to_clear:
                    del st.session_state[k]

                is_pa_completed = bool(quick_res and quick_res in PA_RESULTS)
                # 💡 打席未完了であっても、3アウト（チェンジ）になった場合やOFF時はカウントを引き継がない
                if enable_pitch_count and not is_pa_completed and not is_change:
                    st.session_state[f"b_count_{next_counter}"] = ball_count_val
                    st.session_state[f"s_count_{next_counter}"] = strike_count_val
                    st.session_state[f"f_count_{next_counter}"] = foul_count_val
                    st.session_state[f"pitch_count_{next_counter}"] = pitch_count_val

                st.success("登録しました！")
                st.rerun()
            except Exception as e:
                st.error(f"保存に失敗しました: {e}")
        else:
            st.warning("登録する内容がありません。打席結果やスタメンを入力してください。")

    this_year = datetime.datetime.now().year
    if not df_batting.empty and "日付" in df_batting.columns:
        b_dt = pd.to_datetime(df_batting["日付"], errors="coerce")
        df_this_season = df_batting[b_dt.dt.year == this_year].copy()
    else:
        df_this_season = pd.DataFrame()

    current_inn_val = st.session_state.get("persistent_inn", f"1回{b_inning_suffix}")
    
    if current_inn_val.endswith(b_inning_suffix) and not today_batting_df.empty and "イニング" in today_batting_df.columns:
        inn_df_check = today_batting_df[today_batting_df["イニング"] == current_inn_val]
        total_outs = calculate_outs(inn_df_check)

        if total_outs >= 3:
            next_inn = get_next_inning_with_suffix(current_inn_val, b_inning_suffix, inn_list)
            if next_inn != current_inn_val:
                current_inn_val = next_inn
                st.session_state["persistent_inn"] = current_inn_val

    @st.fragment
    def batting_input_fragment():
        curr_counter = st.session_state.get("quick_clear_counter", 0)
        
        c_sub1, c_sub2 = st.columns([3, 2])
        with c_sub1:
            submitted = st.button("スコア登録実行", type="primary", width="stretch", key="submit_batting_action")
        with c_sub2:
            undo_submitted = st.button("↺ 直近の登録を取り消す", type="secondary", width="stretch", key="undo_batting_action", help="直前に登録した打撃スコアデータを取り消して登録前の状態に戻します")

        if st.session_state.get("batting_error_msg"):
            st.error(st.session_state["batting_error_msg"])
            st.session_state["batting_error_msg"] = None

        if undo_submitted:
            undo_last_batting_entry(df_batting, selected_date_str, opp_team, match_type, ws_batting, conn, cache_key)

        # イニング選択とBSO・球数インジケーターのカラム比率を微調整 (1.3 : 3.7)
        c_inn, c_outs = st.columns([1.3, 3.7])

        with c_inn:
            try:
                def_inn_ix = inn_list.index(current_inn_val)
            except (ValueError, TypeError):
                def_inn_ix = 0

            curr_inn = st.selectbox(
                "イニング選択",
                inn_list,
                index=def_inn_ix,
                key=f"b_select_inn_{curr_counter}",
                label_visibility="collapsed",
            )
            st.session_state["persistent_inn"] = curr_inn

            # 📍 打順調整（オフセット）をイニング選択の下（空スペース）にコンパクト埋め込み
            offset_val = st.session_state.get('batter_offset', 0)
            st.markdown(
                f"<div style='font-size:12px; font-weight:bold; color:#555; height:22px; line-height:22px; text-align:center;'>"
                f"📍 打順調整 ({offset_val})</div>", 
                unsafe_allow_html=True
            )
            
            adj_c1, adj_c2, adj_c3 = st.columns([1, 1, 1])
            with adj_c1:
                if st.button("◀", key=f"btn_adj_prev_{curr_counter}", width="stretch", help="打順を1つ戻す"):
                    st.session_state["batter_offset"] = offset_val - 1
                    st.rerun()
            with adj_c2:
                if st.button("🔄", key=f"btn_adj_reset_{curr_counter}", width="stretch", help="打順オフセットをリセット"):
                    st.session_state["batter_offset"] = 0
                    st.rerun()
            with adj_c3:
                if st.button("▶", key=f"btn_adj_next_{curr_counter}", width="stretch", help="打順を1つ進める"):
                    st.session_state["batter_offset"] = offset_val + 1
                    st.rerun()
        
        with c_outs:
            disp_outs = 0
            if not today_batting_df.empty and "イニング" in today_batting_df.columns:
                inn_df = today_batting_df[today_batting_df["イニング"] == curr_inn]
                disp_outs = calculate_outs(inn_df) % 3

            toggle_b_key = f"toggle_b_pitch_count_{curr_counter}"
            persisted_enable = st.session_state.get("persistent_enable_pitch_count", True)
            st.session_state[toggle_b_key] = persisted_enable
            if not persisted_enable:
                st.session_state[f"b_count_{curr_counter}"] = 0
                st.session_state[f"s_count_{curr_counter}"] = 0
                st.session_state[f"f_count_{curr_counter}"] = 0
                st.session_state[f"pitch_count_{curr_counter}"] = 0

            def _sync_b_pitch_toggle():
                val = st.session_state.get(toggle_b_key, True)
                st.session_state["persistent_enable_pitch_count"] = val
                if not val:
                    st.session_state[f"b_count_{curr_counter}"] = 0
                    st.session_state[f"s_count_{curr_counter}"] = 0
                    st.session_state[f"f_count_{curr_counter}"] = 0
                    st.session_state[f"pitch_count_{curr_counter}"] = 0

            bso_col_left, bso_col_right = st.columns([2.5, 1.2], vertical_alignment="center")
            with bso_col_right:
                enable_pitch_count = st.toggle(
                    "ボールカウント・球数を登録する",
                    key=toggle_b_key,
                    on_change=_sync_b_pitch_toggle,
                    help="OFFにするとBSF・球数の記録を無効にし、打席結果に伴う1球追加も行いません。"
                )

            b_cnt = st.session_state.get(f"b_count_{curr_counter}", 0)
            s_cnt = st.session_state.get(f"s_count_{curr_counter}", 0)
            p_cnt = st.session_state.get(f"pitch_count_{curr_counter}", 0)

            with bso_col_left:
                st.markdown(render_bso_indicator(disp_outs, b_cnt, s_cnt, p_cnt, show_count=enable_pitch_count), unsafe_allow_html=True)

            if enable_pitch_count:
                b_col1, b_col2, b_col3, b_col4 = st.columns([1.1, 1.1, 1.1, 0.8])

                with b_col1:
                    st.markdown("<div style='font-size:12px; font-weight:bold; text-align:center; color:#22c55e; height:22px; line-height:22px;'>🟢 ボール</div>", unsafe_allow_html=True)
                    bc1, bc2 = st.columns(2)
                    with bc1:
                        if st.button("➖", key=f"btn_b_sub_{curr_counter}", width="stretch", disabled=(b_cnt <= 0)):
                            st.session_state[f"pitch_count_{curr_counter}"] = max(0, p_cnt - 1)
                            st.session_state[f"b_count_{curr_counter}"] = max(0, b_cnt - 1)
                            st.rerun()
                    with bc2:
                        if st.button("➕", key=f"btn_b_add_{curr_counter}", width="stretch", disabled=(b_cnt >= 3)):
                            if b_cnt < 3:
                                st.session_state[f"pitch_count_{curr_counter}"] = p_cnt + 1
                                st.session_state[f"b_count_{curr_counter}"] = b_cnt + 1
                            st.rerun()

                with b_col2:
                    st.markdown("<div style='font-size:12px; font-weight:bold; text-align:center; color:#eab308; height:22px; line-height:22px;'>🟡 ストライク</div>", unsafe_allow_html=True)
                    sc1, sc2 = st.columns(2)
                    with sc1:
                        if st.button("➖", key=f"btn_s_sub_{curr_counter}", width="stretch", disabled=(s_cnt <= 0)):
                            st.session_state[f"pitch_count_{curr_counter}"] = max(0, p_cnt - 1)
                            st.session_state[f"s_count_{curr_counter}"] = max(0, s_cnt - 1)
                            st.rerun()
                    with sc2:
                        if st.button("➕", key=f"btn_s_add_{curr_counter}", width="stretch", disabled=(s_cnt >= 2)):
                            if s_cnt < 2:
                                st.session_state[f"pitch_count_{curr_counter}"] = p_cnt + 1
                                st.session_state[f"s_count_{curr_counter}"] = s_cnt + 1
                            st.rerun()

                f_cnt = st.session_state.get(f"f_count_{curr_counter}", 0)

                with b_col3:
                    st.markdown("<div style='font-size:12px; font-weight:bold; text-align:center; color:#6b7280; height:22px; line-height:22px;'>⚪ ファール</div>", unsafe_allow_html=True)
                    fc1, fc2 = st.columns(2)
                    with fc1:
                        if st.button("➖", key=f"btn_f_sub_{curr_counter}", width="stretch", disabled=(f_cnt <= 0)):
                            st.session_state[f"pitch_count_{curr_counter}"] = max(0, p_cnt - 1)
                            st.session_state[f"f_count_{curr_counter}"] = max(0, f_cnt - 1)
                            st.rerun()
                    with fc2:
                        if st.button("➕", key=f"btn_f_add_{curr_counter}", width="stretch"):
                            st.session_state[f"pitch_count_{curr_counter}"] = p_cnt + 1
                            st.session_state[f"f_count_{curr_counter}"] = f_cnt + 1
                            if s_cnt < 2:
                                st.session_state[f"s_count_{curr_counter}"] = s_cnt + 1
                            st.rerun()

                with b_col4:
                    st.markdown("<div style='font-size:12px; font-weight:bold; text-align:center; color:#374151; height:22px; line-height:22px;'>リセット</div>", unsafe_allow_html=True)
                    if st.button("🔄", key=f"btn_reset_bso_{curr_counter}", width="stretch"):
                        st.session_state[f"b_count_{curr_counter}"] = 0
                        st.session_state[f"s_count_{curr_counter}"] = 0
                        st.session_state[f"f_count_{curr_counter}"] = 0
                        st.session_state[f"pitch_count_{curr_counter}"] = 0
                        st.rerun()

        active_orders = 9
        display_count = st.session_state.get("display_order_count", 9)
        for idx_check in range(display_count - 1, -1, -1):
            if st.session_state.get(f"sn{idx_check}"):
                active_orders = idx_check + 1
                break

        valid_pa_df = today_batting_df[today_batting_df["結果"].astype(str).isin(PA_RESULTS)] if not today_batting_df.empty else pd.DataFrame()
        total_pa_count = len(valid_pa_df)

        current_batter_index = (total_pa_count + st.session_state.get("batter_offset", 0)) % active_orders
        current_order_num = current_batter_index + 1
        
        raw_batter_name = st.session_state.get(f"sn{current_batter_index}", "")
        formatted_batter_name = local_fmt(raw_batter_name) if raw_batter_name else "（未設定）"

        batting_results = ["凡退(ゴロ)", "凡退(フライ)", "単打", "二塁打", "三塁打", "本塁打", "三振", "四球", "死球", "犠打(ゴロ)", "犠打(フライ)", "犠飛", 
                           "失策(ゴロ)", "失策(フライ)", "野選", "併殺打", "三重殺", "振り逃げ三振", "打撃妨害"]

        q_cols = [4.0, 5.0]
        qc = st.columns(q_cols)

        with qc[0]:
            st.markdown(f"""
            <div style="background-color: #f8f9fa; padding: 0px 12px; border-radius: 8px; border-left: 8px solid #ff4b4b; height: 50px; display: flex; align-items: center; justify-content: flex-start; gap: 10px; box-sizing: border-box;">
                <span style="color: #555; font-weight: bold; white-space: nowrap;">📍 打順</span>
                <span style="color: #111; font-weight: bold; white-space: nowrap;">{current_order_num}番</span>
                <span style="color: #ff4b4b; font-weight: bold; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;">{formatted_batter_name}</span>
            </div>
            """, unsafe_allow_html=True)

        with qc[1]:
            # ⭕ カウンター付きキーから安全に値を取得
            current_res = st.session_state.get(f"quick_sr_{curr_counter}")
            current_dirs = st.session_state.get(f"quick_sd_{curr_counter}", [])
            current_ef = st.session_state.get(f"quick_ef_{curr_counter}")
            current_rbi = st.session_state.get(f"quick_si_{curr_counter}")
            current_er = st.session_state.get(f"quick_er_{curr_counter}")
            
            res_label = f" 🟢 {current_res}" if current_res else ""
            dir_label = f" ({''.join(current_dirs)})" if current_dirs else ""
            ef_label = f" [E:{current_ef}]" if current_ef else ""
            rbi_label = f" [打点{current_rbi}]" if current_rbi is not None else ""
            er_label = f" [自責{current_er}]" if current_er is not None else ""
            
            summary_btn_label = f"打席結果{res_label}{dir_label}{ef_label}{rbi_label}{er_label} 🔽"
            
            with st.popover(summary_btn_label, width="stretch"):

                st.markdown("##### ⚾ 打席結果を選択")
                # ⭕ key に _{curr_counter} を組み合わせる
                st.pills("打席結果", batting_results, key=f"quick_sr_{curr_counter}", label_visibility="collapsed")

                st.markdown("---")
                # 📍 打球方向 と エラー野手 を横並び（2列）配置
                c_dir, c_ef = st.columns(2)
                with c_dir:
                    st.markdown("##### ⚾ 打球方向・送球経路（複数可）")
                    dir_options = ["投", "捕", "一", "二", "三", "遊", "左", "中", "右"]
                    st.pills("打球方向", dir_options, selection_mode="multi", key=f"quick_sd_{curr_counter}", label_visibility="collapsed")

                with c_ef:
                    st.markdown("##### ⚠️ エラー野手（エラー時）")
                    ef_options = ["投", "捕", "一", "二", "三", "遊", "左", "中", "右"]
                    st.pills("エラー野手", ef_options, key=f"quick_ef_{curr_counter}", label_visibility="collapsed")

                st.markdown("---")
                c_rbi, c_er = st.columns(2)
                with c_rbi:
                    st.markdown("##### ⚾ 打点 (0〜4)")
                    rbi_options = [0, 1, 2, 3, 4]
                    st.pills("打点", rbi_options, key=f"quick_si_{curr_counter}", label_visibility="collapsed")
                with c_er:
                    st.markdown("##### ⚾ 自責点 (0〜4)")
                    er_options = [0, 1, 2, 3, 4]
                    st.pills("自責点", er_options, key=f"quick_er_{curr_counter}", label_visibility="collapsed")

                st.markdown("---")
                # ⭕ 直接の代入を避け、カウンターを加算して新しいキーを呼び出すことで安全に初期化
                if st.button("🔄 入力をすべてクリア", width="stretch", key=f"clear_btn_batting_quick_{curr_counter}"):
                    st.session_state["quick_clear_counter"] = curr_counter + 1
                    st.session_state["persistent_runners"] = {"1b": None, "2b": None, "3b": None}
                    st.rerun()

        st.divider()

        p_runners = st.session_state.get("persistent_runners", {"1b": None, "2b": None, "3b": None})

        # ◯ カウンター付きキーで初期化
        for b_key in ["1b", "2b", "3b"]:
            curr_r_key = f"runner_{b_key}_{curr_counter}"
            if curr_r_key not in st.session_state:
                st.session_state[curr_r_key] = p_runners.get(b_key)

        # 🏃 走者状況
        st.markdown("##### 🏃 走者状況")

        # 走塁結果・処理野手の選択肢オプションを定義
        r1_res_options = ["進塁1", "進塁2", "得点", "走塁死", "盗塁", "盗塁死", "牽制死", "併殺死", "残塁"]
        r2_res_options = ["進塁1", "進塁2", "得点", "走塁死", "盗塁", "盗塁死", "牽制死", "併殺死", "残塁"]
        r3_res_options = ["得点", "走塁死", "盗塁", "盗塁死", "牽制死", "併殺死", "残塁"]
        out_fielder_options = ["投", "捕", "一", "二", "三", "遊", "左", "中", "右"]

        active_player_options = list(player_options) if 'player_options' in locals() else ["なし"]
        for b_key in ["1b", "2b", "3b"]:
            r_val = st.session_state.get(f"runner_{b_key}_{curr_counter}")
            if r_val and r_val not in active_player_options and r_val not in ["なし", "None", "nan", ""]:
                active_player_options.append(r_val)

        r_cols = st.columns(3)

        # 3塁走者
        with r_cols[0]:
            st.markdown("<div style='text-align:center; font-weight:bold; background:#e0ebff; padding:2px; border-radius:4px;'>3塁</div>", unsafe_allow_html=True)
            
            r3_name_raw = st.session_state.get(f"runner_3b_{curr_counter}", "")
            r3_label = f"🟢 {local_fmt(r3_name_raw)} 🔽" if r3_name_raw else "選手選択 🔽"
            with st.popover(r3_label, width="stretch"):
                st.markdown("##### 3塁走者を選択")
                st.pills("3塁選手", active_player_options, format_func=local_fmt, key=f"runner_3b_{curr_counter}", label_visibility="collapsed")
                
            r3_res = st.session_state.get(f"runner_3b_res_{curr_counter}")
            r3_f = st.session_state.get(f"runner_3b_fielder_{curr_counter}")
            r3_reason = st.session_state.get(f"runner_3b_reason_{curr_counter}")
            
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
                cur_r3_res = st.pills("3塁結果ピル", r3_res_options, key=f"runner_3b_res_{curr_counter}", label_visibility="collapsed")
                if cur_r3_res in ["走塁死", "盗塁死", "牽制死", "併殺死"]:
                    st.markdown("---")
                    st.markdown("##### 🎯 処理野手（補殺）を選択")
                    st.pills("3塁処理野手ピル", out_fielder_options, key=f"runner_3b_fielder_{curr_counter}", label_visibility="collapsed")
                elif cur_r3_res in ["進塁1", "進塁2", "得点", "進塁"]:
                    st.markdown("---")
                    st.markdown("##### ⚾ 理由（任意）を選択")
                    cur_r3_reason = st.pills("3塁理由ピル", ["暴投", "捕逸", "悪送球", "落球"], key=f"runner_3b_reason_{curr_counter}", label_visibility="collapsed")
                    
                    if cur_r3_reason in ["悪送球", "落球"]:
                        st.markdown("---")
                        st.markdown(f"##### 🎯 対象野手（{cur_r3_reason}）を選択")
                        st.pills("3塁処理野手ピル", out_fielder_options, key=f"runner_3b_fielder_{curr_counter}", label_visibility="collapsed")

        # 2塁走者
        with r_cols[1]:
            st.markdown("<div style='text-align:center; font-weight:bold; background:#e0ebff; padding:2px; border-radius:4px;'>2塁</div>", unsafe_allow_html=True)
            
            r2_name_raw = st.session_state.get(f"runner_2b_{curr_counter}", "")
            r2_label = f"🟢 {local_fmt(r2_name_raw)} 🔽" if r2_name_raw else "選手選択 🔽"
            with st.popover(r2_label, width="stretch"):
                st.markdown("##### 2塁走者を選択")
                st.pills("2塁選手", active_player_options, format_func=local_fmt, key=f"runner_2b_{curr_counter}", label_visibility="collapsed")
                
            r2_res = st.session_state.get(f"runner_2b_res_{curr_counter}")
            r2_f = st.session_state.get(f"runner_2b_fielder_{curr_counter}")
            r2_reason = st.session_state.get(f"runner_2b_reason_{curr_counter}")
            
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
                cur_r2_res = st.pills("2塁結果ピル", r2_res_options, key=f"runner_2b_res_{curr_counter}", label_visibility="collapsed")
                if cur_r2_res in ["走塁死", "盗塁死", "牽制死", "併殺死"]:
                    st.markdown("---")
                    st.markdown("##### 🎯 処理野手（補殺）を選択")
                    st.pills("2塁処理野手ピル", out_fielder_options, key=f"runner_2b_fielder_{curr_counter}", label_visibility="collapsed")
                elif cur_r2_res in ["進塁1", "進塁2", "得点", "進塁"]:
                    st.markdown("---")
                    st.markdown("##### ⚾ 理由（任意）を選択")
                    cur_r2_reason = st.pills("2塁理由ピル", ["暴投", "捕逸", "悪送球", "落球"], key=f"runner_2b_reason_{curr_counter}", label_visibility="collapsed")
                    
                    if cur_r2_reason in ["悪送球", "落球"]:
                        st.markdown("---")
                        st.markdown(f"##### 🎯 対象野手（{cur_r2_reason}）を選択")
                        st.pills("2塁処理野手ピル", out_fielder_options, key=f"runner_2b_fielder_{curr_counter}", label_visibility="collapsed")

        # 1塁走者
        with r_cols[2]:
            st.markdown("<div style='text-align:center; font-weight:bold; background:#e0ebff; padding:2px; border-radius:4px;'>1塁</div>", unsafe_allow_html=True)
            
            r1_name_raw = st.session_state.get(f"runner_1b_{curr_counter}", "")
            r1_label = f"🟢 {local_fmt(r1_name_raw)} 🔽" if r1_name_raw else "選手選択 🔽"
            with st.popover(r1_label, width="stretch"):
                st.markdown("##### 1塁走者を選択")
                st.pills("1塁選手", active_player_options, format_func=local_fmt, key=f"runner_1b_{curr_counter}", label_visibility="collapsed")
                
            r1_res = st.session_state.get(f"runner_1b_res_{curr_counter}")
            r1_f = st.session_state.get(f"runner_1b_fielder_{curr_counter}")
            r1_reason = st.session_state.get(f"runner_1b_reason_{curr_counter}")
            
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
                cur_r1_res = st.pills("1塁結果ピル", r1_res_options, key=f"runner_1b_res_{curr_counter}", label_visibility="collapsed")
                if cur_r1_res in ["走塁死", "盗塁死", "牽制死", "併殺死"]:
                    st.markdown("---")
                    st.markdown("##### 🎯 処理野手（補殺）を選択")
                    st.pills("1塁処理野手ピル", out_fielder_options, key=f"runner_1b_fielder_{curr_counter}", label_visibility="collapsed")
                elif cur_r1_res in ["進塁1", "進塁2", "得点", "進塁"]:
                    st.markdown("---")
                    st.markdown("##### ⚾ 理由（任意）を選択")
                    cur_r1_reason = st.pills("1塁理由ピル", ["暴投", "捕逸", "悪送球", "落球"], key=f"runner_1b_reason_{curr_counter}", label_visibility="collapsed")
                    
                    if cur_r1_reason in ["悪送球", "落球"]:
                        st.markdown("---")
                        st.markdown(f"##### 🎯 対象野手（{cur_r1_reason}）を選択")
                        st.pills("1塁処理野手ピル", out_fielder_options, key=f"runner_1b_fielder_{curr_counter}", label_visibility="collapsed")

        st.divider()

        # --- 打順・守備入力リスト ---
        for i in range(display_count):
            pos_key = f"sp{i}"
            name_key = f"sn{i}"
            
            with st.container(border=True):
                c_row = st.columns([0.8, 2.5, 3.5, 5.2])
                
                with c_row[0]:
                    st.markdown(f"<div style='text-align:center; font-size:16px; font-weight:bold; padding-top:10px;'>{i+1}</div>", unsafe_allow_html=True)

                with c_row[1]:
                    cur_pos = st.session_state.get(pos_key, "")
                    pos_btn_label = f"🟢 {cur_pos} 🔽" if cur_pos and cur_pos != "－" else "守備選択 🔽"
                    with st.popover(pos_btn_label, width="stretch"):
                        st.markdown(f"##### {i+1}番 守備位置を選択")
                        st.pills(f"守備ピル {i}", pos_options, key=pos_key, label_visibility="collapsed")
                
                with c_row[2]:
                    cur_name_raw = st.session_state.get(name_key, "")
                    formatted_cur_name = f"🟢 {local_fmt(cur_name_raw)} 🔽" if cur_name_raw else "選手選択 🔽"
                    with st.popover(formatted_cur_name, width="stretch"):
                        st.markdown(f"##### {i+1}番 選手を選択")
                        st.pills(f"選手ピル {i}", player_options, format_func=local_fmt, key=name_key, label_visibility="collapsed")
                
                with c_row[3]:
                    sel_p_name_raw = st.session_state.get(name_key)
                    history_text = ""
                    if sel_p_name_raw:
                        clean_name = sel_p_name_raw.split(" (")[0].strip()
                        if clean_name in player_history_dict:
                            history_text = player_history_dict[clean_name]
                    st.markdown(f"<div style='font-size:15px; line-height:1.4; padding-top:6px; color:#444; overflow-x:auto; white-space:nowrap;'>{history_text}</div>", unsafe_allow_html=True)

        with st.container(border=True):
            c_dh_row = st.columns([0.8, 2.5, 3.5, 5.2])
            with c_dh_row[0]:
                st.markdown("<div style='text-align:center; font-size:16px; font-weight:bold; padding-top:10px;'>投</div>", unsafe_allow_html=True)
            with c_dh_row[1]:
                st.markdown("<div style='text-align:center; font-size:14px; font-weight:bold; padding-top:10px; color:#4f46e5;'>🟢 投 (DH時)</div>", unsafe_allow_html=True)
            with c_dh_row[2]:
                cur_dh_p_raw = st.session_state.get("sn_dh_pitcher", "")
                formatted_dh_p = f"🟢 {local_fmt(cur_dh_p_raw)} 🔽" if cur_dh_p_raw else "投手選択 (DH時) 🔽"
                with st.popover(formatted_dh_p, width="stretch"):
                    st.markdown("##### ⚾ DH時の投手を選択")
                    st.pills("DH投手ピル", player_options, format_func=local_fmt, key="sn_dh_pitcher", label_visibility="collapsed")
            with c_dh_row[3]:
                st.markdown("<div style='font-size:13px; color:#6b7280; padding-top:10px;'>※ DH制で打順に入らない投手を設定（打席は回りません）</div>", unsafe_allow_html=True)

        # ★ スコア登録実行ボタン押下時のバリデーション＆処理実行
        if submitted:
            st.session_state["batting_error_msg"] = None
            
            # ⭕ カウンター付きキーを参照するように変更
            quick_res = st.session_state.get(f"quick_sr_{curr_counter}")
            quick_dirs = st.session_state.get(f"quick_sd_{curr_counter}", [])
            quick_ef = st.session_state.get(f"quick_ef_{curr_counter}")
            
            cur_1b_runner_name = get_clean_runner(st.session_state.get(f"runner_1b_{curr_counter}"))
            cur_2b_runner_name = get_clean_runner(st.session_state.get(f"runner_2b_{curr_counter}"))
            cur_3b_runner_name = get_clean_runner(st.session_state.get(f"runner_3b_{curr_counter}"))

            cur_1b = cur_1b_runner_name is not None
            cur_2b = cur_2b_runner_name is not None
            cur_3b = cur_3b_runner_name is not None

            res_1b = st.session_state.get(f"runner_1b_res_{curr_counter}")
            res_2b = st.session_state.get(f"runner_2b_res_{curr_counter}")
            res_3b = st.session_state.get(f"runner_3b_res_{curr_counter}")

            # ★ スタメンや交代・メンバーの変更があるかチェックするフラグを追加
            has_lineup_change = False
            
            # スタメン未登録かつ名前が選択されているか確認
            has_today_lineup = False
            if not today_batting_df.empty and "イニング" in today_batting_df.columns and "結果" in today_batting_df.columns:
                starter_check = today_batting_df[
                    (today_batting_df["イニング"].astype(str) == "試合前") &
                    (today_batting_df["結果"].astype(str) == "スタメン")
                ]
                if not starter_check.empty:
                    has_today_lineup = True

            if not has_today_lineup:
                for idx_check in range(st.session_state.get("display_order_count", 9)):
                    if st.session_state.get(f"sn{idx_check}"):
                        has_lineup_change = True
                        break
                if not has_lineup_change and st.session_state.get("sn_dh_pitcher"):
                    has_lineup_change = True
            else:
                for idx_check in range(st.session_state.get("display_order_count", 9)):
                    sn_val = st.session_state.get(f"sn{idx_check}")
                    sp_val = st.session_state.get(f"sp{idx_check}")
                    prev_state = st.session_state.get("lineup_states", {}).get(idx_check, {})
                    prev_name = prev_state.get("name", "")
                    prev_pos = prev_state.get("pos", "")
                    if sn_val:
                        clean_sn = sn_val.split(" (")[0].strip()
                        cur_sp = sp_val if sp_val else "－"
                        if (prev_name and clean_sn != prev_name) or (prev_name == clean_sn and prev_pos and prev_pos != cur_sp):
                            has_lineup_change = True
                            break
                if not has_lineup_change:
                    dh_p_val = st.session_state.get("sn_dh_pitcher")
                    prev_dh_p = st.session_state.get("dh_pitcher_name_state", "")
                    if dh_p_val and dh_p_val.split(" (")[0].strip() != prev_dh_p:
                        has_lineup_change = True

            require_dir_results = [
                "凡退(ゴロ)", "凡退(フライ)", "単打", "二塁打", "三塁打", "本塁打",
                "犠打(ゴロ)", "犠打(フライ)", "犠飛", "失策(ゴロ)", "失策(フライ)",
                "野選", "併殺打", "三重殺"
            ]

            must_advance_results = [
                "単打", "二塁打", "三塁打", 
                "失策(ゴロ)", "失策(フライ)", "野選", "打撃妨害", "振り逃げ三振"
            ]

            has_runner = cur_1b or cur_2b or cur_3b
            has_dp_out_runner = any(r in ["併殺死", "走塁死"] for r in [res_1b, res_2b, res_3b])

            if quick_res == "併殺打" and not has_runner:
                st.session_state["batting_error_msg"] = "⚠️ 併殺打を登録するには、ランナーが1人以上必要です。"
                st.rerun()
            elif quick_res == "併殺打" and not has_dp_out_runner:
                st.session_state["batting_error_msg"] = "⚠️ 併殺打が選択されています。アウトになった走者の走塁結果に「併殺死」を選択してください。"
                st.rerun()
            # ★ and not has_lineup_change 条件を追加（打席結果も走塁結果も空でも、スタメン/メンバー変更があれば通す）
            elif not quick_res and not (res_1b or res_2b or res_3b) and not has_lineup_change:
                st.session_state["batting_error_msg"] = "⚠️ 登録する内容（打席結果・走塁結果・メンバー変更等）を選択してください。"
                st.rerun()
            elif quick_res and quick_res in require_dir_results and not quick_dirs:
                st.session_state["batting_error_msg"] = f"⚠️ 「{quick_res}」を登録するには、打球方向を選択してください。"
                st.rerun()
            elif quick_res and quick_res in ["失策(ゴロ)", "失策(フライ)"] and not quick_ef:
                st.session_state["batting_error_msg"] = f"⚠️ 「{quick_res}」を登録するには、エラー野手を選択してください。"
                st.rerun()
            elif quick_res == "野選" and ((cur_1b and not res_1b) or (cur_2b and not res_2b) or (cur_3b and not res_3b)):
                st.session_state["batting_error_msg"] = "⚠️ 野選が選択されています。ランナーの走塁結果（得点・進塁・走塁死）を選択してください。"
                st.rerun()
            elif cur_1b and quick_res in must_advance_results and not res_1b:
                st.session_state["batting_error_msg"] = "⚠️ 1塁走者がいます。走塁結果を選択してください。"
                st.rerun()
            elif cur_2b and quick_res in must_advance_results and not res_2b:
                st.session_state["batting_error_msg"] = "⚠️ 2塁走者がいます。走塁結果を選択してください。"
                st.rerun()
            elif cur_3b and quick_res in must_advance_results and not res_3b:
                st.session_state["batting_error_msg"] = "⚠️ 3塁走者がいます。走塁結果を選択してください。"
                st.rerun()
            else:
                submit_everything(curr_inn)

    batting_input_fragment()

    with st.expander(" 🚌 ベンチ入りメンバー", expanded=True):
        selected_bench = st.multiselect("ベンチメンバー", ALL_PLAYERS, default=st.session_state.get("persistent_bench", []), key="bench_selection_widget", format_func=local_fmt)
        st.session_state["persistent_bench"] = selected_bench

    st.divider()
    col_disp1, col_disp2, col_disp3 = st.columns([2.0, 1.0, 1.0])
    with col_disp1:
        st.markdown(f"<div style='font-weight:bold; font-size:16px; line-height:2.4;'>👥 打順の表示人数: {st.session_state.get('display_order_count', 9)}人</div>", unsafe_allow_html=True)
    with col_disp2:
        if st.button("➖ 減らす", width="stretch"):
            if st.session_state["display_order_count"] > 9:
                st.session_state["display_order_count"] -= 1
                idx = st.session_state["display_order_count"]
                for k in [f"sn{idx}", f"sp{idx}", f"row_sr{idx}"]:
                    st.session_state.pop(k, None)
                st.rerun()
    with col_disp3:
        if st.button("➕ 追加 (最大20)", width="stretch"):
            if st.session_state["display_order_count"] < 20:
                st.session_state["display_order_count"] += 1
                st.rerun()