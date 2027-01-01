import time
import pandas as pd
import streamlit as st
from config.settings import SPREADSHEET_URL, TARGET_COLUMNS
from streamlit_gsheets import GSheetsConnection


def get_connection():
    return st.connection("gsheets", type=GSheetsConnection)


def _normalize_url(spreadsheet_url=None) -> str:
    if spreadsheet_url is None or str(spreadsheet_url).strip() == "":
        return SPREADSHEET_URL
    return str(spreadsheet_url).strip()


def is_quota_error(exc: Exception) -> bool:
    msg = str(exc)
    return any(
        k in msg
        for k in ["429", "RESOURCE_EXHAUSTED", "RATE_LIMIT_EXCEEDED", "Quota exceeded"]
    )


def read_sheet_with_retry(
    conn,
    spreadsheet_url: str,
    worksheet: str,
    ttl=0,
    max_retries: int = 2,
) -> pd.DataFrame:
    """読み込み時の429一時超過に備えて1回だけ待機リトライする"""
    for attempt in range(max_retries):
        try:
            return conn.read(spreadsheet=spreadsheet_url, worksheet=worksheet, ttl=ttl)
        except Exception as e:
            if is_quota_error(e) and attempt < max_retries - 1:
                time.sleep(5 * (2 ** attempt))
                continue
            raise


def update_sheet_with_retry(
    conn,
    spreadsheet_url: str,
    worksheet: str,
    data: pd.DataFrame,
    max_retries: int = 3,
):
    """429（API制限超過）発生時に待機して自動リトライする保存関数"""
    for attempt in range(max_retries):
        try:
            conn.update(spreadsheet=spreadsheet_url, worksheet=worksheet, data=data)
            return
        except Exception as e:
            if is_quota_error(e) and attempt < max_retries - 1:
                wait_sec = 5 * (2 ** attempt)  # 5秒 → 10秒
                st.toast(
                    f"API制限に達したため、{wait_sec}秒後に再試行します ({attempt + 1}/{max_retries - 1})"
                )
                time.sleep(wait_sec)
                continue
            raise


# 内側を ttl=0 にすることで、.clear() 時に確実に再取得させつつ通常時は10分間API消費ゼロにする
# 通信エラーはそのまま送出させ、エラー結果がキャッシュされないようにする
@st.cache_data(ttl=600, show_spinner=False)
def _fetch_batting_data(spreadsheet_url: str) -> pd.DataFrame:
    conn = get_connection()
    data = read_sheet_with_retry(conn, spreadsheet_url, "打撃成績", ttl=0)
    if data is None or data.empty:
        return pd.DataFrame(columns=TARGET_COLUMNS + ["Year"])

    for col in TARGET_COLUMNS:
        if col not in data.columns:
            data[col] = (
                0
                if col in ["ID", "打点", "自責点", "球数", "ストライク", "ファールボール", "ボール"]
                else ""
            )

    data["日付"] = pd.to_datetime(data["日付"], errors="coerce")
    data["Year"] = data["日付"].dt.strftime("%Y").fillna("不明")
    data["日付"] = data["日付"].dt.date

    return data[TARGET_COLUMNS + ["Year"]].dropna(how="all")


@st.cache_data(ttl=600, show_spinner=False)
def _fetch_pitching_data(spreadsheet_url: str) -> pd.DataFrame:
    conn = get_connection()
    data = read_sheet_with_retry(conn, spreadsheet_url, "投手成績", ttl=0)
    if data is None or data.empty:
        return pd.DataFrame(columns=TARGET_COLUMNS + ["Year"])

    for col in TARGET_COLUMNS:
        if col not in data.columns:
            data[col] = (
                0
                if col in ["ID", "打点", "自責点", "球数", "ストライク", "ファールボール", "ボール"]
                else ""
            )

    data["投手名"] = data["投手名"].fillna("")
    data["日付"] = pd.to_datetime(data["日付"], errors="coerce")
    data["Year"] = data["日付"].dt.strftime("%Y").fillna("不明")
    data["日付"] = data["日付"].dt.date

    return data[TARGET_COLUMNS + ["Year"]].dropna(how="all")


def load_batting_data(spreadsheet_url=SPREADSHEET_URL) -> pd.DataFrame:
    target_url = _normalize_url(spreadsheet_url)
    fallback_key = f"_fallback_batting::{target_url}"
    try:
        df = _fetch_batting_data(target_url).copy()
        st.session_state[fallback_key] = df
        st.session_state["_batting_load_ok"] = True
        return df
    except Exception:
        st.session_state["_batting_load_ok"] = False
        if fallback_key in st.session_state:
            return st.session_state[fallback_key].copy()
        return pd.DataFrame(columns=TARGET_COLUMNS + ["Year"])


def load_pitching_data(spreadsheet_url=SPREADSHEET_URL) -> pd.DataFrame:
    target_url = _normalize_url(spreadsheet_url)
    fallback_key = f"_fallback_pitching::{target_url}"
    try:
        df = _fetch_pitching_data(target_url).copy()
        st.session_state[fallback_key] = df
        st.session_state["_pitching_load_ok"] = True
        return df
    except Exception:
        st.session_state["_pitching_load_ok"] = False
        if fallback_key in st.session_state:
            return st.session_state[fallback_key].copy()
        return pd.DataFrame(columns=TARGET_COLUMNS + ["Year"])


def clear_game_data_cache():
    _fetch_batting_data.clear()
    _fetch_pitching_data.clear()