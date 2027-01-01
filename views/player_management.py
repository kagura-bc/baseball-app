import re
import time
import pandas as pd
from config.settings import SPREADSHEET_URL
import streamlit as st
from utils.db import get_connection, read_sheet_with_retry, update_sheet_with_retry


@st.cache_data(ttl=600, show_spinner=False)
def _fetch_next_order(spreadsheet_url: str) -> pd.DataFrame:
  conn = get_connection()
  return read_sheet_with_retry(conn, spreadsheet_url, "次戦オーダー", ttl=0)


def show_player_management():
  st.title("👥 登録・管理")
  st.markdown(
      "選手、相手チーム、グラウンドの追加、情報の変更、非表示設定ができます。"
  )

  target_url = (
      str(st.session_state.get("my_spreadsheet_url", SPREADSHEET_URL)).strip()
      or SPREADSHEET_URL
  )
  conn = get_connection()

  tab_player, tab_opponent, tab_ground, tab_next_order = st.tabs([
      "👤 選手管理",
      "🏟️ 相手チーム管理",
      "📍 グラウンド管理",
      "📋 次戦オーダー",
  ])

  # ========================================================
  # Tab 1: 選手管理
  # ========================================================
  with tab_player:
    ws_name = "選手登録"

    try:
      df_players = conn.read(spreadsheet=target_url, worksheet=ws_name, ttl=0)
    except Exception:
      st.error(
          "「選手登録」シートが見つかりません。スプレッドシートをご確認ください。"
      )
      return

    for col in ["選手名", "背番号", "成績非表示", "オーダー非表示"]:
      if col not in df_players.columns:
        df_players[col] = None

    # 💡 空のシートでfloat型に判定されるのを防ぐ型変換ガード
    df_players["選手名"] = (
        df_players["選手名"].fillna("").astype(str).replace("nan", "")
    )
    df_players["背番号"] = (
        df_players["背番号"]
        .fillna("")
        .astype(str)
        .replace("nan", "")
        .replace("None", "")
        .str.replace(r"\.0$", "", regex=True)
    )
    df_players["成績非表示"] = (
        df_players["成績非表示"].fillna(False).astype(bool)
    )
    df_players["オーダー非表示"] = (
        df_players["オーダー非表示"].fillna(False).astype(bool)
    )
    # Tab 4（次戦オーダー）で再利用してAPI読み込み回数を節約
    df_players_for_order = df_players.copy()

    with st.form(key="add_player_form", clear_on_submit=True):
      st.subheader("➕ 新規選手の追加")
      col_name, col_num, col_btn = st.columns([2, 1, 1])
      with col_name:
        new_name = st.text_input("選手名", placeholder="例：山田 太郎")
      with col_num:
        new_num = st.text_input("背番号", placeholder="例：10")
      with col_btn:
        st.markdown(
            "<div style='height: 28px;'></div>", unsafe_allow_html=True
        )
        add_submitted = st.form_submit_button(
            "追加する", type="secondary", width="stretch"
        )

      if add_submitted:
        if new_name.strip():
          if (
              not df_players.empty
              and new_name.strip() in df_players["選手名"].values
          ):
            st.warning(f"「{new_name.strip()}」は既に登録されています。")
          else:
            new_row = pd.DataFrame([{
                "選手名": new_name.strip(),
                "背番号": new_num.strip(),
                "成績非表示": False,
                "オーダー非表示": False,
            }])
            updated_df = pd.concat([df_players, new_row], ignore_index=True)
            try:
              conn.update(
                  spreadsheet=target_url, worksheet=ws_name, data=updated_df
              )
              st.cache_data.clear()
              st.success(
                  f"✅ 選手「{new_name.strip()}」(背番号: {new_num.strip()})"
                  " を追加しました！"
              )
              import time

              time.sleep(1)
              st.rerun()
            except Exception as e:
              st.error(f"追加エラー: {e}")
        else:
          st.warning("選手名を入力してください。")

    st.divider()
    st.subheader("📋 選手一覧・編集・非表示設定")

    edited_df = st.data_editor(
        df_players,
        num_rows="dynamic",
        column_config={
            "選手名": st.column_config.TextColumn("選手名", required=True),
            "背番号": st.column_config.TextColumn("背番号"),
            "成績非表示": st.column_config.CheckboxColumn(
                "成績非表示",
                default=False,
                help="チェックを入れるとチーム成績等のランキングから消えます",
            ),
            "オーダー非表示": st.column_config.CheckboxColumn(
                "オーダー非表示",
                default=False,
                help="チェックを入れると試合入力のプルダウンから消えます",
            ),
        },
        width="stretch",
        key="player_editor",
    )

    if st.button(
        "💾 選手情報の変更を保存", type="primary", key="save_player_btn"
    ):
      try:
        conn.update(spreadsheet=target_url, worksheet=ws_name, data=edited_df)
        st.cache_data.clear()
        st.success("✅ 選手情報を更新しました！")
        import time

        time.sleep(1)
        st.rerun()
      except Exception as e:
        st.error(f"保存エラー: {e}")

  # ========================================================
  # Tab 2: 相手チーム管理
  # ========================================================
  with tab_opponent:
    ws_opp_name = "相手チーム登録"

    try:
      df_opponents = conn.read(
          spreadsheet=target_url, worksheet=ws_opp_name, ttl=0
      )
    except Exception:
      df_opponents = pd.DataFrame(columns=["チーム名"])

    if "チーム名" not in df_opponents.columns:
      df_opponents["チーム名"] = None

    df_opponents["チーム名"] = (
        df_opponents["チーム名"].fillna("").astype(str).replace("nan", "")
    )

    with st.form(key="add_opp_form", clear_on_submit=True):
      st.subheader("➕ 新規相手チームの追加")
      col_opp_name, col_opp_btn = st.columns([3, 1])
      with col_opp_name:
        new_opp_name = st.text_input(
            "チーム名", placeholder="例：〇〇クラブ"
        )
      with col_opp_btn:
        st.markdown(
            "<div style='height: 28px;'></div>", unsafe_allow_html=True
        )
        opp_submitted = st.form_submit_button(
            "追加する", type="secondary", width="stretch"
        )

      if opp_submitted:
        if new_opp_name.strip():
          if (
              not df_opponents.empty
              and new_opp_name.strip() in df_opponents["チーム名"].values
          ):
            st.warning(
                f"「{new_opp_name.strip()}」は既に登録されています。"
            )
          else:
            new_opp_row = pd.DataFrame(
                [{"チーム名": new_opp_name.strip()}]
            )
            updated_opp_df = pd.concat(
                [df_opponents, new_opp_row], ignore_index=True
            )
            try:
              conn.update(
                  spreadsheet=target_url,
                  worksheet=ws_opp_name,
                  data=updated_opp_df,
              )
              st.cache_data.clear()
              st.success(
                  f"✅ 相手チーム「{new_opp_name.strip()}」を追加しました！"
              )
              import time

              time.sleep(1)
              st.rerun()
            except Exception as e:
              st.error(f"追加エラー: {e}")
        else:
          st.warning("チーム名を入力してください。")

    st.divider()
    st.subheader("📋 相手チーム一覧・編集")

    # 💡 column_order=["チーム名"] を指定することで、画面上は「チーム名」のみを表示・編集可能にします。
    # 既存の「チームID」「管理パスワード」「閲覧パスワード」「スプレッドシートURL」等はDB上に保持されたまま保存されます。
    edited_opp_df = st.data_editor(
        df_opponents,
        num_rows="dynamic",
        column_config={
            "チーム名": st.column_config.TextColumn(
                "チーム名", required=True
            ),
        },
        column_order=["チーム名"],
        width="stretch",
        key="opponent_editor",
    )

    if st.button(
        "💾 相手チームの変更を保存", type="primary", key="save_opp_btn"
    ):
      try:
        conn.update(
            spreadsheet=target_url,
            worksheet=ws_opp_name,
            data=edited_opp_df,
        )
        st.cache_data.clear()
        st.success("✅ 相手チーム情報を更新しました！")
        import time

        time.sleep(1)
        st.rerun()
      except Exception as e:
        st.error(f"保存エラー: {e}")

  # ========================================================
  # Tab 3: グラウンド管理
  # ========================================================
  with tab_ground:
    ws_ground_name = "グラウンド登録"

    try:
      df_grounds = conn.read(
          spreadsheet=target_url, worksheet=ws_ground_name, ttl=0
      )
    except Exception:
      df_grounds = pd.DataFrame(columns=["グラウンド名"])

    if "グラウンド名" not in df_grounds.columns:
      df_grounds["グラウンド名"] = None

    df_grounds["グラウンド名"] = (
        df_grounds["グラウンド名"].fillna("").astype(str).replace("nan", "")
    )

    with st.form(key="add_ground_form", clear_on_submit=True):
      st.subheader("➕ 新規グラウンドの追加")
      col_g_name, col_g_btn = st.columns([3, 1])
      with col_g_name:
        new_ground_name = st.text_input(
            "グラウンド名", placeholder="例：〇〇球場"
        )
      with col_g_btn:
        st.markdown(
            "<div style='height: 28px;'></div>", unsafe_allow_html=True
        )
        ground_submitted = st.form_submit_button(
            "追加する", type="secondary", width="stretch"
        )

      if ground_submitted:
        if new_ground_name.strip():
          if (
              not df_grounds.empty
              and new_ground_name.strip() in df_grounds["グラウンド名"].values
          ):
            st.warning(
                f"「{new_ground_name.strip()}」は既に登録されています。"
            )
          else:
            new_g_row = pd.DataFrame(
                [{"グラウンド名": new_ground_name.strip()}]
            )
            updated_g_df = pd.concat(
                [df_grounds, new_g_row], ignore_index=True
            )
            try:
              conn.update(
                  spreadsheet=target_url,
                  worksheet=ws_ground_name,
                  data=updated_g_df,
              )
              st.cache_data.clear()
              st.success(
                  f"✅"
                  f" グラウンド「{new_ground_name.strip()}」を追加しました！"
              )
              import time

              time.sleep(1)
              st.rerun()
            except Exception as e:
              st.error(f"追加エラー: {e}")
        else:
          st.warning("グラウンド名を入力してください。")

    st.divider()
    st.subheader("📋 グラウンド一覧・編集")

    edited_g_df = st.data_editor(
        df_grounds,
        num_rows="dynamic",
        column_config={
            "グラウンド名": st.column_config.TextColumn(
                "グラウンド名", required=True
            ),
        },
        width="stretch",
        key="ground_editor",
    )

    # ========================================================
  # Tab 4: 次戦オーダー
  # ========================================================
  with tab_next_order:
    ws_order_name = "次戦オーダー"
    st.info(
        "ここで登録・保存したスタメンおよびベンチ入り選手（控え）情報が、「🤝 データ共有」タブと連携され、対戦時に相手チーム（ホスト）の画面へ共有されます。"
    )

    # Tab 1で取得済みの選手データから「オーダー非表示」と空行を除外
    df_order_players = df_players_for_order.copy()
    hidden_mask = (
        df_order_players["オーダー非表示"]
        .astype(str)
        .str.strip()
        .str.lower()
        .isin(["true", "1"])
    )
    df_order_players = df_order_players[~hidden_mask]
    df_order_players["選手名"] = (
        df_order_players["選手名"].fillna("").astype(str).str.strip()
    )
    df_order_players = df_order_players[
        (df_order_players["選手名"] != "")
        & (df_order_players["選手名"] != "nan")
    ]

    player_list = list(dict.fromkeys(df_order_players["選手名"].tolist()))
    player_num_map = {
        r["選手名"]: str(r["背番号"]).strip()
        for _, r in df_order_players.iterrows()
    }

    if not player_list:
      st.warning(
          "オーダー登録可能な選手が見つかりません。「👤 選手管理」タブで選手を登録し、「オーダー非表示」の設定をご確認ください。"
      )
    else:
      positions = [
          "投", "捕", "一", "二", "三", "遊", "左", "中", "右", "指"
      ]

      try:
        df_existing_order = _fetch_next_order(target_url)
      except Exception:
        df_existing_order = pd.DataFrame()
        st.warning(
            "「次戦オーダー」シートを読み込めませんでした。スプレッドシートに「次戦オーダー」シートが存在するかご確認ください。"
        )

      existing_starter_map = {}
      existing_bench_players = []

      if df_existing_order is not None and not df_existing_order.empty:
        for _, r in df_existing_order.iterrows():
          order_raw = str(r.get("打順", "")).strip()
          order_val = re.sub(r"\.0$", "", order_raw)
          pos_val = str(r.get("守備位置", "")).strip()
          p_name = str(r.get("選手名", "")).strip()

          if p_name in player_list:
            if order_val.isdigit() and 1 <= int(order_val) <= 9:
              existing_starter_map[int(order_val)] = {
                  "pos": pos_val if pos_val in positions else "投",
                  "name": p_name,
              }
            elif order_val == "控え" or pos_val == "控え":
              if p_name not in existing_bench_players:
                existing_bench_players.append(p_name)

      st.caption(
          f"現在の登録：スタメン {len(existing_starter_map)}名 ／ 控え {len(existing_bench_players)}名"
      )

      with st.form("pm_next_order_form"):
        st.subheader("⚾ 1番〜9番のスタメンを設定")
        new_order_data = []
        selected_starters = []

        for i in range(1, 10):
          def_pos = "投"
          def_player = (
              player_list[i - 1]
              if (i - 1) < len(player_list)
              else player_list[0]
          )

          if i in existing_starter_map:
            def_pos = existing_starter_map[i]["pos"]
            def_player = existing_starter_map[i]["name"]

          c_num, c_pos, c_name = st.columns([1, 2, 4])
          with c_num:
            st.markdown(
                f"<div style='padding-top: 8px; font-weight: bold;'>{i}番</div>",
                unsafe_allow_html=True,
            )

          with c_pos:
            pos_idx = positions.index(def_pos) if def_pos in positions else 0
            pos_val = st.selectbox(
                f"守備_{i}",
                positions,
                index=pos_idx,
                key=f"pm_order_pos_{i}",
                label_visibility="collapsed",
            )

          with c_name:
            # Tab 1で選手が削除・非表示になった際のキー不整合を防止
            p_key = f"pm_order_player_{i}"
            if (
                p_key in st.session_state
                and st.session_state[p_key] not in player_list
            ):
              st.session_state.pop(p_key, None)

            p_idx = (
                player_list.index(def_player)
                if def_player in player_list
                else 0
            )
            player_val = st.selectbox(
                f"選手_{i}",
                player_list,
                index=p_idx,
                key=p_key,
                label_visibility="collapsed",
            )

          selected_starters.append(player_val)
          new_order_data.append({
              "打順": str(i),
              "守備位置": pos_val,
              "選手名": player_val,
              "背番号": player_num_map.get(player_val, ""),
          })

        st.divider()
        st.subheader("🏃 ベンチ入り（控え）選手を設定")
        st.caption(
            "スタメン以外のベンチ入り・控え選手を選択してください（複数選択可）。"
        )

        available_bench_options = [
            p for p in player_list if p not in selected_starters
        ]
        default_bench_selected = [
            p for p in existing_bench_players if p in available_bench_options
        ]

        # Tab 1での削除・非表示やスタメン昇格時に選択肢外が残るエラーを防止
        if "pm_order_bench_players" in st.session_state:
          st.session_state["pm_order_bench_players"] = [
              p
              for p in st.session_state["pm_order_bench_players"]
              if p in available_bench_options
          ]

        selected_bench = st.multiselect(
            "控え選手を選択",
            options=available_bench_options,
            default=default_bench_selected,
            key="pm_order_bench_players",
            label_visibility="collapsed",
        )

        for b_player in selected_bench:
          if b_player not in selected_starters:
            new_order_data.append({
                "打順": "控え",
                "守備位置": "控え",
                "選手名": b_player,
                "背番号": player_num_map.get(b_player, ""),
            })

        st.write("")
        order_submitted = st.form_submit_button(
            "💾 次戦オーダー（スタメン＋控え）を保存する",
            type="primary",
            width="stretch",
        )

        if order_submitted:
          df_save = pd.DataFrame(new_order_data)
          df_save["打順"] = df_save["打順"].astype(str)
          df_save["背番号"] = df_save["背番号"].astype(str)

          try:
            update_sheet_with_retry(conn, target_url, ws_order_name, df_save)
            # データ共有タブ側のキャッシュとも即時同期するため全体クリア
            st.cache_data.clear()
            st.success(
                "✅ 次戦オーダー（スタメン＋控え）を正常に保存しました！"
            )
            time.sleep(1)
            st.rerun()
          except Exception as e:
            st.error(f"「次戦オーダー」シートの更新に失敗しました: {e}")