"""Streamlit-felület a Közös Kassza API-hoz.

Indítás helyben:  ``streamlit run frontend/app.py``
A backend címe: ``BACKEND_URL`` (Streamlit secrets vagy környezeti változó).
"""

from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parent))
from api_client import ApiClient, ApiError  # noqa: E402

CATEGORIES = ["étel", "lakhatás", "rezsi", "közlekedés", "szórakozás", "egyéb"]
MODE_LABELS = {"equal": "Egyenlő részek", "shares": "Arányos (súlyok / szeletek)",
               "exact": "Pontos összegek"}


def backend_url() -> str:
    """A backend címe: először Streamlit secrets, aztán környezeti változó."""
    try:
        if "BACKEND_URL" in st.secrets:
            return str(st.secrets["BACKEND_URL"])
    except FileNotFoundError:
        pass
    except Exception:  # noqa: BLE001 - nincs secrets.toml
        pass
    return os.getenv("BACKEND_URL", "http://localhost:8000")


st.set_page_config(page_title="Közös Kassza", page_icon="💸", layout="wide")
client = ApiClient(backend_url())


# --- gyorsítótárazott olvasások (írás után ürítjük) -----------------------
@st.cache_data(ttl=30, show_spinner=False)
def cached_groups(_v: int) -> list[dict]:
    return client.list_groups()


@st.cache_data(ttl=30, show_spinner=False)
def cached_group_data(group_id: int, category: str | None, _v: int) -> dict:
    return {
        "expenses": client.list_expenses(group_id, category),
        "balances": client.balances(group_id),
        "settlement": client.settlement(group_id),
        "stats": client.stats(group_id),
    }


def data_changed() -> None:
    """Írás után a gyorsítótár érvénytelenítése, hogy az új adat látszódjon."""
    st.session_state["data_version"] = st.session_state.get("data_version", 0) + 1
    st.cache_data.clear()


def huf(value: int) -> str:
    return f"{value:,} Ft".replace(",", " ")


version = st.session_state.setdefault("data_version", 0)
st.title("💸 Közös Kassza")
st.caption("Közös kiadások rögzítése, igazságos felosztása és elszámolása.")

# --- csoportválasztás --------------------------------------------------------
try:
    with st.spinner("Csoportok betöltése…"):
        groups = cached_groups(version)
except ApiError as err:
    st.error(f"Nem sikerült betölteni a csoportokat: {err}")
    if st.button("Újrapróbálás"):
        data_changed()
        st.rerun()
    st.stop()

with st.sidebar:
    st.header("Csoport")
    with st.expander("➕ Új csoport"):
        with st.form("new_group", clear_on_submit=True):
            g_name = st.text_input("Csoport neve")
            g_members = st.text_input("Tagok (vesszővel elválasztva)")
            if st.form_submit_button("Létrehozás"):
                try:
                    client.create_group(g_name, [m.strip() for m in g_members.split(",")
                                                 if m.strip()])
                    data_changed()
                    st.success("Csoport létrehozva.")
                    st.rerun()
                except ApiError as err:
                    st.error(str(err))

    if not groups:
        st.info("Még nincs csoport. Hozz létre egyet!")
        st.stop()
    group = st.selectbox("Válassz csoportot", groups, format_func=lambda g: g["name"])
    members = group["members"]
    names = {m["id"]: m["name"] for m in members}
    st.write("**Tagok:** " + (", ".join(names.values()) or "—"))
    with st.form("new_member", clear_on_submit=True):
        new_name = st.text_input("Új tag neve")
        if st.form_submit_button("Tag hozzáadása"):
            try:
                client.add_member(group["id"], new_name)
                data_changed()
                st.rerun()
            except ApiError as err:
                st.error(str(err))

category_filter = st.sidebar.selectbox("Szűrés kategóriára", ["(mind)"] + CATEGORIES)
category = None if category_filter == "(mind)" else category_filter

try:
    data = cached_group_data(group["id"], category, version)
except ApiError as err:
    st.error(f"Nem sikerült betölteni a csoport adatait: {err}")
    st.stop()

tab_overview, tab_new, tab_list = st.tabs(["📊 Elszámolás", "📝 Új kiadás", "📋 Kiadások"])

# --- elszámolás ----------------------------------------------------------------
with tab_overview:
    stats = data["stats"]
    c1, c2, c3 = st.columns(3)
    c1.metric("Összes kiadás", huf(stats["total_huf"]))
    c2.metric("Tételek", stats["expense_count"])
    c3.metric("Szükséges utalások", len(data["settlement"]))

    left, right = st.columns(2)
    with left:
        st.subheader("Egyenlegek")
        bal = pd.DataFrame(data["balances"])
        if bal.empty:
            st.info("Nincs még tag vagy kiadás.")
        else:
            bal["állapot"] = bal["balance_huf"].map(lambda b: "jár neki" if b >= 0 else "tartozik")
            chart = (
                alt.Chart(bal)
                .mark_bar()
                .encode(
                    x=alt.X("balance_huf:Q", title="Egyenleg (Ft)"),
                    y=alt.Y("name:N", title=None, sort="-x"),
                    color=alt.Color("állapot:N", scale=alt.Scale(
                        domain=["jár neki", "tartozik"], range=["#2a9d8f", "#e76f51"])),
                    tooltip=["name", "paid_huf", "owed_huf", "balance_huf"],
                )
            )
            st.altair_chart(chart, use_container_width=True)
            st.dataframe(
                bal.rename(columns={"name": "Tag", "paid_huf": "Fizetett",
                                    "owed_huf": "Ráeső rész", "balance_huf": "Egyenleg"})
                [["Tag", "Fizetett", "Ráeső rész", "Egyenleg"]],
                hide_index=True, use_container_width=True,
            )
    with right:
        st.subheader("Javasolt utalások")
        if not data["settlement"]:
            st.success("Mindenki kvittben van, nincs teendő. 🎉")
        for t in data["settlement"]:
            st.markdown(f"**{t['from_name']}** → **{t['to_name']}**: {huf(t['amount_huf'])}")
        if category:
            st.caption("Az egyenlegek és utalások mindig a teljes csoportra vonatkoznak.")

        st.subheader("Kiadások kategóriánként")
        cat_df = pd.DataFrame(stats["by_category"])
        if cat_df.empty:
            st.info("Nincs adat.")
        else:
            st.altair_chart(
                alt.Chart(cat_df).mark_arc(innerRadius=50).encode(
                    theta="total_huf:Q", color=alt.Color("category:N", title="Kategória"),
                    tooltip=["category", "total_huf", "count"]),
                use_container_width=True,
            )

# --- új kiadás -------------------------------------------------------------------
with tab_new:
    if not members:
        st.info("Előbb adj hozzá tagokat a csoporthoz.")
    else:
        st.session_state.setdefault("request_id", str(uuid.uuid4()))
        col_a, col_b = st.columns(2)
        description = col_a.text_input("Megnevezés", placeholder="pl. Pizza")
        amount = col_b.number_input("Összeg (Ft)", min_value=1, step=100, value=1000)
        payer_id = col_a.selectbox("Ki fizette?", list(names), format_func=names.get)
        cat = col_b.selectbox("Kategória", CATEGORIES)
        spent_on = col_a.date_input("Dátum")
        mode = col_b.radio("Felosztás", list(MODE_LABELS), format_func=MODE_LABELS.get,
                           horizontal=True)
        chosen = st.multiselect("Kik között?", list(names), default=list(names),
                                format_func=names.get)

        values: dict[int, int | None] = {mid: None for mid in chosen}
        if mode != "equal" and chosen:
            cols = st.columns(min(len(chosen), 4))
            for i, mid in enumerate(chosen):
                label = f"{names[mid]} súlya" if mode == "shares" else f"{names[mid]} (Ft)"
                default = 1 if mode == "shares" else 0
                values[mid] = int(cols[i % len(cols)].number_input(
                    label, min_value=0, step=1 if mode == "shares" else 100,
                    value=default, key=f"v_{mode}_{mid}"))
            if mode == "exact":
                diff = int(amount) - sum(v or 0 for v in values.values())
                if diff:
                    st.warning(f"A részösszegek eltérése az összegtől: {huf(diff)}")

        if st.button("Mentés", type="primary", disabled=not chosen):
            payload = {
                "payer_id": payer_id, "description": description, "category": cat,
                "amount_huf": int(amount), "split_mode": mode,
                "participants": [{"member_id": m, "value": v} for m, v in values.items()],
                "spent_on": spent_on.isoformat(),
                "client_request_id": st.session_state["request_id"],
            }
            try:
                saved = client.add_expense(group["id"], payload)
                st.session_state["request_id"] = str(uuid.uuid4())
                data_changed()
                st.success("Kiadás mentve. Felosztás: " + ", ".join(
                    f"{s['member_name']}: {huf(s['amount_huf'])}" for s in saved["shares"]))
            except ApiError as err:
                if err.status == 503:
                    st.warning(f"Karbantartás: {err}")
                else:
                    st.error(f"Nem sikerült menteni: {err}")

# --- kiadáslista ----------------------------------------------------------------
with tab_list:
    expenses = data["expenses"]
    if not expenses:
        st.info("Nincs a szűrésnek megfelelő kiadás.")
    else:
        rows = [{
            "Dátum": e["spent_on"], "Megnevezés": e["description"], "Kategória": e["category"],
            "Fizette": e["payer_name"], "Összeg (Ft)": e["amount_huf"],
            "Felosztás": MODE_LABELS[e["split_mode"]],
            "Részek": ", ".join(f"{s['member_name']}: {s['amount_huf']}" for s in e["shares"]),
        } for e in expenses]
        st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True)
