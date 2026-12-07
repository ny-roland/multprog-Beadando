import os
import pandas as pd
import requests
import streamlit as st

API_URL = os.environ.get("API_URL", "http://127.0.0.1:8000").rstrip("/")

st.set_page_config(page_title="Készletfigyelő", layout="wide")


@st.cache_data(ttl=20)
def termekek_betolt(base_url: str, allapot: str) -> list[dict]:
    params = {}
    if allapot != "Összes":
        params["allapot"] = allapot
    valasz = requests.get(f"{base_url}/termekek", params=params, timeout=5)
    valasz.raise_for_status()
    return valasz.json()


@st.cache_data(ttl=20)
def osszesito_betolt(base_url: str) -> dict:
    valasz = requests.get(f"{base_url}/termekek/osszesito", timeout=5)
    valasz.raise_for_status()
    return valasz.json()


st.title("Készletfigyelő és Utánrendelő")
st.write("Streamlit -> FastAPI -> Feldolgozás -> Adatbázis")

with st.sidebar:
    st.subheader("Szűrés")
    valasztott_allapot = st.selectbox("Állapot", ["Összes", "KRITIKUS", "FIGYELMEZTETES", "RENDBEN"])
    if st.button("Frissítés"):
        st.cache_data.clear()

    st.divider()
    if st.button("Backend ellenőrzése"):
        try:
            r = requests.get(f"{API_URL}/health", timeout=5)
            r.raise_for_status()
            adat = r.json()
            if adat.get("karbantartas"):
                st.warning("A backend karbantartás alatt áll.")
            else:
                st.success("Minden rendben, a backend elérhető.")
        except requests.RequestException as hiba:
            st.error(f"Nem érhető el a backend: {hiba}")

try:
    osszesito = osszesito_betolt(API_URL)
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Összes termék", osszesito["osszes_termek"])
    c2.metric("Kritikus", osszesito["kritikus_db"])
    c3.metric("Figyelmeztetés", osszesito["figyelmeztetes_db"])
    c4.metric("Javasolt rendelés (Ft)", f"{osszesito['osszes_rendelesi_koltseg']:,.0f}".replace(",", " "))
except requests.RequestException as hiba:
    st.error(f"Hiba az adatok lekérésekor: {hiba}")
    st.stop()

ful_lista, ful_uj, ful_modosit = st.tabs(["Készlet és diagramok", "Új termék", "Készletmozgás"])

with ful_lista:
    try:
        termekek = termekek_betolt(API_URL, valasztott_allapot)
    except requests.RequestException as hiba:
        st.error(f"Nem sikerült betölteni a listát: {hiba}")
        st.stop()

    if not termekek:
        st.info("Nincs megjeleníthető termék.")
    else:
        sorok = []
        for t in termekek:
            jav = t["javaslat"]
            sorok.append(
                {
                    "ID": t["id"],
                    "Cikkszám": t["cikkszam"],
                    "Név": t["nev"],
                    "Kategória": t["kategoria"],
                    "Készlet": t["keszlet"],
                    "Min. készlet": t["min_keszlet"],
                    "Napi fogyás": t["napi_fogyas"],
                    "Szállítás (nap)": t["szallitasi_ido"],
                    "Hátralévő nap": jav["hatralevo_napok"],
                    "Rendelési pont": jav["rendelesi_pont"],
                    "Állapot": jav["allapot"],
                    "Javasolt rendelés": jav["javasolt_mennyiseg"],
                    "Becsült költség (Ft)": jav["becsult_koltseg"],
                }
            )
        df = pd.DataFrame(sorok)
        st.dataframe(df, use_container_width=True, hide_index=True)

        bal, jobb = st.columns(2)
        with bal:
            st.write("Termékek állapotonként")
            st.bar_chart(df.groupby("Állapot").size())
        with jobb:
            st.write("Rendelési költség kategóriánként (Ft)")
            st.bar_chart(df.groupby("Kategória")["Becsült költség (Ft)"].sum())

with ful_uj:
    cikkszam = st.text_input("Cikkszám")
    nev = st.text_input("Termék neve")
    kategoria = st.text_input("Kategória", value="Hardver")
    keszlet = st.number_input("Jelenlegi készlet", min_value=0, value=5, step=1)
    min_keszlet = st.number_input("Minimum készlet", min_value=0, value=8, step=1)
    napi_fogyas = st.number_input("Napi fogyás", min_value=0.0, value=1.5, step=0.5)
    szallitasi_ido = st.number_input("Szállítási idő (nap)", min_value=1, value=3, step=1)
    egysegar = st.number_input("Egységár (Ft)", min_value=1.0, value=12000.0, step=500.0)

    if st.button("Mentés"):
        if not cikkszam.strip() or not nev.strip() or not kategoria.strip():
            st.warning("Minden szöveges mezőt tölts ki!")
        else:
            uj_adat = {
                "cikkszam": cikkszam.strip(),
                "nev": nev.strip(),
                "kategoria": kategoria.strip(),
                "keszlet": int(keszlet),
                "min_keszlet": int(min_keszlet),
                "napi_fogyas": float(napi_fogyas),
                "szallitasi_ido": int(szallitasi_ido),
                "egysegar": float(egysegar),
            }
            try:
                r = requests.post(f"{API_URL}/termekek", json=uj_adat, timeout=5)
                if r.status_code >= 400:
                    st.error(r.json().get("detail", "Hiba a mentésnél."))
                else:
                    st.cache_data.clear()
                    st.success("Sikeres mentés!")
            except requests.RequestException as hiba:
                st.error(f"Hálózati hiba: {hiba}")

with ful_modosit:
    try:
        osszes = termekek_betolt(API_URL, "Összes")
    except requests.RequestException:
        osszes = []

    if not osszes:
        st.info("Nincs módosítható termék.")
    else:
        valasztek = {f"{t['id']} - {t['cikkszam']} ({t['nev']}) [{t['keszlet']} db]": t["id"] for t in osszes}
        kivalasztott = st.selectbox("Termék", list(valasztek.keys()))
        valtozas = st.number_input("Készletváltozás (+/-)", value=-1, step=1)
        if st.button("Módosítás mentése"):
            try:
                r = requests.patch(
                    f"{API_URL}/termekek/{valasztek[kivalasztott]}/keszlet",
                    json={"valtozas": int(valtozas)},
                    timeout=5,
                )
                if r.status_code >= 400:
                    st.error(r.json().get("detail", "Sikertelen módosítás."))
                else:
                    st.cache_data.clear()
                    st.success("Készlet frissítve!")
            except requests.RequestException as hiba:
                st.error(f"Hálózati hiba: {hiba}")
