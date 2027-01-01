import pandas as pd
import streamlit as st
from config.settings import SPREADSHEET_URL
from utils.db import get_connection, read_sheet_with_retry

_PLAYER_COLUMNS = ["選手名", "背番号", "成績非表示", "オーダー非表示"]


def _get_target_url(spreadsheet_url=None) -> str:
    url = spreadsheet_url or st.session_state.get("my_spreadsheet_url", SPREADSHEET_URL)
    return str(url).strip()


# 解決済みURLを必ずキーにする（引数Noneと明示指定での二重キャッシュ・他チーム混線を防止）
@st.cache_data(ttl=600, show_spinner=False)
def _load_players_df_by_url(target_url: str) -> pd.DataFrame:
    conn = get_connection()
    df = read_sheet_with_retry(conn, target_url, "選手登録", ttl=0)
    if df is None or df.empty:
        return pd.DataFrame(columns=_PLAYER_COLUMNS)
    return df


def clear_players_cache():
    _load_players_df_by_url.clear()


def _load_players_df(spreadsheet_url=None) -> pd.DataFrame:
    target_url = _get_target_url(spreadsheet_url)
    fallback_key = f"_fallback_players::{target_url}"
    try:
        df = _load_players_df_by_url(target_url).copy()
        st.session_state[fallback_key] = df
        st.session_state["_players_load_ok"] = True
        return df
    except Exception:
        st.session_state["_players_load_ok"] = False
        if fallback_key in st.session_state:
            return st.session_state[fallback_key].copy()
        return pd.DataFrame(columns=_PLAYER_COLUMNS)


def _parse_bool(val):
    if pd.isna(val):
        return False
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return val == 1

    s = str(val).strip().lower()
    if s in ["false", "f", "no", "n", "0", "none", "nan", ""]:
        return False
    return s in ["true", "1", "yes", "t", "y", "checked", "on"]


def _fmt_num(num_val):
    if pd.isna(num_val) or str(num_val).strip() in ["nan", "None", ""]:
        return ""
    try:
        return str(int(float(num_val)))
    except Exception:
        return str(num_val).strip()


def _extract_lists(df):
    if df.empty or "選手名" not in df.columns:
        return [], {}

    valid_df = df.dropna(subset=["選手名"]).copy()
    valid_df["選手名"] = valid_df["選手名"].astype(str).str.strip()

    valid_df["オーダー非表示_bool"] = (
        valid_df["オーダー非表示"].apply(_parse_bool)
        if "オーダー非表示" in valid_df.columns
        else False
    )

    active_order_df = valid_df[~valid_df["オーダー非表示_bool"]]

    all_players = []
    player_numbers = {}
    for _, row in active_order_df.iterrows():
        name = row["選手名"]
        num = _fmt_num(row.get("背番号", ""))
        player_numbers[name] = num
        all_players.append(f"{name} ({num})" if num else name)

    return all_players, player_numbers


def get_active_players(spreadsheet_url=None):
    df = _load_players_df(spreadsheet_url=spreadsheet_url)
    return _extract_lists(df)


def get_stats_active_players(spreadsheet_url=None):
    df = _load_players_df(spreadsheet_url=spreadsheet_url)
    if df.empty or "選手名" not in df.columns:
        return [], {}

    valid_df = df.dropna(subset=["選手名"]).copy()
    valid_df["選手名"] = valid_df["選手名"].astype(str).str.strip()

    valid_df["成績非表示_bool"] = (
        valid_df["成績非表示"].apply(_parse_bool)
        if "成績非表示" in valid_df.columns
        else False
    )

    stats_df = valid_df[~valid_df["成績非表示_bool"]]
    stats_players = stats_df["選手名"].tolist()
    player_numbers = {
        row["選手名"]: _fmt_num(row.get("背番号", ""))
        for _, row in valid_df.iterrows()
    }

    return stats_players, player_numbers