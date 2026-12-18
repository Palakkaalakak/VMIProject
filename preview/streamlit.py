"""Read-only browser entrypoint for the existing VMI backups."""
import os
import sys
from pathlib import Path

import pandas as pd
import streamlit as st
from streamlit.errors import StreamlitSecretNotFoundError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from vmi.accounts import username
from vmi.portfolio_preview import Attempts, Viewer


@st.cache_resource
def attempts():
    return Attempts()


def recovery_key():
    if key := os.environ.get("VMI_PREVIEW_RECOVERY_KEY"):
        return key
    try:
        return st.secrets.get("vmi_preview", {}).get("recovery_key", "")
    except StreamlitSecretNotFoundError:
        return ""


def sign_in(viewer):
    with st.form("sign_in", clear_on_submit=True):
        st.subheader("Sign in to VMI")
        name = st.text_input("Username", max_chars=32)
        password = st.text_input("Password", type="password", max_chars=4096)
        second = st.text_input("Second password (admin only)", type="password", max_chars=4096)
        submitted = st.form_submit_button("Sign in", type="primary")
    if not submitted:
        return
    try:
        name = username(name)
    except ValueError:
        st.error("Sign-in failed. Check your credentials.")
        return
    if not attempts().allow(name):
        st.warning("Too many attempts. Try again in a minute.")
        return
    if session := viewer.sign_in(name, password, second):
        st.session_state["login"] = session
        st.rerun()
    st.error("Sign-in failed. Check your credentials.")


def show_table(rows, empty):
    if rows:
        st.dataframe(rows, hide_index=True)
    else:
        st.info(empty)


def pick(items, label):
    lookup = {item["id"]: item for item in items}
    selected = st.selectbox(label, lookup.keys(), format_func=lambda id_: lookup[id_]["name"])
    return lookup[selected]


def show_portfolios(items):
    if not items:
        st.info("No saved portfolios in this account.")
        return
    p = pick(items, "Portfolio")
    history = p["history"]
    cash, equity = st.columns(2)
    cash.metric("Saved cash balance", f"${p['cash']:,.2f}")
    latest = history[-1]["Equity"] if history else None
    equity.metric("Last recorded equity", f"${latest:,.2f}" if latest is not None else "—")
    if history:
        st.caption(f"Last equity record: {history[-1]['Date']}")
    positions, chart, trades = st.tabs(["Positions", "Equity history", "Recent trades"])
    with positions:
        show_table(p["positions"], "No open positions.")
    with chart:
        if history:
            frame = pd.DataFrame(history)
            frame["Date"] = pd.to_datetime(frame["Date"])
            available = [c for c in ("Equity", "Free cash") if frame[c].notna().any()]
            if available:
                st.line_chart(frame, x="Date", y=available)
        show_table(history, "No recorded equity history.")
    with trades:
        st.caption("Up to 100 saved trades.")
        show_table(p["trades"], "No recorded trades.")


def main():
    st.set_page_config(page_title="VMI Portfolio Viewer", layout="wide")
    st.title("VMI Portfolio Viewer")
    st.caption("Read-only · GitHub backup snapshot · No live quotes")
    key = recovery_key()
    if not key:
        st.warning("The existing backups are encrypted. This deployment needs the VMI team recovery key configured privately before sign-in is available.")
        return
    session = st.session_state.get("login")
    try:
        viewer = Viewer(key)
        if session is None:
            sign_in(viewer)
            return
        if st.sidebar.button("Sign out") or not viewer.active(session):
            st.session_state.clear()
            st.rerun()
        if "snapshot" not in st.session_state:
            st.session_state["snapshot"] = viewer.load(session)
    except Exception:
        st.session_state.pop("snapshot", None)
        st.error("Could not open the encrypted data. Check the deployment's recovery key and backup files.")
        return
    st.sidebar.text(f"Signed in as {session.username}")
    snapshot = st.session_state["snapshot"]
    if snapshot is None:
        st.info("No synced workspace backup is available for this account.")
        return
    portfolios, watchlists = snapshot
    p_tab, w_tab = st.tabs(["Portfolios", "Watchlists"])
    with p_tab:
        show_portfolios(portfolios)
    with w_tab:
        if watchlists:
            show_table(pick(watchlists, "Watchlist")["items"], "This watchlist is empty.")
        else:
            st.info("No saved watchlists in this account.")


if __name__ == "__main__":
    main()
