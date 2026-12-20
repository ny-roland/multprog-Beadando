"""Streamlit-felület: készletlista, adatbevitel, utánrendelési javaslat, statisztika."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pandas as pd
import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from frontend.api_client import ApiClient, ApiError  # noqa: E402


def backend_url() -> str:
    """A backend címe: Streamlit secrets → környezeti változó → helyi alapérték."""
    try:
        if "BACKEND_URL" in st.secrets:
            return str(st.secrets["BACKEND_URL"])
    except Exception:  # noqa: BLE001 – nincs secrets.toml
        pass
    return os.environ.get("BACKEND_URL", "http://127.0.0.1:8000")


api = ApiClient(backend_url())


@st.cache_data(ttl=30, show_spinner=False)
def cached_products(category: str | None, low_stock: bool) -> list[dict]:
    return api.list_products(category, low_stock)


@st.cache_data(ttl=30, show_spinner=False)
def cached_stats() -> list[dict]:
    return api.category_stats()


def refresh_after_write() -> None:
    """Írás után a gyorsítótár érvénytelenítése, hogy a felület friss adatot mutasson."""
    st.cache_data.clear()


st.set_page_config(page_title="Raktárkészlet", page_icon="📦", layout="wide")
st.title("📦 Raktárkészlet és utánrendelés")

tab_list, tab_new, tab_move, tab_reorder, tab_stats = st.tabs(
    ["Készlet", "Új termék", "Készletmozgás", "Utánrendelési javaslat", "Statisztika"]
)

# --- Készlet --------------------------------------------------------------------
with tab_list:
    col1, col2 = st.columns([2, 1])
    category = col1.text_input("Kategória szűrő (üres = mind)").strip() or None
    low_only = col2.checkbox("Csak a minimumkészlet alattiak")
    try:
        products = cached_products(category, low_only)
    except ApiError as exc:
        st.error(str(exc))
        products = None
    if products == []:
        st.info("Nincs a szűrésnek megfelelő termék.")
    elif products:
        df = pd.DataFrame(products)
        df["unit_price"] = df["unit_price"].astype(float)
        st.dataframe(
            df.rename(columns={"id": "ID", "sku": "Cikkszám", "name": "Név", "category": "Kategória",
                               "unit_price": "Egységár (Ft)", "stock": "Készlet",
                               "min_stock": "Minimum", "lead_time_days": "Beszerzés (nap)"}),
            hide_index=True, width="stretch",
        )
        st.subheader("Készlet és minimumkészlet")
        st.bar_chart(df.set_index("sku")[["stock", "min_stock"]])

# --- Új termék ---------------------------------------------------------------------
with tab_new:
    with st.form("new_product", clear_on_submit=True):
        c1, c2 = st.columns(2)
        sku = c1.text_input("Cikkszám", placeholder="CSV-010")
        name = c2.text_input("Megnevezés")
        category_new = c1.text_input("Kategória")
        price = c2.number_input("Egységár (Ft)", min_value=0.0, step=10.0)
        stock = c1.number_input("Kezdő készlet", min_value=0, step=1)
        min_stock = c2.number_input("Minimumkészlet", min_value=0, step=1)
        lead = c1.number_input("Beszerzési idő (nap)", min_value=0, max_value=365, value=7, step=1)
        if st.form_submit_button("Mentés"):
            try:
                created = api.create_product({
                    "sku": sku.strip(), "name": name.strip(), "category": category_new.strip(),
                    "unit_price": f"{price:.2f}", "stock": int(stock), "min_stock": int(min_stock),
                    "lead_time_days": int(lead),
                })
                refresh_after_write()
                st.success(f"Mentve: {created['sku']} (ID {created['id']})")
            except ApiError as exc:
                st.error(str(exc))

# --- Készletmozgás ----------------------------------------------------------------
with tab_move:
    try:
        options = {f"{p['sku']} – {p['name']} (készlet: {p['stock']})": p["id"]
                   for p in cached_products(None, False)}
    except ApiError as exc:
        st.error(str(exc))
        options = {}
    if not options:
        st.info("Előbb vegyél fel terméket.")
    else:
        with st.form("movement"):
            label = st.selectbox("Termék", list(options))
            kind = st.radio("Típus", ["out", "in"], horizontal=True,
                            format_func=lambda k: "Kiadás" if k == "out" else "Beérkezés")
            qty = st.number_input("Mennyiség", min_value=1, step=1)
            note = st.text_input("Megjegyzés (opcionális)")
            if st.form_submit_button("Rögzítés"):
                try:
                    api.add_movement(options[label], {"kind": kind, "quantity": int(qty), "note": note or None})
                    refresh_after_write()
                    st.success("Rögzítve.")
                except ApiError as exc:
                    st.error(str(exc))
        with st.expander("Kiválasztott termék legutóbbi mozgásai"):
            try:
                detail = api.get_product(options[label])
                if detail["recent_movements"]:
                    st.dataframe(pd.DataFrame(detail["recent_movements"]), hide_index=True)
                else:
                    st.write("Nincs mozgás.")
            except ApiError as exc:
                st.error(str(exc))

# --- Utánrendelés ------------------------------------------------------------------
with tab_reorder:
    st.caption("Utánrendelési pont = napi átlagfogyás × beszerzési idő + minimumkészlet. "
               "Ha a készlet ennél nem nagyobb, javaslat készül a fedezeti napokra.")
    c1, c2 = st.columns(2)
    window = c1.slider("Átlagolási ablak (nap)", 7, 90, 30)
    coverage = c2.slider("Fedezeti napok", 0, 60, 14)
    try:
        report = api.reorder_suggestions(window, coverage)
        suggestions = report["suggestions"]
        if not suggestions:
            st.success("Jelenleg nincs utánrendelendő termék.")
        else:
            df = pd.DataFrame(suggestions)
            st.metric("Utánrendelendő termékek", len(df))
            st.dataframe(df.rename(columns={
                "sku": "Cikkszám", "name": "Név", "stock": "Készlet", "avg_daily_usage": "Napi fogyás",
                "reorder_point": "Utánrendelési pont", "suggested_quantity": "Javasolt mennyiség"}
            ).drop(columns=["product_id"]), hide_index=True, width="stretch")
            st.bar_chart(df.set_index("sku")[["stock", "reorder_point"]])
    except ApiError as exc:
        st.error(str(exc))

# --- Statisztika ---------------------------------------------------------------------
with tab_stats:
    try:
        stats = cached_stats()
        if not stats:
            st.info("Még nincs adat.")
        else:
            df = pd.DataFrame(stats).set_index("category")
            st.metric("Teljes készletérték", f"{df['stock_value'].sum():,.0f} Ft".replace(",", " "))
            st.subheader("Készletérték kategóriánként (Ft)")
            st.bar_chart(df["stock_value"])
            st.dataframe(df, width="stretch")
    except ApiError as exc:
        st.error(str(exc))
