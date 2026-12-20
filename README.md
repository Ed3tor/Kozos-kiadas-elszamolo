# 💸 Közös Kassza – közös kiadás-elszámoló

Multi paradigmás programozási nyelvek – Python-beadandó (2026/2027. I. félév)

| | |
|---|---|
| **Streamlit-felület** | https://kozos-kiadas-elszamolo.streamlit.app |
| **FastAPI-backend (Render)** | https://kozos-kassza-api.onrender.com (API-dokumentáció: [`/docs`](https://kozos-kassza-api.onrender.com/docs)) |
| **CI** | [GitHub Actions](https://github.com/Ed3tor/Kozos-kiadas-elszamolo/actions) |

> Az ingyenes Render-szolgáltatás inaktivitás után leáll; az első kérés kb. 1 percig tarthat.

---

## 1. Az alkalmazás

**Cél:** lakótársak, utazótársak vagy bármilyen csoport rögzíti, ki mit fizetett. A rendszer
igazságosan felosztja a kiadásokat, kiszámolja mindenki egyenlegét, és megmondja, ki kinek
mennyit utaljon, hogy mindenki kvittre jöjjön.

**Fő funkciók**
- csoport létrehozása tagokkal, új tag felvétele;
- kiadás rögzítése háromféle felosztással: **egyenlő**, **arányos** (súlyok, pl. pizzaszeletek)
  és **pontos összegek**;
- tagonkénti egyenleg (fizetett / ráeső rész / egyenleg) diagrammal;
- **utalási javaslat** (elszámolás);
- kategóriánkénti statisztika és kategóriaszűrés;
- ismételt beküldés kiszűrése (`client_request_id`).

### 1.1. A témaspecifikus feldolgozási szabály (`core/rules.py`)

**1. Felosztás – `compute_shares(amount, mode, participants)`**

| | |
|---|---|
| Bemenet | összeg (egész Ft), mód (`equal` / `shares` / `exact`), résztvevők (tag → súly vagy összeg) |
| Eredmény | tag → ráeső összeg; az összegük **mindig pontosan** a kiadás összege |
| Feltételek | összeg > 0; legalább 1 résztvevő; `shares`: minden súly pozitív egész; `exact`: nemnegatív részek, összegük = kiadás |
| Kerekítés | **legnagyobb maradék módszere**: mindenki az arányos rész egészrészét kapja, a maradék forintokat a legnagyobb törtrészűek kapják, egyenlőségnél a kisebb tagazonosító |
| Korlát | csak egész forint, egy pénznem (HUF) |

Példák (ezek a tesztekben is szerepelnek):
- 1000 Ft három főre egyenlően → 334 + 333 + 333 (a maradék 1 Ft az 1-es tagé);
- 1000 Ft 2:1 arányban → 666,67 és 333,33 → **667 + 333**;
- 5000 Ft pontos módban 400 + 500 részekkel → **hiba** (422), mert az összeg nem egyezik.

**2. Elszámolás – `compute_balances()` + `settle(balances)`**

| | |
|---|---|
| Bemenet | tagok egyenlege (fizetett − ráeső rész); az összeg 0 |
| Eredmény | utalások listája: (ki, kinek, mennyit) |
| Módszer | mohó: mindig a legnagyobb tartozó fizet a legnagyobb hitelezőnek, amíg mindenki 0 nem lesz |
| Garancia | legfeljebb n − 1 utalás, determinisztikus sorrend (egyenlőségnél kisebb azonosító) |
| Korlát | nem mindig a matematikai minimum (az NP-nehéz feladat), de egyszerű és ellenőrizhető |

Példa: Anna 9000 Ft-ot fizet hármuk között egyenlően, Bence 3000 Ft-ot fizet Bence:Csilla = 1:2
arányban. Egyenlegek: Anna +6000, Bence −1000, Csilla −5000. Utalások: **Csilla → Anna 5000**,
**Bence → Anna 1000**.

A szabály a rendszer működésének része: minden új kiadásnál a szolgáltatásréteg ezzel számolja
ki a részeket (és el is menti őket az `expense_shares` táblába), az egyenleg- és
elszámolás-végpontok pedig ebből dolgoznak. A karbantartó program a visszaállítás után ugyanezzel
a szabállyal ellenőrzi, hogy az elszámolás eredménye változatlan maradt.

### 1.2. Komponensek és adatút

```
Streamlit (frontend/app.py)
   │  requests, időkorláttal (frontend/api_client.py)
   ▼
FastAPI (backend/main.py)  ── Pydantic-validáció (backend/schemas.py)
   │
   ▼
ExpenseService (backend/services.py)  ── tiszta szabály (core/rules.py)
   │
   ▼
repository (backend/repository.py) ── SQLAlchemy ORM (backend/models.py) ── Postgres / SQLite

Karbantartó program (maintenance/) ── külön folyamat, Render API (httpx.AsyncClient)
```

**Követhető adatút (új kiadás):** „Új kiadás” fül → `POST /groups/{id}/expenses` →
`ExpenseService.add_expense()` → `compute_shares()` → `Expense` + `ExpenseShare` sorok mentése →
a válaszban visszajön a felosztás, amit a felület kiír; a gyorsítótár ürül, így az egyenlegek
és az utalások frissülnek.

A frontend soha nem éri el közvetlenül az adatbázist.

**Adatmodell:** `groups` 1–N `members`; `groups` 1–N `expenses` (fizető: `members`);
`expenses` 1–N `expense_shares` (tag + ráeső összeg + súly); `maintenance_probes` (a karbantartó
próbaírásai).

**Adatforrás:** a `data/seed.json` fiktív mintaadatai (`python -m scripts.init_db` tölti be,
ugyanazon a szolgáltatásrétegen és szabályon keresztül), továbbá a felületről felvitt adatok.
Valós személyes adat nincs benne.

### 1.3. Programozási paradigmák a kódban

| Paradigma | Hol | Miért |
|---|---|---|
| **Funkcionális** | `core/rules.py`: `compute_shares`, `_largest_remainder`, `compute_balances`, `settle`; `core/snapshot.py`: `settlements_from_tables`, `find_orphans`; `maintenance/decisions.py`: `decide_maintenance`, `reconcile_creation`, `retry_delay` | Tiszta függvények: azonos bemenetre azonos eredmény, nem módosítják a bemenetet (`test_compute_shares_does_not_modify_input`), nincs I/O. Így adatbázis nélkül tesztelhetők, és a visszaállítás után ugyanaz a függvény igazolja az eredmény egyezését. Immutábilis adatszerkezetek: `@dataclass(frozen=True)` `ExpenseRecord`, `Transfer`, `CheckResult`. |
| **Objektumorientált** | `backend/services.py`: `ExpenseService`; `maintenance/controller.py`: `SwapController`; `maintenance/render_client.py`: `RenderClient`; `maintenance/state.py`: `StateStore`, `ProcessLock` | Állapotot (Session, HTTP-kliens, futási állapot) és a hozzá tartozó viselkedést fognak össze. Például a `RenderClient` elrejti az újrapróbálkozást és a hibakezelést, a `ProcessLock` kontextuskezelőként (`with`) garantálja a zár feloldását. |
| **Procedurális** | `maintenance/controller.py`: `SwapController.run()` és a `step_*` lépések; `scripts/init_db.py`: `main()`, `load_seed()`; `start.py`: `main()` | A csere jól követhető, függvényekre bontott, sorrendben végrehajtott munkafolyamat (`STEPS` lista). Minden lépés után tartósan rögzül az állapot, így a folyamat folytatható. |

---

## 2. Használat

### 2.1. Telepítés (Windows, Python 3.11.9)

```powershell
python -m venv venv
venv\Scripts\activate
python -m pip install -r requirements.txt
copy .env.example .env      # majd töltsd ki
```

Adatbázis-kezelő: **PostgreSQL 16** (Renderen; helyben Dockerben, lásd lent), illesztőprogram:
**psycopg 3** (`psycopg[binary]`, a requirements része). Helyi fejlesztéshez és teszthez SQLite is
használható; külön mentőeszköz (pg_dump) **nem** kell, a mentés Pythonban készül.

> **Megjegyzés:** a projektet rövid elérési úton tárold (pl. `C:\projektek\kozos-kassza`), mert a
> Windows útvonalhossz-korlátja miatt nagyon mély mappában egyes csomagok DLL-jei nem töltődnek be.

### 2.2. Indítás

Minden egyben (backend, frontend és karbantartó ellenőrzés; leállítás: **Ctrl+C**):

```powershell
python start.py
```

Vagy komponensenként, külön terminálokból:

```powershell
python -m scripts.init_db                 # táblák + mintaadatok (csak üres adatbázisba)
uvicorn backend.main:app --reload         # http://localhost:8000/docs
streamlit run frontend/app.py             # http://localhost:8501
python -m maintenance scheduler           # időzített állapotellenőrzés (csere nélkül)
```

A `start.py` a karbantartót **csak ellenőrző módban** indítja, adatbázis-cserét vagy törlést
önmagában soha nem engedélyez.

**Docker (9.4 bővítés):**
- **Indítás:** `docker compose up -d --build db backend frontend` elindítja a Postgrest, a
  backendet (http://localhost:8000) és a frontendet (http://localhost:8501). A backend induláskor
  létrehozza a táblákat, és üres adatbázisba betölti a mintaadatokat.
- **Leállítás:** `docker compose down`. Az adatok a `dbdata` kötetben megmaradnak; a
  `docker compose down -v` a kötetet is törli.
- **`verifydb`:** külön szolgáltatás, a karbantartó helyi próbavisszaállításához kell
  (`docker compose up -d verifydb`).

A konténerek kapcsolata: a backend a `db` szolgáltatásnévvel éri el a Postgrest, a frontend pedig
`http://backend:8000` címen a backendet. A beállítások a `docker-compose.yml` `environment`
részében vannak.

### 2.3. Beállítások

Minden környezetfüggő érték környezeti változóból jön (`.env.example`):

- **backend:** `DATABASE_URL`, `READ_ONLY`, `LOG_LEVEL`;
- **frontend:** `BACKEND_URL`; Streamlit Cloudon a *Secrets* között, a `secrets.toml` nincs a Gitben;
- **karbantartó:** `RENDER_*`, `APPROVED_*`, `NEW_DB_*` és társai.

A valódi `.env`, a `secrets.toml` és a `venv` a `.gitignore` miatt nem kerül a tárolóba.
Titok nem jelenik meg a felületen és a naplóban: a kapcsolati címeket a program nem naplózza.

### 2.4. API-végpontok

| Metódus | Útvonal | Leírás |
|---|---|---|
| GET | `/groups` | csoportok tagokkal |
| POST | `/groups` | új csoport (kezdő tagokkal) |
| GET | `/groups/{id}` | egy csoport |
| POST | `/groups/{id}/members` | új tag |
| GET | `/groups/{id}/expenses?category=` | kiadások (szűrhető) |
| POST | `/groups/{id}/expenses` | új kiadás; a szabály kiszámolja a részeket (201; ismételt `client_request_id` esetén 200) |
| GET | `/groups/{id}/balances` | egyenlegek |
| GET | `/groups/{id}/settlement` | utalási javaslat |
| GET | `/groups/{id}/stats` | kategóriastatisztika |
| GET | `/health` | állapot (infrastruktúra, nem számít bele) |

**Hibakódok:**
- **404:** nem létező csoport vagy kiadás;
- **409:** ütközés, például ismétlődő tagnév;
- **422:** hibás bemenet vagy a felosztási szabály megsértése;
- **503:** karbantartás (írástiltás) vagy elérhetetlen adatbázis.

### 2.5. Felhős telepítés

**Render, backend:** *New → Web Service*, a GitHub-tárolóból.
- Build parancs: `pip install -r requirements.txt`
- Start parancs: `uvicorn backend.main:app --host 0.0.0.0 --port $PORT`
- Környezeti változók: `PYTHON_VERSION=3.11.9`, `READ_ONLY=false`, `DATABASE_URL=<a Render
  Postgres belső címe>`
- Régió: ugyanaz, mint az adatbázisé (`frankfurt`).
- Első feltöltés: `python -m scripts.init_db --url "<külső cím>"` helyi gépről.

**Render, adatbázis:** *New → PostgreSQL*, Free, Frankfurt, verzió 16. Az azonosítója
(`dpg-…`) kerül a `RENDER_POSTGRES_ID`-be.

**Streamlit Community Cloud:** *New app*, fő fájl: `frontend/app.py`, Python 3.11. A *Secrets*
mezőbe: `BACKEND_URL = "https://<backend>.onrender.com"`.

**Üzemeltetési korlátok:**
- A Render ingyenes webszolgáltatása inaktivitáskor leáll, ezért az első kérés lassú.
- A fájlrendszere nem tartós, ezért minden adat a Postgresben van.
- Az ingyenes Postgres 30 nap után lejár, és egyszerre csak egy ingyenes példány lehet. Ezt
  kezeli a karbantartó program.

---

## 3. Karbantartás (`maintenance/`)

Önálló, moduláris vezérlőprogram, amely **nem a backendben fut**, hanem helyi gépen. A futási
állapota (`maintenance_state/state.json`), a mentései (`backups/`) és a naplója
(`logs/maintenance.log`) tartós helyi fájlok, függetlenek a cserélendő adatbázistól.

| Modul | Feladat |
|---|---|
| `render_client.py` | aszinkron Render API-kliens (`httpx.AsyncClient`), időkorlát, korlátozott újrapróbálkozás (429 → `Retry-After`, 5xx, hálózati hiba); 401/402/403 → azonnali hiba, nincs fizetős csomagváltás |
| `decisions.py` | tiszta döntések: kell-e csere, mi számít átmeneti hibának, mit jelent egy bizonytalan létrehozás |
| `backup.py` | mentés (JSON export), betöltés és épségellenőrzés (SHA-256), visszaállítás, ellenőrzés |
| `state.py` | tartós futási állapot, folyamatzár (egy ütemező és egy csere egyszerre) |
| `controller.py` | a csere lépései (`SwapController`) |
| `__main__.py` | parancsok és APScheduler-ütemező |

### 3.1. Parancsok

```powershell
python -m maintenance status                     # aktív példány, utolsó futás, lépések
python -m maintenance owners                     # munkaterület-azonosító a RENDER_OWNER_ID-hez
python -m maintenance check                      # egyszeri aszinkron ellenőrzés
python -m maintenance scheduler                  # időzített ellenőrzés (CHECK_INTERVAL_MINUTES)
python -m maintenance scheduler --allow-swap     # ...és szükség esetén csere (engedéllyel)
python -m maintenance swap --approve dpg-xxx     # kézi csere
python -m maintenance resume                     # megszakadt futás folytatása
python -m maintenance verify-backup backups\backup_....json   # próbavisszaállítás helyben
python -m maintenance recover --backup <fájl> --approve-recovery dpg-xxx   # helyreállítás
```

### 3.2. Időzítés és döntés

Az ütemező (`AsyncIOScheduler`, `max_instances=1`) beállítható időközönként lekéri a példány
állapotát és lejáratát (`GET /postgres/{id}`, `await`-tel). Cserét **csak** két dolog indít:
- elérkezett a `MAINTENANCE_AT` (tervezett karbantartás), vagy
- a lejárat `EXPIRY_THRESHOLD_DAYS`-en belül van.

Az időpontokat a program UTC-ben hasonlítja össze. Kapcsolódási hiba, nem elérhető állapot vagy
üres tábla nem indít cserét. Egy már teljesített karbantartási kérés (azonos kulcs a
`completed_keys`-ben) nem indul újra.

### 3.3. Engedélyezés

- `APPROVED_SOURCE_ID`: a csere csak erre a konkrét példányra indulhat (az ütemezőből is).
- `APPROVED_DELETE_ID`: a régi példány csak ennek egyezésekor törölhető.
- Kézi indításnál az `--approve <id>` értékének is az aktív példánynak kell lennie.
- Nincs nyilvános, hitelesítés nélküli karbantartási végpont. A vezérlés csak a Render API-kulccsal,
  helyi gépről történik.
- A vezérlő csak a kijelölt forrást és az adott futásban létrehozott, névvel és azonosítóval
  nyilvántartott példányt kezeli.

### 3.4. A csere lépései (egy aktív ingyenes példányra korlátozott csomag)

1. **preflight:** ellenőrzi a munkaterületet, a backend szolgáltatást és a forrás állapotát, a
   kvótát (aktív ingyenes példányok száma), az engedélyeket és a mentési hely írhatóságát. Naplózza
   az új példány csomagját, régióját, verzióját és nevét.
2. **enable_read_only:** `READ_ONLY=true` beállítása API-val, újratelepítés és megvárása. A tiltás a
   szerveren érvényesül (middleware → 503), és az újratelepítés alatt is megmarad. A régi
   folyamat a telepítés élesedésekor leáll, így a folyamatban lévő írások addigra befejeződnek.
3. **final_backup:** mentés a forrásról, azonnali épségellenőrzéssel.
4. **verify_backup_locally:** visszaállítás és ellenőrzés az elkülönített helyi
   `VERIFY_DATABASE_URL` adatbázisban.
5. **delete_old_instance:** csak engedéllyel; utána megvárja, hogy a `GET` 404-et adjon.
6. **create_new_instance:** a futás egyedi nevével (`<prefix>-<run_id>`). A kérés előtt rögzíti a
   `create_requested` jelzőt (lásd 3.6).
7. **wait_new_available:** időkorlátos várakozás az `available` állapotra.
8. **restore_to_new:** visszaállítás és ellenőrzés az új példányon.
9. **switch_backend:** a `DATABASE_URL` átírása API-val (`PUT /env-vars/DATABASE_URL`, a többi
   változó megmarad), majd újratelepítés és megvárása.
10. **post_verify:**
    - a `/groups`, `/groups/{id}/settlement` és `/groups/{id}/expenses` válaszokat összeveti a
      mentéssel;
    - ellenőrzi, hogy az írás tiltva van (`POST` → 503);
    - próbaírást végez közvetlenül az új adatbázisba (`maintenance_probes`).
11. **finish:** tartósan rögzíti az új aktív példányt és a teljesített kulcsot. **Csak ezután**
    állítja vissza a `READ_ONLY=false` értéket, és telepít újra.

### 3.5. Mentés formátuma és ellenőrzés

A mentés egyetlen JSON fájl a `backups/` mappában, a neve
`backup_<forrás-id>_<UTC-időbélyeg>.json`. Tartalma:
- metaadatok: formátum, verzió, `created_at`, `source_id`;
- az összes tábla sorai, típushelyesen (dátumok ISO formában);
- táblánként a legnagyobb azonosító és a sorszám;
- SHA-256 ellenőrzőösszeg.

A visszaállítás a sémát a modellekből hozza létre, a kapcsolatok sorrendjében tölt, majd a
Postgres szekvenciákat a legnagyobb azonosítóra állítja (`setval`). Így az új rekordok nem
ütköznek a visszaállítottakkal.

**Ellenőrzés (`verify_restore`):**
- táblánként a sorok **tartalma** egyezik;
- nincsenek hibás **kapcsolatok** (árva idegen kulcsok);
- a **szabály** (csoportonkénti elszámolás) eredménye azonos;
- az **azonosítóképzés** rendben van (szekvencia értéke és egy visszagörgetett próbabeszúrás).

A puszta rekordszám-egyezés nem elég, és a mintaadatok újratöltése nem helyettesíti a
visszaállítást.

### 3.6. Részleges hibák és folytatás

Bármely lépés hibájakor a karbantartási mód **érvényben marad**, a mentés és a futási állapot
megmarad, a program pedig hibával leáll. Javítás után a `python -m maintenance resume` a kész
lépéseket kihagyja.

- **Bizonytalan létrehozás:** időtúllépés vagy 5xx után a program a futás egyedi nevén
  lekérdezi a példányokat.
  - 1 találat → átveszi;
  - 0 találat → leáll, és a `resume` újra egyeztet;
  - több találat → leáll, és kézi ellenőrzést kér.

  Találgatással nem hoz létre újabb példányt.
- **Újrafuttatás:** a visszaállítás csak a futás saját, nyilvántartott céladatbázisát tisztítja,
  ezért nem duplikál adatot.
- **Egyidejűség:** a `scheduler.lock` és a `swap.lock` zárfájl (PID-del) biztosítja, hogy egyszerre
  egy ütemező és egy csere fusson. Elavult zárat a program csak akkor vesz át, ha az abban szereplő
  folyamat már nem él.
- **Elérhetetlen forrás:** csak a külön engedélyezett `recover` parancs dolgozhat egy korábbi,
  ellenőrzött mentésből. A naplóba bekerül a mentés időpontja, és a figyelmeztetés, hogy az azóta
  történt változások hiányozhatnak. Mentés nélkül a program leáll.

### 3.7. A teljes felhős cserepróba

A cserepróba **2026-12-20-án, 13:44 és 13:49 UTC között** futott le sikeresen, valódi Render
erőforrásokon. Ugyanennek a futásnak a naplója igazolja az időzített, aszinkron
állapotellenőrzést, a mentést, a helyi próbavisszaállítást, a visszaállítást és az átállást.

- Napló: [`docs/proof/csereproba_2026-12-20.log`](docs/proof/csereproba_2026-12-20.log)
- A `python -m maintenance status` kimenete:
  [`docs/proof/csereproba_status.txt`](docs/proof/csereproba_status.txt)

A napló nem tartalmaz titkot (jelszót, kapcsolati címet vagy API-kulcsot), csak a szolgáltatói
azonosítókat.

| Idő (UTC) | Esemény | Naplósor |
|---|---|---|
| 13:40, 13:42 | időzített ellenőrzés: `available`, lejárat 2027-01-19 → **nincs teendő** | 12, 15 |
| 13:44:16 | ellenőrzés: a `MAINTENANCE_AT` (13:42:44) elérkezett → **csere indul** (run `20261220134416-083c4f`) | 18–19 |
| 13:44:17 | preflight: 1 aktív ingyenes példány → egypéldányos útvonal; új példány: free, frankfurt, 16 | 21–22 |
| 13:44–13:45 | `READ_ONLY=true`, újratelepítés megvárva, írástiltás érvényben | 24–35 |
| 13:45:43 | végső mentés (45 sor), **helyi próbavisszaállítás ellenőrizve** | 36–42 |
| 13:45:44 | régi példány (`dpg-dcjsf7u1egvs73co40bg-a`) törölve, törlés ellenőrizve | 43–46 |
| 13:45:46 | új példány létrehozva: `dpg-dcjto22fngtc73f264dg-a` | 47–49 |
| 13:47:13 | az új példány `available` | 50–60 |
| 13:47:16 | **visszaállítás és ellenőrzés** az új példányon: tartalom, kapcsolatok, szabály, azonosítóképzés | 61–64 |
| 13:47–13:48 | `DATABASE_URL` átállítva, újratelepítés megvárva | 65–76 |
| 13:48:34 | utóellenőrzés: 2 csoport és az elszámolások egyeznek a mentéssel, `POST` → 503, próbaírás id=2 | 77–79 |
| 13:48–13:49 | új aktív példány rögzítve, majd `READ_ONLY=false`, újratelepítés | 80–89 |
| 13:49:47 | **CSERE SIKERES** | 90 |
| 13:50:15 | következő időzített ellenőrzés az új példányon: „ez a karbantartás már teljesült”, **nincs ismételt csere** | 94 |

A csere alatt esedékes két ellenőrzést (13:46, 13:48) az ütemező szándékosan kihagyta
(`max_instances=1`), így egyszerre csak egy futás volt. Ezt a 54. és a 74. naplósor mutatja.

A próba menete:
1. `.env`-ben `MAINTENANCE_AT` = néhány perccel későbbi UTC időpont, valamint
   `APPROVED_SOURCE_ID` = `APPROVED_DELETE_ID` = a jelenlegi `dpg-…` azonosító.
2. A helyi ellenőrző adatbázis indítása: `docker compose up -d verifydb`.
3. `python -m maintenance scheduler --allow-swap`. Az időzített ellenőrzés észleli a karbantartási
   időpontot, és lefuttatja a cserét.
4. `python -m maintenance status`, valamint a `logs/maintenance.log` másolata a `docs/proof/`
   mappába.

---

## 4. Ellenőrzések

```powershell
python -m pytest                 # helyben ideiglenes SQLite-tal
$env:TEST_DATABASE_URL="postgresql+psycopg://postgres:postgres@localhost:5433/kk_test"; python -m pytest
```

| Teszt | Mit ellenőriz |
|---|---|
| `test_rules.py::test_compute_shares_valid` *(paraméterezett)* | normál eset, kerekítési határeset, arányos és pontos felosztás |
| `test_rules.py::test_compute_shares_invalid` *(paraméterezett)* | hibás bemenetek (0 vagy negatív összeg, üres lista, rossz súly, nem egyező összeg, ismeretlen mód) |
| `test_rules.py::test_balances_and_settlement`, `test_settle_edge_cases` | egyenleg és elszámolás, kvitt csoport, egyenlő hitelezők |
| `test_maintenance.py::test_decide_maintenance` *(param.)* | lejárat és tervezett időpont, időzóna, kapcsolódási hiba, már teljesített kérés |
| `test_maintenance.py::test_render_client_retries_transient_errors` *(param.)* | **átmeneti szolgáltatói hiba** (503, 429) és jogosultsági hiba, helyettesített API-válaszokkal |
| `test_maintenance.py::test_backup_roundtrip_and_corruption` | **hiányzó, sérült és módosított mentés**, helyes visszaállítás és ellenőrzés |
| `test_maintenance.py::test_resume_after_interrupted_create` *(param.)*, `test_uncertain_create_with_duplicates_aborts` | **félbeszakadt létrehozás utáni újrafuttatás** |
| `test_api.py::test_expense_flow_through_api_and_database` | **integrációs teszt:** API → szolgáltatás → tesztadatbázis → API; státuszkódok, tartalom, DB-állapot, ismételt beküldés, 404 és 422 |
| `test_api.py::test_read_only_mode_blocks_writes` | írástiltás karbantartási módban |

A tesztek nem érnek el élő külső szolgáltatást (a Render-hívások `httpx.MockTransport`-on
mennek), és nem használják a telepített adatbázist vagy titkokat. Az adatbázis tesztenként újra
létrejön.

**CI** (`.github/workflows/ci.yml`): minden `push` és `pull_request` eseménynél Postgres 16
szolgáltatással futtatja a `python -m pytest` parancsot.

### 4.1. Dokumentált hibafeltárás (CI sikertelen, majd javított futás)

A próba a [`ci-hibaproba`](https://github.com/Ed3tor/Kozos-kiadas-elszamolo/tree/ci-hibaproba)
ágon készült. Ez az ág nincs a felhős telepítéshez kötve (a Render és a Streamlit Cloud csak a
`main` ágat telepíti), így a hibás változat nem került a felhőben futó alkalmazásba.

| | Commit | CI-futás | Eredmény |
|---|---|---|---|
| Hibás változat | `f830275` | [50627133396](https://github.com/Ed3tor/Kozos-kiadas-elszamolo/actions/runs/50627133396) | ❌ 3 teszt elbukott, 34 sikeres |
| Javított változat | `30af03b` | [50627265515](https://github.com/Ed3tor/Kozos-kiadas-elszamolo/actions/runs/50627265515) | ✅ 37 teszt sikeres |

- **Tünet:** három teszt bukott el.
  - `test_compute_shares_valid[1000-equal-...]`: elvárt `{1: 334, 2: 333, 3: 333}`, kapott
    `{1: 333, 2: 333, 3: 333}`.
  - `test_compute_shares_valid[1000-shares-...]`: elvárt `{1: 667, 2: 333}`, kapott
    `{1: 666, 2: 333}`.
  - `test_backup_roundtrip_and_corruption`: a visszaállítás ellenőrzése jelezte, hogy a szabály
    nem számolható újra („A kiadás részeinek összege nem egyezik az összeggel”).
- **Ok:** a `core/rules.py` `_largest_remainder` függvényéből szándékosan kivett maradékkiosztás.
  Emiatt az oszthatatlan forintok elvesztek, például 1000 Ft három főre 999 Ft lett.
- **Javítás:** a maradék forintok kiosztásának visszaállítása (legnagyobb maradék módszere).
  A javítás után a `core/` tartalma megegyezik a `main` ágéval.
- **Ellenőrzés:** a javított commit CI-futása zöld, mind a 37 teszt sikeres. Tesztet nem
  hagytunk ki, és a munkafolyamatot sem módosítottuk.

---

## 5. Tervezési döntések

1. **Pénz egész forintban, a legnagyobb maradék módszerével.**
   - *Probléma:* az arányos felosztás tört forintokat ad, lebegőpontos számokkal pedig a részek
     összege eltérhet az összegtől.
   - *Alternatíva:* `float` vagy `Decimal` két tizedessel, kerekítés tagonként.
   - *Választás:* `int` forint, a maradékot determinisztikusan osztjuk ki.
   - *Indok:* a részek összege mindig pontos, és ugyanarra a bemenetre mindig ugyanaz az eredmény.
     Ez a visszaállítás utáni szabályellenőrzéshez is kell.
   - *Korlát:* a fillér nem kezelhető, és egy pénznem van.
2. **A felosztás eredményét is tároljuk (`expense_shares`), nem csak a bemenetet.**
   - *Alternatíva:* minden lekérdezéskor újraszámolás a súlyokból.
   - *Választás:* mentéskor egyszer számolunk és tárolunk.
   - *Indok:* a múltbeli kiadás nem változik meg, ha később módosul a szabály (például a kerekítés),
     és a visszaállításnál a tárolt eredmény ellenőrizhető.
   - *Korlát:* redundáns adat. A konzisztenciát a mentés tranzakciója és a `compute_balances`
     összegellenőrzése biztosítja.
3. **Írástiltás környezeti változóval, a karbantartó vezérlésével.**
   - *Alternatíva:* karbantartási jelző az adatbázisban, vagy egy admin végpont.
   - *Választás:* `READ_ONLY` környezeti változó, amit a vezérlő a Render API-val állít.
   - *Indok:* a jelző nem függ a cserélendő adatbázistól, túléli az újratelepítést, és nincs
     nyilvános karbantartási végpont, amit hitelesíteni kellene.
   - *Korlát:* minden váltás újratelepítést igényel (néhány perc).
4. **Ismételt beküldés kiszűrése `client_request_id`-vel.**
   - A felület minden űrlapkitöltéshez egyedi azonosítót küld. Ha ugyanaz kétszer érkezik
     (dupla kattintás, újraküldés hálózati hiba után), a backend a már létező kiadást adja vissza
     200-as kóddal, új rekord nélkül.

---

## 6. Források, AI-használat, bővítések

- **AI:** Claude (Anthropic, Claude Code).
  - *Használat:* tervezés, kódgenerálás, tesztek és dokumentáció.
  - *Ellenőrzés:* a teljes tesztcsomag futtatása SQLite-on és Docker Postgresen, a felület kézi
    kipróbálása helyben (adatfelvitel, diagramok), a mentés–visszaállítás próbája helyi
    Postgresen, és a Render API-végpontok ellenőrzése a hivatalos dokumentációban
    (api-docs.render.com).
- **Átvett kód:** nincs. Minták: FastAPI, SQLAlchemy 2.0, Streamlit, APScheduler és httpx
  hivatalos dokumentációja.
- **Adatok:** fiktív mintaadatok (`data/seed.json`).
- **Választott bővítés:** **9.4 Docker-környezet** (`docker-compose.yml`, `Dockerfile`), amelynek
  indítása és leállítása a 2.2. pontban szerepel. **Ellenőrzés (2026-12-20):**
  1. `docker compose up -d --build db backend frontend` után mindhárom konténer fut, a
     `/health` válasza `database: true`, és a felület a konténeres backendtől kapja az adatokat.
  2. Felvettünk egy új kiadást a `POST /groups/2/expenses` végponton.
  3. `docker compose down`, majd újraindítás után a kiadás megmaradt. A backend naplója szerint
     („Az adatbázis már tartalmaz adatot”) a mintaadatok nem töltődtek be újra.
  4. A `docker compose down -v` a kötettel együtt mindent eltávolított.

  A `verifydb` szolgáltatást a felhős cserepróba helyi próbavisszaállítása ténylegesen használta
  (lásd 3.7).
