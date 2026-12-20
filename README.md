# Raktárkészlet és utánrendelési javaslat

Multi paradigmás programozási nyelvek – Python-beadandó, 2026/2027. I. félév

| Komponens | Elérés |
|---|---|
| Frontend (Streamlit Community Cloud) | https://raktar-beadando.streamlit.app |
| Backend (Render) |  https://multprog-beadando.onrender.com/docs |
| GitHub-tároló |  https://github.com/ny-roland/multprog-Beadando |

---

## 1. Az alkalmazás

**Cél:** egy kis raktár (barkácsáru) készletének nyilvántartása, és a fogyás alapján **utánrendelési javaslat** készítése,
hogy egyetlen termék se fogyjon ki a beszerzési idő alatt.

**Fő funkciók**
- termékek listázása kategória és „alacsony készlet” szerinti szűréssel,
- új termék felvétele, beérkezés/kiadás rögzítése (a készlet ugyanabban a tranzakcióban változik),
- utánrendelési javaslatok állítható átlagolási ablakkal és fedezeti napokkal,
- kategóriánkénti készletérték-statisztika diagramokkal.

### 1.1. Feldolgozási szabály – utánrendelési javaslat

Kód: `backend/processing/rules.py` → `compute_reorder_suggestion()`, `plan_reorders()`

| | |
|---|---|
| **Bemenet** | termékek (készlet, minimumkészlet, beszerzési idő), kiadási mozgások, referencia-időpont (UTC), átlagolási ablak (nap, alapból 30), fedezeti napok (alapból 14) |
| **1. lépés** | napi átlagfogyás = a `(referencia − ablak, referencia]` intervallum `out` mozgásainak összege / ablak |
| **2. lépés** | utánrendelési pont = napi fogyás × beszerzési idő + minimumkészlet |
| **Feltétel** | ha **készlet ≤ utánrendelési pont**, javaslat készül |
| **Eredmény** | rendelendő = ⌈napi fogyás × (beszerzési idő + fedezeti napok) + minimumkészlet − készlet⌉, legalább 1 db |
| **Hibás bemenet** | nem pozitív ablak, negatív fedezet / készlet / beszerzési idő → `ValueError` (API-n 422) |
| **Korlátok** | egyenletes fogyást feltételez (nincs szezonalitás); az úton lévő rendeléseket nem veszi figyelembe; az ablak előtti forgalmat figyelmen kívül hagyja |

**Várt eredmény a saját tesztadataimon** (`tests/test_rules.py`): min = 5, beszerzés = 7 nap, az ablakban 60 db kiadás
→ napi fogyás 2,0 → pont = 19, cél = 2 × 21 + 5 = 47.
Készlet 10 → **37 db**; készlet 19 (határeset, pont a ponton) → **28 db**; készlet 20 → **nincs javaslat**; készlet 0 → **47 db**.
Az ablak alsó határán (pontosan 30 napja) lévő, a jövőbeli, a beérkezési és a más termékhez tartozó mozgások kimaradnak.

### 1.2. Komponensek és adatút

```
Streamlit (frontend/app.py) ──HTTP──▶ FastAPI (backend/main.py)
                                          │  végpont: Pydantic-validáció, HTTP-hibakódok
                                          ▼
                              InventoryService (backend/services.py)  – tranzakciók
                                │                       │
               tiszta szabály (processing/rules.py)   repository.py (SQLAlchemy-lekérdezések)
                                                        ▼
                                              PostgreSQL (Render) / SQLite (helyben)

Karbantartó vezérlő (maintenance/) – külön folyamat, Render API + saját mentések
```

Követhető adatút példa: *Készletmozgás* fül → `POST /products/{id}/movements` → `InventoryService.record_movement()`
→ `products.stock` és `stock_movements` egy tranzakcióban → `MovementOut` válasz → a felület frissített listát mutat.

### 1.3. Adatforrások

Fiktív mintaadatok: `data/seed_products.csv` (12 termék) és `data/seed_movements.csv` (283 mozgás, 2026. okt.–dec.).
Rögzített véletlenmaggal generáltam őket; valós személyes adat nincs bennük. A CSV-ben szereplő készlet a jelenlegi állapot,
a mozgások a múltbeli forgalom (betöltéskor nem módosítják a készletet).

### 1.4. Programozási paradigmák

| Paradigma | Hol | Miért |
|---|---|---|
| **Funkcionális** | `rules.py`: `average_daily_usage()`, `compute_reorder_suggestion()`, `plan_reorders()`, `summarize_by_category()`; `maintenance/decisions.py`: `decide()`; `backup.py`: `checksum()`, `serialize_value()`, `rule_result_from_tables()` | Mellékhatásmentes, determinisztikus függvények megváltoztathatatlan (`frozen`) dataclass bemenettel → adatbázis nélkül tesztelhetők, és a visszaállítás után ugyanazzal a függvénnyel ellenőrizhető a szabály eredménye. |
| **Objektumorientált** | `InventoryService` (tranzakciókezelés), `RenderClient` (szolgáltatói API), `SwapController` (csere állapotgéppel), `StateStore`, `FileLock`, `WriteTracker`, `ApiClient` | Az állapotot (Session, HTTP-kliens, futási állapot) és a hozzá tartozó műveleteket egységbe zárják; a tesztekben a függőségek (transport, sleep) befecskendezhetők. |
| **Procedurális** | `SwapController.run()` a `STEPS` lista alapján; `scripts/init_db.py: seed()`; `start.py: main()` | A csere sorrendhez kötött munkafolyamat; lépésenként rögzítve, ezért megszakadás után folytatható. |

---

## 2. Használat

**Python:** 3.13 (`.python-version`). **Adatbázis:** helyben SQLite (nem kell telepíteni), felhőben PostgreSQL 16
(illesztő: `psycopg[binary]`, a requirements része). A mentéshez nem kell külső eszköz (`pg_dump`), a vezérlő Pythonból exportál.

```bash
python -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate
python -m pip install -r requirements.txt
cp .env.example .env              # Windows: copy .env.example .env  – majd töltsd ki
python -m scripts.init_db         # táblák + kezdőadatok (ismételve nem duplikál)
```

**Indítás egyben:** `python start.py` (backend + frontend + karbantartó ellenőrzés, ha van `RENDER_API_KEY`).
Leállítás: **Ctrl+C** – mindhárom folyamat leáll. Támogatott környezet: Linux/macOS, Windows PowerShell.

**Külön terminálokból:**
```bash
uvicorn backend.main:app --reload
streamlit run frontend/app.py
python -m maintenance monitor
python -m pytest
```

### 2.1. API-végpontok

| Metódus | Útvonal | Leírás |
|---|---|---|
| GET | `/products?category=&low_stock=` | listázás, szűrés |
| POST | `/products` | új termék (409: foglalt cikkszám, 422: hibás adat) |
| GET | `/products/{id}` | részletek + legutóbbi mozgások (404) |
| POST | `/products/{id}/movements` | beérkezés/kiadás (409: kevés készlet) |
| GET | `/reorder-suggestions?reference_time=&window_days=&coverage_days=` | a szabály eredménye |
| GET | `/stats/categories` | kategóriánkénti összesítés |
| GET | `/health`, `/admin/maintenance` | infrastruktúra (nem számít bele); az admin végpont `X-Admin-Token` fejlécet kér |

Karbantartás alatt (`MAINTENANCE_MODE=true`) minden alkalmazási írás **503**-at kap a szerveroldali middleware-ben
(`maintenance_write_guard`), így a felület megkerülésével sem lehet írni.

### 2.2. Felhős telepítés

**Render – PostgreSQL:** New → Postgres, Free, régió: Frankfurt, verzió: 16. Az azonosító (`dpg-…`) → `RENDER_POSTGRES_ID`.

**Render – backend (Web Service, Free):**
- Build: `pip install -r requirements.txt`
- Start: `uvicorn backend.main:app --host 0.0.0.0 --port $PORT`
- Environment: `DATABASE_URL` = a Postgres *Internal Database URL*, `ADMIN_TOKEN`, `MAINTENANCE_MODE=false`, `PYTHON_VERSION=3.13.0`
- Kezdőadatok: helyben `python -m scripts.init_db --url "<External Database URL>"`

**Streamlit Community Cloud:** main file `frontend/app.py`, Python 3.13, Secrets: `BACKEND_URL = "https://…onrender.com"`.

**Üzemeltetési korlátok:** az ingyenes Render-szolgáltatás inaktivitáskor leáll, az első kérés ~1 percig tarthat
(a frontend erről érthető üzenetet ad). Az ingyenes Postgres 30 nap után lejár, és munkaterületenként egyszerre egy
aktív ingyenes példány lehet – ezt kezeli a karbantartó vezérlő. A backend fájlrendszere nem tartós, ezért minden
adat a Postgresben van.

---

## 3. Automatizált adatbázis-karbantartás

Kód: `maintenance/` – a backendtől külön futó program. Futási állapot: `maintenance_state/controller_state.json`,
napló: `maintenance_state/maintenance.log`, mentések: `backups/` (mind helyi, a forrástól és a backendtől független).

| Parancs | Mit csinál |
|---|---|
| `python -m maintenance check` | egyszeri aszinkron állapotlekérdezés + döntés (csere nélkül) |
| `python -m maintenance monitor` | APScheduler, `CHECK_INTERVAL_SECONDS` időközzel; csak ellenőriz |
| `python -m maintenance monitor --allow-swap` | szükség esetén cserél, **ha** `SWAP_APPROVED_SOURCE_ID` és `DELETE_APPROVED_SOURCE_ID` a kijelölt példány |
| `python -m maintenance swap --approve-source dpg-X --approve-delete dpg-X` | csere kézi paranccsal |
| `python -m maintenance resume --approve-delete dpg-X` | megszakadt futás folytatása a következő be nem fejezett lépéstől |
| `python -m maintenance status` | futási állapot |
| `python -m maintenance backup` / `restore-test --backup FÁJL` | önálló mentés / próbavisszaállítás ugyanazokkal a műveletekkel |

**Döntés** (`decisions.decide`, UTC-ben): csere, ha a lejáratig ≤ `EXPIRY_THRESHOLD_DAYS` van, vagy ha
`PLANNED_MAINTENANCE_AT` esedékes és a `MAINTENANCE_REQUEST_ID` még nem teljesült. Kapcsolódási hiba vagy üres tábla nem ok.

**Cserefolyamat** (`SwapController`, `STEPS`; egy aktív ingyenes példányos útvonal):
1. `preflight` – munkaterület, backend, `DATABASE_URL` kulcs, forrás állapota és tulajdonosa, kvóta, mentési hely; az új csomag/régió/verzió kifejezetten megadva
2. `maintenance_on` – `MAINTENANCE_MODE=true` API-val + új telepítés; megvárja, hogy az admin végpont 0 folyamatban lévő írást mutasson
3. `final_backup` – JSON-mentés (sorok, típusok, forrásazonosító, időpont, szabályeredmény, SHA-256)
4. `local_verify` – visszaállítás és ellenőrzés elkülönített helyi adatbázisban
5. `delete_old` – **csak** `--approve-delete <forrás>` mellett; megvárja a 404-et
6. `create_new` – egyedi nevű példány (`raktar-db-<run_id>`), a név a kérés *előtt* rögzítve
7. `wait_new` – időkorlátos állapotlekérdezés `available`-ig
8. `restore_new` – visszaállítás + ellenőrzés (tartalom, kapcsolatok, szabályeredmény, azonosítóképzés)
9. `switch_backend` – csak a `DATABASE_URL` frissül (a többi változó megmarad) + telepítés
10. `post_verify` – `/products` és `/reorder-suggestions` a visszaállított tartalmat adja; az írás még 503; ellenőrzött próbaírás közvetlenül az új adatbázisba
11. `record_success` – új aktív példány és teljesített kérés tartósan rögzítve
12. `maintenance_off` – karbantartás feloldása + telepítés

**Hibakezelés:** átmeneti/429-es hibánál korlátozott újrapróbálkozás (`with_retries`), jogosultsági/kvótahibánál azonnali
leállás (nincs csomagváltás). Időtúllépéses létrehozás után a vezérlő a futás egyedi neve alapján egyeztet a szolgáltatóval
(`reconcile_created_instance`); kétértelmű helyzetben hibával leáll. Bármely hibánál a karbantartás érvényben marad,
a mentés és az állapot megmarad, folytatás: `resume`. Fájlzár biztosítja, hogy egyszerre egy csere és egy ütemező fusson.
A forrás elérhetetlensége esetén normál csere nem indul.

**Mentés formátuma:** `backups/backup_<forrás-id>_<UTC-időpont>.json`.

### 3.1. A teljes felhős cserepróba

Napló és eredmény: [`docs/csereproba.md`](docs/csereproba.md)

---

## 4. Ellenőrzések

```bash
python -m pytest -v                  # SQLite-tal
TEST_DATABASE_URL=postgresql+psycopg://... python -m pytest   # helyi Postgresszel (CI-ben így fut)
```

| Fájl | Tartalom |
|---|---|
| `tests/test_rules.py` | szabály: normál, határeset, hibás bemenet (paraméterezett), tisztaság |
| `tests/test_maintenance.py` | átmeneti szolgáltatói hiba, hiányzó/hibás mentés, félbeszakadt létrehozás utáni újrafuttatás, csere-döntés – mind helyettesített API-válaszokkal |
| `tests/test_backup_restore.py` | mentés → visszaállítás → ellenőrzés, azonosítóütközés, nem üres cél védelme |
| `tests/test_api_integration.py` | **API-integráció:** TestClient → valódi szolgáltatás + SQLAlchemy → tesztadatbázis; státuszkód, válasz és adatbázis-állapot; írászár |

A tesztek nem hívnak élő szolgáltatást, nem használják a telepített adatbázist, és nem módosítanak felhős erőforrást.

**GitHub Actions:** `.github/workflows/tests.yml` – push és pull_request esetén Python 3.13 + PostgreSQL 16 szolgáltatás, `python -m pytest`.

### 4.1. Hibafeltárási eset (CI)

Sikertelen futás: https://github.com/ny-roland/multprog-Beadando/actions/runs/50629514920  · Javított futás: https://github.com/ny-roland/multprog-Beadando/actions/runs/50630534636

- **Tünet:** a `test_reorder_rule_cases[határeset: pont az utánrendelési ponton-19-28]` és a `test_rule_is_pure_and_handles_no_history` teszt elbukott: a pontosan az utánrendelési ponton lévő készletre nem jött javaslat (28 db, illetve 1 db volt várva).
- **Ok:** a `compute_reorder_suggestion()` feltételét szándékosan `stock > reorder_point`-ról `stock >= reorder_point`-ra cseréltem, így a pontosan az utánrendelési ponton lévő készlet nem kapott javaslatot.
- **Javítás:** a feltétel visszaállítása (`if product.stock > reorder_point + EPSILON: return None`).
- **Ellenőrzés:** a javított commit után minden teszt zöld. A próba a `ci-hibapelda` ágon futott, amely nincs a Renderhez kötve.

---

## 5. Tervezési döntések

1. **A szabály tiszta függvény, a szolgáltatás csak adatot ad neki.** Alternatíva: a számítás SQL-ben (aggregáló lekérdezés).
   Választás: Python-függvény, mert adatbázis nélkül tesztelhető, és a vezérlő a visszaállítás után *ugyanazzal a kóddal*
   ellenőrzi az eredményt. Korlát: nagy adatmennyiségnél minden mozgást memóriába tölt.
2. **Mentés JSON export–importtal `pg_dump` helyett.** Alternatíva: `pg_dump`/`pg_restore` meghívása. Választás: SQLAlchemy-alapú
   export, mert nem kell verzióegyező külső eszköz, a helyi SQLite-próbavisszaállítás ugyanazzal a művelettel megy, és
   ellenőrzőösszeggel védett. Korlát: csak az alkalmazás saját tábláit menti; a sorozatokat a visszaállítás után külön állítjuk.
3. **Az írászár környezeti változó + újratelepítés, nem memóriában tárolt kapcsoló.** Alternatíva: admin végponton
   átkapcsolható flag. Választás: a `MAINTENANCE_MODE` a Render-beállításban van, így újraindítás/újratelepítés után is érvényes,
   és nincs nyilvános, hitelesítés nélküli vezérlő végpont. Korlát: a be- és kikapcsolás egy-egy telepítésnyi időt vesz igénybe.

---

## 6. Források és AI-használat

- **AI-eszköz:** Claude (Anthropic) – a projektváz, a kód és a tesztek első változatának elkészítéséhez.
  *Ellenőrzés módja:* A generált kódot átnéztem és lefuttattam: a teszteket helyben és GitHub Actionsben, a rendszert helyben és a felhőben, a cserepróbát a Renderen. A próba során talált hibákatAI segítségével javítottam, és a javítást újrafuttatással ellenőriztem.
- Könyvtárak: FastAPI, SQLAlchemy, Pydantic, Streamlit, httpx, APScheduler, pytest (hivatalos dokumentációk alapján).
- Render API: `https://api-docs.render.com` (Postgres, env-vars, deploys végpontok).
- Adatok: saját, fiktív mintaadatok (1.3).
- Választott bővítések:  nincs 
