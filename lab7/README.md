# Scooter Rental System — LAB7

System wypożyczalni hulajnóg elektrycznych: pięć mikrousług FastAPI za bramką API Gateway, połączonych synchronicznie (HTTP przez Eurekę) i asynchronicznie (RabbitMQ, konsumenci w tle). Cały system, razem z aplikacją w przeglądarce, uruchamia się jednym poleceniem `docker compose up --build -d` (instrukcja w sekcji 46). **LAB7 wprowadza zmiany uzgodnione z prowadzącym po obronie LAB6** (sekcje 41–47).

- **Frontend** (`frontend/`, port **8090**) — aplikacja w przeglądarce: widok klienta, widok obsługi i panel techniczny,
- **API Gateway** (`gateway/`, port **8080**) — jedyne wejście do usług, trasy `/api/scooters/**`, `/api/payments/**`, `/api/insurances/**`, `/api/jobs/**`, `/api/policies/**`,
- **Scooter Rental Service** (`scooter-service/`, `SCOOTER-SERVICE`, port 8101) — flota: numer seryjny, kategoria S/A/B/C, przegląd po zwrocie, serwis okresowy; SQLite na wolumenie, cache Redis,
- **Payment Service** (`payment-service/`, `PAYMENT-SERVICE`, port 8102) — wypożyczenie na N dni, cena z kategorii, producent `PaymentCompleted`,
- **Insurance Service** (`insurance-service/`, `INSURANCE-SERVICE`, port 8103) — ubezpieczenie wypożyczenia z danymi osoby i kaucją zwrotną,
- **Maintenance Service** (`maintenance-service/`, `MAINTENANCE-SERVICE`, port 8104) — przeglądy po zwrocie, serwis i naprawy,
- **Policy Service** (`policy-service/`, `POLICY-SERVICE`, port 8105) — **nowa usługa**: katalog polis zewnętrznego ubezpieczyciela,
- **Eureka Server** (port 8761), **Redis** i **RabbitMQ** (panel 15672) — infrastruktura w tym samym `compose.yaml`.

```
lab7/
├── compose.yaml                 # 10 kontenerów (sekcja 46)
├── eureka-server/  gateway/     # infrastruktura (Java, budowanie wieloetapowe)
├── scooter-service/             # usługa 1 (SQLite na wolumenie /data, Redis)
├── payment-service/             # usługa 2 (pricing.py - cennik)
├── insurance-service/           # usługa 3 (kaucja, dwóch konsumentów w tle)
├── maintenance-service/         # usługa 4 (przeglądy, konsument ScooterReturned)
├── policy-service/              # usługa 5 (nowa: katalog polis)
├── frontend/                    # Dockerfile + server.py + index.html
└── tests/integration/           # pełny przepływ klienta przez bramkę kontenerów
```

> Sekcje 1–40 to dokumentacja LAB1–LAB6, zachowana bez zmian. Kontrakty z tych sekcji (np. `amount` w płatności, polisa z `rate_percent` na hulajnogę, `GET /coverage`) zostały w LAB7 zastąpione opisanymi w sekcjach 41–47.

## 1. Problem i granice

**Problem.** Wypożyczalnia hulajnóg działa na zasadzie wypożyczalni rowerów miejskich: klient bierze hulajnogę ze stacji, jeździ i oddaje ją z powrotem do systemu (to nie są hulajnogi „na ulicy" znajdowane w aplikacji, jak w Bolt czy Lime). Wypożyczalnia musi wiedzieć, które pojazdy ma we flocie i które są w danej chwili wolne. Bez tego dwóch klientów mogłoby wypożyczyć tę samą hulajnogę albo ktoś mógłby „zwrócić" pojazd, którego nikt nie wypożyczył.

**Użytkownik.** Klient wypożyczalni (np. przez aplikację lub terminal przy stacji), który sprawdza dostępność oraz wypożycza i zwraca hulajnogę, oraz operator floty, który rejestruje nowe hulajnogi.

**Za co usługa odpowiada:**

- rejestr hulajnóg (identyfikator, nazwa, model),
- aktualny status każdej hulajnogi (`available`, `rented`, `maintenance`),
- pilnowanie poprawnych przejść między statusami (wypożyczenie i zwrot).

**Za co usługa nie odpowiada:**

- konta i dane klientów,
- historia wypożyczeń, czas jazdy, cennik i płatności,
- lokalizacja GPS i telemetria (bateria, prędkość),
- uwierzytelnianie i autoryzacja,
- trwałe przechowywanie danych (na LAB1 tylko pamięć procesu).

**Pojęcia domenowe:**

- **Hulajnoga (Scooter)** - pojedynczy pojazd we flocie, identyfikowany liczbą całkowitą dodatnią.
- **Model** - typ/model sprzętu (np. „Xiaomi Mi 4 Pro").
- **Status** - stan hulajnogi: `available` (do wypożyczenia), `rented` (wypożyczona), `maintenance` (w serwisie).
- **Wypożyczenie (rent)** - operacja zmieniająca status z `available` na `rented`.
- **Zwrot (return)** - operacja zmieniająca status z `rented` na `available`.

|Planowana usługa|Odpowiedzialność|Własne dane|Operacje|Potrzebne informacje od innej usługi|
|---|---|---|---|---|
|Pierwsza — implementowana teraz: **Scooter Rental Service** (flota)|Rejestr hulajnóg i ich statusów; pilnowanie reguł zmiany statusu|Hulajnogi: `id`, `name`, `model`, `status`|Lista, szczegóły, dodanie, wypożyczenie, zwrot|Brak na tym etapie|
|Druga — implementowana później: **Payment Service** (płatności za hulajnogi)|Rejestrowanie płatności za hulajnogi i ich statusów|Płatności (`id`, `scooter_id`, `amount`, `status`)|Utworzenie płatności, lista, szczegóły, opłacenie|Od usługi floty: czy hulajnoga o danym `scooter_id` istnieje|

**Granice biznesowe i właściciel zapisu.** Status hulajnogi zmienia wyłącznie usługa floty - to ona jest jedynym właścicielem tych danych. Usługa płatności przechowuje tylko `scooter_id` jako odniesienie i nigdy nie zmienia ani nie kopiuje danych hulajnogi - w razie potrzeby pyta usługę floty przez HTTP. Dzięki temu reguła „nie wypożyczysz zajętej hulajnogi" jest egzekwowana w jednym miejscu.

**Plan całego projektu (4 usługi):** 1) wypożyczalnia hulajnóg (ta usługa), 2) płatności za hulajnogi, 3) ubezpieczenia, 4) serwis hulajnóg. Na LAB1 implementowana jest tylko pierwsza.

**Przyszłe wywołanie HTTP między usługami (nie jest implementowane na LAB1):**

- **Nadawca:** Payment Service, **odbiorca:** Scooter Rental Service. Wywołanie następuje przy tworzeniu płatności (`POST /payments` w usłudze płatności).
- **Metoda i ścieżka:** `GET /scooters/{scooter_id}` (np. `GET /scooters/1`) - istniejący endpoint szczegółów.
- **Żądanie:** bez ciała (identyfikator w ścieżce).
- **Odpowiedź sukcesu:** `200` z obiektem hulajnogi, np. `{"id": 1, "name": "Hulajnoga 1", "model": "Xiaomi Mi 4 Pro", "status": "available"}`. Po otrzymaniu takiej odpowiedzi usługa płatności zapisuje płatność.
- **Odpowiedź błędu:** `404` (brak hulajnogi) - usługa płatności nie tworzy płatności i zwraca klientowi błąd (np. `404` albo `422`).
- **Niedostępność odbiorcy:** żądanie ma ustawiony krótki timeout. Przy braku połączenia lub przekroczeniu czasu usługa płatności **nie zapisuje płatności** i zwraca klientowi `503 Service Unavailable` z informacją, by spróbował ponownie. Dzięki temu nie powstaje płatność za hulajnogę, której istnienia nie potwierdzono.

## 2. Model i reguła biznesowa

**Dane wejściowe przy tworzeniu (`ScooterCreate`):**

|Pole|Typ|Wymagania|
|---|---|---|
|`id`|liczba całkowita|wymagane, `> 0`|
|`name`|tekst|wymagane, 1–100 znaków|
|`model`|tekst|wymagane, 1–100 znaków|

**Zasób zwracany przez API (`Scooter`):** pola `id`, `name`, `model` oraz `status`.

**Statusy:** `available`, `rented`, `maintenance`. Nowa hulajnoga zawsze dostaje `available` - klient nie może ustawić statusu przy tworzeniu. Status `maintenance` jest częścią modelu, ale w obecnej wersji API nie ma operacji, która do niego prowadzi.

**Identyfikatory.** Nadaje je klient w żądaniu `POST /scooters` (np. numer inwentarzowy pojazdu); usługa nie generuje ich automatycznie. Identyfikator musi być unikalny w ramach instancji usługi.

**Reguła biznesowa (maszyna stanów):**

- Hulajnogę można wypożyczyć **tylko wtedy, gdy ma status `available`**.
- Hulajnogę można zwrócić **tylko wtedy, gdy ma status `rented`**.

|Operacja|Dozwolona, gdy status to|Niedozwolona, gdy status to|Kod błędu|
|---|---|---|---|
|`POST /scooters/{id}/rent`|`available` → `rented`|`rented`, `maintenance`|`409`|
|`POST /scooters/{id}/return`|`rented` → `available`|`available`, `maintenance`|`409`|

Wszystkie warunki odrzucenia (brak zasobu, zły status) są sprawdzane **przed** zmianą stanu. Zmiana następuje dopiero po przejściu walidacji - tworzona jest zaktualizowana kopia obiektu (`model_copy`) i wstawiana do magazynu. Odrzucona operacja nie zostawia więc częściowo zmienionych danych.

## 3. Kontrakt API

|Metoda|Ścieżka|Znaczenie|Sukces|Błędy|
|---|---|---|---|---|
|GET|`/health`|Status i nazwa usługi|200|brak|
|GET|`/scooters`|Lista hulajnóg|200|brak (pusta lista `[]` gdy nie ma danych)|
|GET|`/scooters/{id}`|Szczegóły hulajnogi|200|404, 422 (id nie jest liczbą)|
|POST|`/scooters`|Dodanie hulajnogi|201|409 (duplikat `id`), 422 (złe dane)|
|POST|`/scooters/{id}/rent`|Wypożyczenie|200|404, 409 (status ≠ `available`), 422|
|POST|`/scooters/{id}/return`|Zwrot|200|404, 409 (status ≠ `rented`), 422|

### Przykłady

**Health** - `GET /health` → `200`:

```json
{"status": "ok", "service": "Scooter Rental Service"}
```

**Dodanie hulajnogi** - `POST /scooters` → `201`:

```json
{"id": 1, "name": "Hulajnoga 1", "model": "Xiaomi Mi 4 Pro"}
```

```json
{"id": 1, "name": "Hulajnoga 1", "model": "Xiaomi Mi 4 Pro", "status": "available"}
```

**Lista** - `GET /scooters` → `200`:

```json
[{"id": 1, "name": "Hulajnoga 1", "model": "Xiaomi Mi 4 Pro", "status": "available"}]
```

**Szczegóły** - `GET /scooters/1` → `200`:

```json
{"id": 1, "name": "Hulajnoga 1", "model": "Xiaomi Mi 4 Pro", "status": "available"}
```

**Wypożyczenie** - `POST /scooters/1/rent` → `200`:

```json
{"id": 1, "name": "Hulajnoga 1", "model": "Xiaomi Mi 4 Pro", "status": "rented"}
```

**Zwrot** - `POST /scooters/1/return` → `200`:

```json
{"id": 1, "name": "Hulajnoga 1", "model": "Xiaomi Mi 4 Pro", "status": "available"}
```

**404 - brak zasobu** - `GET /scooters/999` → `404`:

```json
{"detail": "Scooter not found"}
```

**409 - duplikat identyfikatora** - ponowne `POST /scooters` z `id: 1` → `409`:

```json
{"detail": "Scooter with this ID already exists"}
```

**409 - naruszenie reguły biznesowej** - `POST /scooters/1/rent` na już wypożyczonej hulajnodze → `409`:

```json
{"detail": "Scooter is not available for rental"}
```

Analogicznie `POST /scooters/1/return` na hulajnodze, która nie jest wypożyczona → `409`:

```json
{"detail": "Scooter is not currently rented"}
```

**422 - błędne dane** - `POST /scooters` z `{"id": 0, "name": "", "model": "X"}` → `422` (lista błędów w formacie Pydantic/FastAPI, skrócona):

```json
{
  "detail": [
    {"type": "greater_than", "loc": ["body", "id"], "msg": "Input should be greater than 0", "input": 0, "ctx": {"gt": 0}},
    {"type": "string_too_short", "loc": ["body", "name"], "msg": "String should have at least 1 character", "input": "", "ctx": {"min_length": 1}}
  ]
}
```

### Format `detail` i dobór kodów

- Błędy zgłaszane przez kod (`HTTPException`) mają `detail` jako **pojedynczy tekst**, np. `"Scooter not found"`.
- Błędy walidacji generowane automatycznie przez FastAPI/Pydantic (`422`) mają `detail` jako **listę obiektów** z polami `type`, `loc`, `msg`, `input`. Klient musi więc obsłużyć oba kształty.
- **404** - zasób o podanym `id` nie istnieje.
- **409 Conflict** - żądanie jest poprawne składniowo, ale koliduje z aktualnym stanem zasobu (duplikat `id`, hulajnoga w niewłaściwym statusie). Nie jest to 400/422, bo dane są poprawne - problemem jest stan.
- **422** - dane nie spełniają schematu (brak pola, `id <= 0`, pusty lub zbyt długi tekst, `id` w ścieżce niebędące liczbą).
- **201** przy utworzeniu zasobu, **200** przy odczycie i zmianie stanu.

## 4. Testy i stan danych

Każdy test dostaje świeżą aplikację z `create_app()` (fixture `client` w `tests/`), więc zaczyna od pustego magazynu. Testy sprawdzają kod odpowiedzi, kluczowe pola JSON oraz wynik ponownego odczytu.

|Scenariusz|Stan początkowy i dokładne żądanie|Oczekiwany status, treść i stan|Wynik rzeczywisty|Reset danych|
|---|---|---|---|---|
|Health|Pusty magazyn; `GET /health`|`200`, `{"status": "ok", "service": "Scooter Rental Service"}`|`200`, `{"status":"ok","service":"Scooter Rental Service"}`; `test_health` przeszedł|Nowa aplikacja na test|
|Lista i szczegóły|Pusty magazyn; `GET /scooters`, potem `POST /scooters` (`id=1`) i `GET /scooters`, `GET /scooters/1`|`200 []`; po dodaniu lista ma 1 element, szczegóły zwracają tę hulajnogę ze statusem `available`|`GET /scooters` → `200 []`; po `POST` (`201`) lista miała 1 element, `GET /scooters/1` → `200` ze statusem `available`; `test_list_and_detail` przeszedł|Nowa aplikacja na test|
|Zapis → odczyt|Pusty magazyn; `POST /scooters` z `{"id":1,"name":"Hulajnoga 1","model":"Xiaomi Mi 4 Pro"}`, potem `GET /scooters/1`|`201` z `status: available`; odczyt `200` z tymi samymi danymi|`POST` → `201`, `status: available`; `GET /scooters/1` → `200` z identyczną treścią; `test_create_then_read` przeszedł|Nowa aplikacja na test|
|Brak zasobu|Pusty magazyn; `GET /scooters/999`|`404`, `{"detail": "Scooter not found"}`|`404`, `{"detail":"Scooter not found"}`; `test_not_found` przeszedł|Nowa aplikacja na test|
|Błędne dane|Pusty magazyn; `POST /scooters` z `{"id": 0, "name": "", "model": "X"}`|`422`; `GET /scooters` nadal zwraca `[]` (stan bez zmian)|`422`; `GET /scooters` nadal `[]`; `test_invalid_data_leaves_state_unchanged` przeszedł|Nowa aplikacja na test|
|Konflikt|Dodana hulajnoga `id=1`; ponowne `POST /scooters` z `id=1` i inną nazwą|`409`, `{"detail": "Scooter with this ID already exists"}`; `GET /scooters/1` nadal zwraca oryginalne dane|`409`, `{"detail":"Scooter with this ID already exists"}`; `GET /scooters/1` nadal zwraca nazwę `Hulajnoga 1`; `test_duplicate_id_conflict_keeps_original` przeszedł|Nowa aplikacja na test|
|Reguła biznesowa: dozwolona i niedozwolona operacja|Dodana hulajnoga `id=1` (`available`); `POST /scooters/1/rent` → `200`/`rented`; ponowne `POST /scooters/1/rent` → `409`; `POST /scooters/1/return` → `200`/`available`; kolejne `POST /scooters/1/return` → `409`|Statusy i kody jak w opisie; po odrzuconej operacji status pozostaje bez zmian (potwierdzony przez `GET`)|`rent` → `200`/`rented`; drugi `rent` → `409`, status nadal `rented`; `return` → `200`/`available`; drugi `return` → `409`, status nadal `available`; `test_rent_and_return_rules` przeszedł|Nowa aplikacja na test|
|Wypożyczenie/zwrot nieistniejącej hulajnogi|Pusty magazyn; `POST /scooters/999/rent`, `POST /scooters/999/return`|`404` dla obu operacji|`404` dla obu; `test_rent_and_return_missing_scooter` przeszedł|Nowa aplikacja na test|
|Restart|Uvicorn uruchomiony ręcznie; `POST /scooters` i `GET /scooters/1`; zatrzymanie i ponowne uruchomienie; `GET /scooters/1`|Przed restartem `200` z danymi; po restarcie `404` i pusta lista|Przed restartem `POST` → `201`, `GET /scooters/1` → `200` z danymi; po restarcie `GET /scooters/1` → `404` `Scooter not found`, `GET /scooters` → `200 []` (wykonane ręcznie przez `curl` na uvicornie)|Restart procesu czyści pamięć|

**Wynik testów** (polecenie: `.\.venv\Scripts\python.exe -m pytest -q`): `8 passed` (pytest 8, Python 3.12, Windows, czyste środowisko `.venv` utworzone z `requirements.txt`; polecenie uruchomione w katalogu `lab1`). Pierwsze uruchomienie startowego testu zakończyło się błędem (`1 failed`), bo oczekiwał nazwy `replace-me`; po poprawieniu nazwy na `Scooter Rental Service` i dopisaniu testów domenowych wszystkie przechodzą.

### Eksperyment z restartem (HTTP)

Procedura (bez `--reload` i bez zmian w kodzie podczas eksperymentu):

```powershell
# Terminal 1
.\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8101

# Terminal 2
Invoke-RestMethod -Method Post http://localhost:8101/scooters -ContentType "application/json" -Body '{"id":1,"name":"Hulajnoga 1","model":"Xiaomi Mi 4 Pro"}'
Invoke-RestMethod http://localhost:8101/scooters/1

# Terminal 1: Ctrl+C, a potem ponowne uruchomienie tego samego polecenia

# Terminal 2
Invoke-RestMethod http://localhost:8101/scooters/1
```

**Rezultat (wykonane, `uvicorn` na porcie 8101, `curl`):**

- przed restartem: `POST /scooters` → `201`, `GET /scooters/1` → `200` `{"id":1,"name":"Hulajnoga 1","model":"Xiaomi Mi 4 Pro","status":"available"}`,
- po restarcie: `GET /scooters/1` → `404` `{"detail":"Scooter not found"}`, `GET /scooters` → `200 []`.

**Dlaczego dane przetrwały między żądaniami, ale nie restart procesu.** Magazyn to słownik `app.state.scooters` tworzony raz przez `create_app()` przy starcie procesu. Wszystkie żądania obsługiwane przez ten sam proces widzą ten sam słownik, więc zapis jest widoczny przy kolejnym odczycie. Dane żyją wyłącznie w pamięci RAM tego procesu - po jego zatrzymaniu pamięć jest zwalniana, a nowy proces wywołuje `create_app()` od zera i dostaje pusty słownik. Nic nie zapisujemy na dysku ani w bazie.

## 5. Porównanie architektur

Rozważany system: flota hulajnóg + płatności za hulajnogi (pozostałe usługi z planu, czyli ubezpieczenia i serwis, działałyby analogicznie).

**Monolit** - jeden proces, jedna baza, wywołania funkcji w obrębie jednego programu:

```
+---------------------------------------------+
|  Jeden proces                               |
|  [ Hulajnogi ] <--wywołanie funkcji--> [ Płatności ] |
|            \                    /           |
|             +--- wspólna baza ---+           |
+---------------------------------------------+
```

**Modularny monolit** - jeden proces, ale moduły z jasnymi granicami i własnymi danymi:

```
+---------------------------------------------+
|  Jeden proces                               |
|  [ Moduł Hulajnogi ] --interfejs--> [ Moduł Płatności ] |
|     (własne tabele)                (własne tabele)    |
|            \                    /           |
|             +--- jedna baza ----+           |
+---------------------------------------------+
```

**Mikrousługi** - osobne procesy, własne dane, komunikacja po HTTP:

```
[ Scooter Rental Service ]  <--- HTTP/JSON --->  [ Payment Service ]
  proces 1, port 8101                             proces 2, inny port
  własne dane: hulajnogi                          własne dane: płatności
```

**1. Dlaczego ta usługa może być mikrousługą i czym różni się od klasy/modułu?** Ma wyraźnie wydzieloną odpowiedzialność (flota i statusy), własne dane i własny publiczny kontrakt HTTP, a inny kod nie sięga do jej danych bezpośrednio. Od klasy czy modułu różni się tym, że jest osobnym procesem: można ją uruchomić, wdrożyć, skalować i zrestartować niezależnie, a komunikacja odbywa się przez sieć, nie przez wywołanie funkcji. Moduł działa w tym samym procesie i uległby awarii razem z resztą programu.

**2. Jak wyglądałby system jako monolit?** Jedna aplikacja z modułami „hulajnogi" i „płatności", wspólną bazą i jedną transakcją: sprawdzenie, czy hulajnoga istnieje, i zapis płatności w jednym wywołaniu, bez sieci pomiędzy.

**3. Co zmieni podział na usługi?**

- _Koszty sieci:_ każde wypożyczenie wymaga wywołania HTTP (opóźnienie, serializacja JSON, timeouty), zamiast taniego wywołania funkcji.
- _Awarie zależności:_ jeśli usługa floty jest niedostępna, usługa płatności nie może utworzyć płatności (patrz zachowanie `503` w sekcji 1); w monolicie awaria jednego modułu zwykle oznacza awarię całości, ale nie ma problemu częściowych awarii.
- _Spójność danych:_ nie ma wspólnej transakcji - dane w dwóch usługach mogą się rozjechać (np. hulajnoga zostanie usunięta, a płatność za nią już istnieje), więc trzeba to świadomie obsłużyć.
- _Zyski:_ niezależne wdrażanie i skalowanie, wyraźny właściciel danych, możliwość pracy zespołów niezależnie.

**4. Którą architekturę wybrałbym dla obecnej skali problemu?** Dla obecnej skali (jedna prosta domena, pamięć w procesie, brak wielu zespołów ani dużego ruchu) wystarczy **modularny monolit**: daje porządek i granice modułów bez kosztów sieci i problemów ze spójnością. Mikrousługi mają sens, gdy pojawi się potrzeba niezależnego skalowania lub wdrażania albo osobnych zespołów. Na potrzeby tego kursu usługa jest jednak od początku budowana jako mikrousługa, by ćwiczyć jej granice i kontrakt HTTP.

## 6. Dokumentacja wykorzystana podczas pracy

|Odnośnik do fragmentu|Rozwiązywany problem|Co zastosowano w kodzie|Jak sprawdzono działanie|
|---|---|---|---|
|[FastAPI: Request Body](https://fastapi.tiangolo.com/tutorial/body/)|Walidacja danych wejściowych przy tworzeniu hulajnogi|Model `ScooterCreate` (Pydantic) z `Field(gt=0)` oraz `min_length`/`max_length`; typ `Literal` dla statusu|Test z błędnymi danymi oczekujący `422` i niezmienionego stanu|
|[FastAPI: Handling Errors](https://fastapi.tiangolo.com/tutorial/handling-errors/)|Zwracanie `404` i `409` z czytelnym komunikatem|`HTTPException(status_code=..., detail=...)` przy braku zasobu, duplikacie i niedozwolonej zmianie statusu|Testy sprawdzające kod i treść `detail` dla 404 i 409|
|[FastAPI: Testing](https://fastapi.tiangolo.com/tutorial/testing/)|Testowanie API bez uruchamiania serwera i z izolowanym stanem|`TestClient` z fixture tworzącą nową aplikację przez `create_app()` w każdym teście|Uruchomienie `pytest -q`; każdy test zaczyna od pustego magazynu|

## 7. Ograniczenia, autorzy i AI

**Ograniczenia:**

- Dane są tylko w pamięci procesu: po restarcie znikają, a kilka instancji usługi (np. kilka procesów) ma osobne, niezależne magazyny bez wspólnego stanu.
- Identyfikatory nadaje klient i są unikalne tylko w obrębie jednej instancji.
- Status `maintenance` istnieje w modelu, ale brak endpointu, który do niego prowadzi, ani sposobu jego opuszczenia.
- Stacje (miejsca wypożyczenia i zwrotu) nie są jeszcze modelowane - usługa śledzi tylko status hulajnogi, nie to, na której stacji stoi.
- Brak usuwania i edycji hulajnóg, brak paginacji listy, brak uwierzytelniania.
- Brak obsługi współbieżności: operacje wypożyczenia nie są chronione blokadą, co przy jednym procesie i synchronicznych endpointach FastAPI jest w praktyce mało istotne, ale nie byłoby bezpieczne przy bazie i wielu instancjach.
- Brak historii wypożyczeń - za to ma odpowiadać druga usługa.

**Autorzy i wkład:**
- **[Oscar Borowiec]** - model danych i walidacja (`ScooterCreate`, `Scooter`), endpointy `GET /health`, `GET /scooters`, `GET /scooters/{id}`, `POST /scooters`, sekcje README 1-3.
- **[Bartłomiej Bogdan]** - logika wypożyczenia i zwrotu (`rent`, `return`, kody `409`), testy pytest, eksperyment z restartem, sekcje README 4 i 6.
- **Wspólnie** - wzajemny przegląd kodu, sekcja 5 (porównanie architektur), sekcja 7, końcowe sprawdzenie instalacji w czystym środowisku. 

**AI:** 
- Narzędzie: Claude (Anthropic).
- Do czego użyto: szkic README, napisanie i uruchomienie testów

 Weryfikacja: uruchomienie `pytest` (8 testów), ręczny eksperyment z restartem na `uvicorn`, przeczytanie i zrozumienie całego kodu przez obu autorów.

---

# LAB2 — baza SQLite i cache Redis

Sekcje 1–7 powyżej to dokumentacja z LAB1, zostawiona bez zmian. Poniżej opisuję, co zmieniło się w LAB2. Kontrakt API (ścieżki, kody, kształt JSON) z sekcji 3 nadal obowiązuje. Nowe są tylko nagłówek `X-Cache` przy `GET /scooters/{id}` i opcjonalny endpoint `/ready`.

## 8. Zmiany i decyzje

- **Co zachowano z LAB1:** temat (flota hulajnóg), fabrykę `create_app()`, modele Pydantic `ScooterCreate` i `Scooter`, wszystkie endpointy i ich kody, regułę biznesową (`rent` tylko z `available`, `return` tylko z `rented`), komunikaty `detail` i wszystkie testy LAB1 z niezmienionymi asercjami (`tests/test_lab1_api.py`).
- **Co zmieniono i dlaczego:** słownik `app.state.scooters` zastąpiła tabela `scooters` w SQLite. Wcześniej dane znikały przy restarcie procesu (eksperyment z sekcji 4). Szczegóły hulajnogi (`GET /scooters/{id}`) są teraz cache'owane w Redis według wzorca cache-aside. Kod podzielono na moduły:

  | Plik | Rola |
  |---|---|
  | `app/main.py` | `create_app(database_url=None, redis_client=None)`, `lifespan`, endpointy, mapowanie wyjątków na HTTP |
  | `app/models.py` | modele Pydantic z LAB1 (`from_attributes=True` w `Scooter`) |
  | `app/db_models.py` | model ORM `ScooterRow` (tabela `scooters`) |
  | `app/database.py` | `Base`, `make_database()`: silnik i fabryka sesji, `PRAGMA foreign_keys=ON` (z pakietu LAB2) |
  | `app/repository.py` | `ScooterRepository`: jedna sesja na operację, reguła, commit i rollback |
  | `app/cache.py` | `JsonCache` i `make_redis()`: krótkie timeouty, brak ponowień (z pakietu LAB2) |

- **Właściciel danych i granice drugiej usługi:** tabelę `scooters` zapisuje tylko ta usługa i tylko przez `ScooterRepository`. Planowana druga usługa (Payment Service, sekcja 1) **nie** dostaje dostępu do tej bazy ani do kluczy Redis. Trzyma u siebie tylko `scooter_id` i pyta o hulajnogę przez `GET /scooters/{id}`.

### Tabela decyzji

| Pytanie | Odpowiedź i uzasadnienie |
|---|---|
| Jakie dane muszą przetrwać restart? | Rejestr hulajnóg (`id`, `name`, `model`) i **aktualny status**. Gdyby status znikał po restarcie, wypożyczona hulajnoga wróciłaby jako `available` i ktoś mógłby wypożyczyć ją drugi raz. |
| Jakie tabele i powiązania są potrzebne? | Jedna tabela `scooters`. Na tym etapie nie ma innych encji w tej usłudze, więc nie ma kluczy obcych. `PRAGMA foreign_keys=ON` jest włączone na przyszłość, np. dla tabeli stacji. |
| Która usługa może je zapisywać? | Tylko Scooter Rental Service, przez `ScooterRepository`. |
| Których danych drugiej usługi tu nie zapisujemy? | Płatności (`amount`, status płatności, kto płacił), danych klientów, historii wypożyczeń. Nie przechowujemy też kopii danych z innych usług. |
| Co chroni baza, a co reguła biznesowa? | **Baza:** unikalność `id` (klucz główny), `id > 0` i dozwolone wartości statusu (`CHECK status IN ('available','rented','maintenance')`), pola `NOT NULL`. **Reguła w repozytorium:** dozwolone *przejścia* między statusami (`available → rented`, `rented → available`). Bazie wystarczy, że status jest poprawną wartością. Czy dana zmiana ma sens, ocenia kod. |
| Jaki odczyt cache'ujemy i jak długo może być nieaktualny? | `GET /scooters/{id}`. To odczyt, o który będzie pytać druga usługa (Payment Service) i klient przed wypożyczeniem. Przy sprawnym Redis odpowiedź jest zawsze aktualna, bo każda zmiana statusu usuwa kopię po commicie. Nieaktualna może być tylko po **nieudanym** unieważnieniu, najdłużej do końca TTL (60 s). Lista `GET /scooters` nie jest cache'owana, bo unieważnianie listy przy każdej zmianie jest trudniejsze, a zysk mały. |
| Jaki prefiks, klucz, TTL i sposób unieważnienia? | Prefiks `CACHE_PREFIX=lab2:131409:scooter-service` (numer albumu). Klucz `<prefiks>:scooter:<id>`, np. `lab2:131409:scooter-service:scooter:1`. TTL 60 s (`CACHE_TTL_SECONDS`). Unieważnianie: `cache.delete(id)` **po commicie** w `rent` i `return`. `POST /scooters` nie unieważnia, bo nowej hulajnogi nie było w cache (404 nie jest cache'owane). |

### Reguła biznesowa w bazie

Kolejność w `ScooterRepository._change_status` jest taka: **odczyt stanu → sprawdzenie reguły → zmiana → commit**. Wszystko dzieje się w jednym bloku `with sessions.begin()`. Jeśli reguła rzuci `ScooterStateError`, blok kończy się wyjątkiem i SQLAlchemy robi rollback. Cache nie jest wtedy ruszany.

| Operacja | Stan początkowy | Wynik | Stan po operacji |
|---|---|---|---|
| `POST /scooters/1/rent` (dozwolona) | `available` | `200`, `status: rented` | baza: `rented`, kopia w cache usunięta |
| `POST /scooters/1/rent` (odrzucona) | `rented` | `409 {"detail": "Scooter is not available for rental"}` | baza: nadal `rented`, cache bez zmian |
| `POST /scooters` z istniejącym `id` | hulajnoga `id=1` istnieje | `409 {"detail": "Scooter with this ID already exists"}` | oryginalny rekord bez zmian |

Duplikat jest wykrywany przed zapisem (`db.get`). Gdyby dwa żądania przeszły to sprawdzenie jednocześnie, klucz główny w bazie odrzuci drugie, a `IntegrityError` zostanie zamieniony na `409`. Na 409 mapujemy wyłącznie `IntegrityError`. Inne błędy bazy nie są ukrywane pod tym kodem.

### Cache-aside: `GET /scooters/{id}`

1. `cache.get(id)`: przy trafieniu odpowiedź z cache i `X-Cache: HIT`. Repozytorium nie jest wtedy wywoływane.
2. Przy chybieniu (`MISS`) odczyt z repozytorium. Brak rekordu daje `404`, którego nie zapisujemy w cache. Rekord jest zapisywany jako `Scooter.model_dump(mode="json")` z TTL. Nie zapisujemy obiektu ORM ani sesji.
3. Gdy Redis jest niedostępny przy GET albo SET, odpowiedź pochodzi z bazy z nagłówkiem `X-Cache: BYPASS`.

Wartości nagłówka `X-Cache`: `HIT`, `MISS`, `BYPASS`.

### Rozszerzenie: `GET /ready`

`/health` z LAB1 zostaje bez zmian (proces żyje). `/ready` sprawdza zależności: `SELECT 1` w bazie i `PING` w Redis.

| Baza | Redis | Kod | Treść |
|---|---|---|---|
| działa | działa | 200 | `{"status": "ok", ..., "database": "up", "cache": "up"}` |
| działa | nie działa | 200 | `{"status": "degraded", ..., "cache": "down"}` |
| nie działa | dowolnie | 503 | `{"status": "error", ..., "database": "down"}` |

## 9. Uruchomienie (LAB2)

**Wymagania:** Python 3.12+ (sprawdzone na 3.14), PowerShell. Redis 7 jest potrzebny tylko do ręcznych prób cache. Testy automatyczne go nie wymagają, a aplikacja bez Redisa działa w trybie `BYPASS`.

**Konfiguracja (zmienne środowiskowe):**

| Zmienna | Wartość domyślna | Znaczenie |
|---|---|---|
| `DATABASE_URL` | `sqlite:///./app.db` | plik bazy, względem katalogu, z którego uruchamiany jest Uvicorn (tu: `lab2/app.db`) |
| `REDIS_URL` | `redis://localhost:6379/0` | adres Redis |
| `CACHE_PREFIX` | **brak, wymagana** | prefiks kluczy; bez niej aplikacja nie wystartuje (`RuntimeError`) |
| `CACHE_TTL_SECONDS` | `60` | czas życia kopii w cache |

Schemat tworzy `Base.metadata.create_all(engine)` w `lifespan` przy każdym starcie. Tworzy tylko brakujące tabele, nie kasuje danych i nie zmienia istniejących kolumn. Zmiana kolumn wymagałaby migracji, np. Alembic. Plik `*.db` jest w `.gitignore`.

```powershell
cd lab2
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pytest -q

# Redis lokalnie (Docker); przy kolejnym uruchomieniu: docker start lab2-redis
docker run --name lab2-redis -p 127.0.0.1:6379:6379 -d redis:7-alpine

$env:DATABASE_URL = 'sqlite:///./app.db'
$env:REDIS_URL = 'redis://localhost:6379/0'
$env:CACHE_PREFIX = 'lab2:131409:scooter-service'
$env:CACHE_TTL_SECONDS = '60'
.\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8101
```

Sprawdzenie: `curl.exe -i http://localhost:8101/scooters/1` (nagłówek `x-cache`), `curl.exe -i http://localhost:8101/ready`.

W PowerShell 5.1 ciało JSON najłatwiej podać z pliku. Zapis w wierszu poleceń psuje się na cudzysłowach:

```powershell
'{"id":1,"name":"Hulajnoga 1","model":"Xiaomi Mi 4 Pro"}' | Out-File -Encoding ascii body.json
curl.exe -i -X POST http://localhost:8101/scooters -H "Content-Type: application/json" --data-binary "@body.json"
```

**Reset danych:** zatrzymaj Uvicorna i usuń `lab2/app.db`. W Redis usuń **tylko własny klucz**: `docker exec lab2-redis redis-cli DEL lab2:131409:scooter-service:scooter:1`. Nie używaj `FLUSHALL` ani `FLUSHDB`.

## 10. Dowody

### Testy automatyczne

Polecenie: `.\.venv\Scripts\python.exe -m pytest -q` w katalogu `lab2`. Wynik: **`19 passed, 1 warning`** (Python 3.14, Windows). Jedyne ostrzeżenie (`DeprecationWarning` o `anyio.abc.BlockingPortal`) pochodzi z biblioteki Starlette (`testclient.py`), a nie z naszego kodu.

Fixture w `tests/conftest.py` daje każdemu testowi świeżą bazę `sqlite:///<tmp_path>/test.db`, pusty zamiennik `MemoryRedis` i ustawia `CACHE_PREFIX` przez `monkeypatch`. Aplikacja powstaje przez `create_app(database_url=..., redis_client=...)` w `TestClient`, więc `lifespan` działa jak w prawdziwym uruchomieniu.

| Plik | Testy |
|---|---|
| `tests/test_lab1_api.py` | 8 testów LAB1 (health, lista/szczegóły, zapis→odczyt, 404, 422 bez zmiany stanu, 409 duplikat, reguła rent/return, 404 dla rent/return). Asercje bez zmian, teraz na bazie SQLite. |
| `tests/test_lab2_storage_cache.py` | 4 wymagane testy LAB2 i 7 dodatkowych, opisane niżej |

**Cztery wymagane testy LAB2:**

| Test | Co wykazuje |
|---|---|
| `test_data_survives_new_app_instance_with_empty_cache` | **Trwałość:** zapis i `rent`, zamknięcie aplikacji (koniec `lifespan`), nowa instancja z tą samą bazą i **nowym pustym `MemoryRedis`**. `GET` zwraca `rented` z `X-Cache: MISS`, czyli z bazy. |
| `test_miss_then_hit_does_not_touch_repository` | **HIT/MISS:** pierwszy odczyt `MISS` (kopia zapisana z TTL = 60), drugi `HIT`. Licznik (`monkeypatch` na `repository.get`) pokazuje jedno wywołanie repozytorium. |
| `test_rent_and_return_invalidate_cache` | **Unieważnienie:** cache wypełniony, `rent` usuwa klucz, kolejny `GET` to `MISS` z nowym statusem `rented`, potem `HIT`. To samo dla `return`. |
| `test_cache_outage_bypasses_and_still_commits` | **Awaria cache:** `client.down = True`. `GET` zwraca 200 z `BYPASS`, `rent` zwraca 200, a zmiana jest zatwierdzona w bazie. |

**Testy dodatkowe:** nieudany `SET` daje `BYPASS` z danymi z bazy. Nieudane unieważnienie zostawia starą wartość (`HIT` ze starym statusem, w bazie nowy). Odrzucony `rent` (409) nie zmienia bazy ani kopii w cache. `404` nie trafia do cache. Uszkodzony wpis w cache powoduje odczyt z bazy (`MISS`). Brak `CACHE_PREFIX` blokuje start. `/ready` zwraca `degraded` przy awarii Redis.

Zamiennik `MemoryRedis` **nie symuluje upływu TTL**, dlatego wygaśnięcie sprawdza się ręcznie na prawdziwym Redis.

### Próby ręczne przez HTTP (prawdziwy Uvicorn, port 8101)

| Scenariusz | Stan początkowy i żądanie | Oczekiwany wynik | Wynik rzeczywisty | Reset |
|---|---|---|---|---|
| Zapis i odczyt po restarcie bez cache | Pusta baza, Redis niedostępny. `POST /scooters` (`id=1`), `POST /scooters/1/rent`, zatrzymanie Uvicorna, ponowny start, `GET /scooters/1`, `GET /scooters` | Po restarcie `200` i `status: rented` | `POST` → `201`, `rent` → `200 rented`. Po restarcie `GET /scooters/1` → `200 {"id":1,...,"status":"rented"}`, `x-cache: BYPASS`; `GET /scooters` → lista z tą hulajnogą. **Dane przetrwały restart** (w LAB1 po restarcie było `404`). | usunięcie `app.db` |
| Reguła: sukces i odrzucenie bez zmiany | Hulajnoga `id=1` ze statusem `available`. `rent`, drugi `rent`, ponowny duplikat `POST` | `200`, potem `409` i status bez zmian; duplikat `409` | `rent` → `200 rented`; drugi `rent` → `409 {"detail":"Scooter is not available for rental"}`; `GET` nadal `rented`; duplikat `POST` → `409 {"detail":"Scooter with this ID already exists"}` | usunięcie `app.db` |
| Awaria GET, SET, DELETE cache | Redis niedostępny (brak serwera na `localhost:6379`). `GET /scooters/1`, `rent`, `/ready` | `GET` 200 z `BYPASS`, zapis działa, `/ready` → `degraded` | `GET` → `200`, `x-cache: BYPASS`; `rent` → `200` i zmiana widoczna w bazie; `/ready` → `200 {"status":"degraded",...,"cache":"down"}`. Odpowiedzi przychodzą od razu dzięki timeoutowi 0,3 s i braku ponowień. | brak |
| Brak `CACHE_PREFIX` | Zmienna usunięta, start Uvicorna | Start przerwany | Proces kończy się z `RuntimeError: CACHE_PREFIX environment variable must be set before start` | ustawienie zmiennej |
| MISS → HIT | Redis 7 (`redis:7-alpine` w Dockerze), pusta baza. `POST /scooters` (`id=1`), dwa razy `GET /scooters/1`, `redis-cli TTL`/`GET` klucza | pierwszy `GET` `MISS`, drugi `HIT`; `TTL` ≤ 60 | `POST` → `201`; `EXISTS` przed odczytem → `0`. Pierwszy `GET` → `200`, `x-cache: MISS`; `TTL` → `60`, w Redis JSON `{"id": 1, ..., "status": "available"}`. Drugi `GET` → `200`, `x-cache: HIT`, ta sama treść. Klucz to `lab2:131409:scooter-service:scooter:1` (jedyny klucz z naszym prefiksem). | `DEL` własnego klucza |
| Wygaśnięcie TTL | Kopia w cache (`TTL` → `55`), odczekanie 62 s | po > 60 s `GET` znowu `MISS` (`redis-cli TTL` → `-2`) | Po 62 s `TTL` → `-2` (klucz wygasł); `GET` → `x-cache: MISS` z danymi z bazy, nowa kopia z `TTL` → `60` | — |
| Zmiana i unieważnienie | Kopia `available` w cache (`HIT`). `rent`, `GET`, `GET`, `return`, `GET` | po `rent` `EXISTS` → `0`, `GET` → `MISS` z `rented`, potem `HIT` | `rent` → `200 rented`; `EXISTS` → `0`; `GET` → `MISS` `rented`; kolejny `GET` → `HIT` `rented`. `return` → `200 available`, `EXISTS` → `0`, `GET` → `MISS` `available`. | `DEL` własnego klucza |
| Awaria Redis w trakcie pracy, `/ready` | Kopia w cache, `docker pause lab2-redis`. `rent`, `GET`, `/ready` | zapis działa, `GET` z `BYPASS`, `/ready` → `degraded` | `rent` → `200 rented` w ok. 0,5 s (timeouty 0,3 s), commit w bazie; `GET` → `200`, `x-cache: BYPASS`, `rented`; `/ready` → `200 {"status":"degraded",...,"cache":"down"}`. Po `docker unpause` `/ready` → `{"status":"ok",...,"cache":"up"}`. | `docker unpause lab2-redis` |
| Przywrócenie Redis, możliwa stara wartość | Kopia `available` (`TTL` 60), `docker stop lab2-redis`, `rent` (commit OK, `DELETE` nieudany), `docker start lab2-redis` | `GET` → `HIT` ze **starym** statusem, po TTL → `MISS` z aktualnym | Po starcie Redis klucz wrócił z dysku (`TTL` → `55`). `GET` → `x-cache: HIT` `{"status":"available"}`, a w bazie `SELECT id, status FROM scooters` → `(1, 'rented')`: **stara wartość**. Po wygaśnięciu (`TTL` → `-2`) `GET` → `MISS` `{"status":"rented"}`. | `DEL` własnego klucza |
| Restart aplikacji przy działającym Redis | Hulajnoga `rented` w bazie. Zatrzymanie Uvicorna, `DEL` klucza, ponowny start | dane z bazy, `MISS`, potem `HIT` | `GET /scooters/1` → `MISS` `rented`, kolejny → `HIT`; `GET /scooters` → lista z hulajnogą; `/ready` → `ok` | usunięcie `app.db`, `DEL` klucza |

**Obserwacja przy próbie ze starą wartością.** Najpierw zasymulowaliśmy awarię przez `docker pause lab2-redis`. Wtedy stara wartość **nie** została: `rent` trwał ok. 0,5 s (timeout), ale zamrożony Redis miał już komendę `DEL` w buforze TCP i wykonał ją po `docker unpause`. Kolejny `GET` dał `MISS` z poprawnym `rented`. Wniosek: timeout po stronie klienta nie oznacza, że operacja nie została wykonana. Dopiero `docker stop` (zerwane połączenie, a klucz odtworzony z pliku RDB przy starcie) pokazał scenariusz ze starą wartością do końca TTL.

Wszystkie próby wykonano 2026-11-09 na Windows 11, Python 3.14, Redis 7 (`redis:7-alpine`) w Docker Desktop, Uvicorn na porcie 8101, `CACHE_PREFIX=lab2:131409:scooter-service`. Używaliśmy tylko własnego klucza (`DEL`), bez `FLUSHALL`/`FLUSHDB`.

## 11. Porównanie i ograniczenia

**Co zmieniło się dla klienta API, a co wewnątrz usługi?** Dla klienta prawie nic: te same ścieżki, kody i JSON. Doszedł nagłówek `X-Cache` i `/ready`. Najważniejsza różnica jest taka, że dane nie znikają po restarcie. Wewnątrz usługi słownik w pamięci zastąpiły SQLite i repozytorium z transakcjami, a odczyt szczegółów przechodzi przez cache.

**Dlaczego baza i cache nie zmieniają automatycznie aplikacji w system mikroserwisowy?** Nadal jest jeden proces z jedną odpowiedzialnością. Baza i Redis to szczegóły implementacji tej usługi. System mikroserwisowy powstanie dopiero wtedy, gdy obok będzie działać druga niezależna usługa z własnymi danymi, komunikująca się przez HTTP (LAB3).

**Czy druga usługa powinna pisać do tych samych tabel?** Nie. Gdyby Payment Service zmieniał `scooters.status` bezpośrednio, ominąłby regułę z repozytorium i unieważnianie cache. W Redis zostałaby stara kopia, a reguła „nie wypożyczysz zajętej hulajnogi” przestałaby być pilnowana w jednym miejscu. Druga usługa korzysta wyłącznie z API.

**Jakie skutki ma awaria procesu aplikacji, Redis i bazy?**
- *Proces aplikacji:* usługa nie odpowiada, ale dane w SQLite zostają. Po restarcie działa dalej (pierwszy odczyt `MISS`).
- *Redis:* usługa działa w trybie `BYPASS`, czyta i zapisuje bezpośrednio w bazie, tylko wolniej. Nieudane unieważnienie może zostawić starą kopię do końca TTL.
- *Baza:* usługa nie może bezpiecznie odpowiadać. `/ready` zwraca `503`. Cache nie zastępuje bazy, bo przechowuje tylko część danych i wygasa.

**Jakie opóźnienie aktualizacji dopuszcza odbiorca?** Status hulajnogi decyduje o tym, czy klient może ją wypożyczyć. Nieaktualny status `available` przy faktycznym `rented` skończyłby się dla klienta komunikatem `409` przy próbie wypożyczenia. Reguła jest sprawdzana na bazie, nie na cache, więc podwójnego wypożyczenia nie będzie, ale klient dostałby mylącą informację. Dlatego TTL jest krótki (60 s), a unieważnianie odbywa się po każdej zmianie. Opis hulajnogi (`name`, `model`) mógłby mieć dłuższy TTL.

**Co wymaga sprawdzenia przy zmianie SQLite na PostgreSQL?** Adres `DATABASE_URL` i sterownik (`psycopg`). Opcję `check_same_thread`, która dotyczy tylko SQLite (`make_database` ustawia ją tylko dla `sqlite`). Zachowanie `CHECK`, `PRAGMA foreign_keys`, która jest specyficzna dla SQLite (PostgreSQL zawsze sprawdza klucze obce). Pulę połączeń, poziom izolacji transakcji i blokady przy współbieżnym `rent` (np. `SELECT ... FOR UPDATE`). Migracje schematu zamiast `create_all`.

**Analiza z części A w odniesieniu do własnej domeny:**
- *Dlaczego dane przetrwały nowy proces?* Są w pliku `app.db` na dysku, a nie w pamięci procesu. Nowy proces otwiera ten sam plik.
- *Co pokazuje HIT, a czego nie dowodzi?* Pokazuje, że odpowiedź pochodziła z Redisa, a repozytorium nie zostało wywołane (test z licznikiem). Nie dowodzi, że odpowiedź jest szybsza. Przy lokalnym SQLite i jednym rekordzie różnica może być pomijalna albo odwrotna, bo dochodzi narzut sieci do Redisa.
- *Dlaczego błąd zapisu nie powinien zatwierdzić części danych?* Częściowy zapis zostawiłby niespójny stan, np. hulajnogę w statusie niepasującym do reguły. Transakcja (`sessions.begin()`) zatwierdza wszystko albo nic.
- *Dlaczego obsługujemy awarię GET, SET i DELETE?* Każda z tych operacji może trafić na niedziałający Redis. Cache jest opcjonalny, więc żadna jego awaria nie może zamienić się w błąd 500 ani cofnąć commitu w bazie.
- *Co grozi po nieudanym unieważnieniu?* Stara kopia (np. `available` po `rent`) zostaje w Redis do końca TTL i klienci ją widzą. Pokazuje to test `test_failed_invalidation_can_leave_stale_value_until_ttl`.

**Ograniczenia:**
- **Nieudane unieważnienie:** po awarii Redisa w chwili `DELETE` stara wartość może być zwracana do 60 s.
- **Współbieżność:** cache-aside nie gwarantuje ścisłej spójności. Żądanie A może odczytać stary rekord (MISS), żądanie B zmienić status i usunąć klucz, a A dopiero potem zapisać starą wartość do cache. Wypożyczenie też nie jest atomowe przy wielu instancjach: dwa równoległe `rent` mogą oba odczytać `available`. Przy jednym procesie i SQLite ryzyko jest małe. W PostgreSQL rozwiązałaby to blokada wiersza albo warunkowy `UPDATE ... WHERE status = 'available'`.
- **Zmiany schematu:** `create_all` nie migruje istniejących kolumn. Zmiana modelu wymaga usunięcia lokalnej bazy albo migracji (Alembic).
- **Zakres:** lista `GET /scooters` nie jest cache'owana. Wciąż nie ma operacji ustawiającej `maintenance`, usuwania ani edycji hulajnóg.

**Czy cache jest właściwy dla odbiorcy?** Dla odczytu szczegółów hulajnogi tak, w ograniczonym zakresie: odczyt jest częsty (klient przed wypożyczeniem, w przyszłości Payment Service), a reguła i tak jest sprawdzana na bazie, więc nieaktualny cache nie pozwoli wypożyczyć zajętej hulajnogi. Przy obecnej skali (SQLite, jeden proces) cache nie jest potrzebny wydajnościowo. Stosujemy go, żeby przećwiczyć mechanizm i jego ograniczenia.

## 12. Dokumentacja LAB2 i autorzy

| Źródło | Problem | Zastosowanie | Weryfikacja |
|---|---|---|---|
| [SQLAlchemy 2.0: Session Basics – Framing out a begin / commit / rollback block](https://docs.sqlalchemy.org/en/20/orm/session_basics.html#framing-out-a-begin-commit-rollback-block) | Jak zapewnić, że odrzucona operacja (409) nie zostawi częściowej zmiany i że sesja zostanie zamknięta | `with self.sessions.begin() as db:` w `ScooterRepository`: commit przy normalnym wyjściu, rollback przy wyjątku, zamknięcie sesji w obu przypadkach. Jedna sesja na operację. | `test_rejected_rent_rolls_back_and_keeps_cache` i `test_duplicate_id_conflict_keeps_original`: po 409 baza bez zmian |
| [redis-py: Retry Helpers / Connection](https://redis.readthedocs.io/en/stable/retry.html) i [`Redis.from_url`](https://redis.readthedocs.io/en/stable/connections.html) | Przy niedziałającym Redisie każde żądanie wisiało na domyślnych ponowieniach połączenia | `make_redis()`: `socket_connect_timeout=0.3`, `socket_timeout=0.3`, `retry=Retry(NoBackoff(), 0)`, `decode_responses=True` | Próba ręczna bez Redisa: `GET` od razu zwraca `200` z `x-cache: BYPASS`, `/ready` → `degraded` |
| [FastAPI: Lifespan Events](https://fastapi.tiangolo.com/advanced/events/) | Gdzie tworzyć silnik bazy i klienta Redis raz na aplikację i jak je zamknąć | `lifespan` w `create_app()`: tworzy `engine`, `repository`, `cache`, zapisuje je w `app.state`, po `yield` wywołuje `client.close()` i `engine.dispose()` | Testy uruchamiają `TestClient` jako context manager. `test_data_survives_new_app_instance_with_empty_cache` zamyka pierwszą instancję i otwiera drugą na tym samym pliku bazy. |

**Autorzy i wkład (LAB2):**
- **Oscar Borowiec (nr albumu 131409):** warstwa bazy danych: model ORM `ScooterRow` z ograniczeniami `CHECK`/`NOT NULL` (`db_models.py`), `make_database()` (`database.py`), `ScooterRepository` z transakcjami i regułą przejść statusów (`repository.py`), mapowanie `IntegrityError` na `409`, przeniesienie testów LAB1 na SQLite (`conftest.py`, `test_lab1_api.py`), testy trwałości i rollbacku (`test_data_survives_new_app_instance_with_empty_cache`, `test_rejected_rent_rolls_back_and_keeps_cache`, `test_duplicate_id_conflict_keeps_original`), próby ręczne trwałości po restarcie i reguły 409. README: sekcja 8 (zmiany, tabela decyzji, reguła w bazie) i część sekcji 11 (PostgreSQL, granice drugiej usługi).
- **Bartłomiej Bogdan (nr albumu 131407):** warstwa cache: `JsonCache` i `make_redis()` z timeoutami (`cache.py`), cache-aside w `GET /scooters/{id}` z nagłówkiem `X-Cache`, unieważnianie po commicie w `rent`/`return`, endpoint `/ready`, zamiennik `MemoryRedis` i testy cache (`test_miss_then_hit_does_not_touch_repository`, `test_rent_and_return_invalidate_cache`, `test_cache_outage_bypasses_and_still_commits` i testy awarii SET/DELETE), próby ręczne z prawdziwym Redisem w Dockerze (MISS/HIT, TTL, unieważnienie, stara wartość). README: sekcje 9 i 10.
- **Wspólnie:** `lifespan` i `create_app(database_url, redis_client)` w `main.py`, wzajemny przegląd kodu, sekcja 11 (porównanie, skutki awarii, ograniczenia), sekcja 12 (źródła dokumentacji), końcowe uruchomienie testów i prób w czystym środowisku.

**AI:**
- Narzędzie: Claude (Anthropic), Claude Code.
- Zakres: przeniesienie magazynu na SQLAlchemy (`db_models.py`, `repository.py`), integracja `JsonCache` z endpointami, testy LAB2, szkic README LAB2, pomoc przy wykonaniu i opisaniu prób ręcznych z Redisem.
- Weryfikacja: `pytest -q` (19 testów), ręczne uruchomienie Uvicorna z prawdziwym Redisem (Docker) i sprawdzenie przez `curl` i `redis-cli` (trwałość po restarcie, 409 bez zmiany stanu, MISS/HIT, TTL, unieważnienie, BYPASS, stara wartość po nieudanym `DELETE`), przeczytanie i zrozumienie kodu przez obu autorów.

**Kolejny etap (LAB3):** pierwsza usługa zostaje bez zmian w zakresie danych. Powstaje druga usługa, Payment Service, z własnym magazynem płatności. Przy tworzeniu płatności pyta o hulajnogę przez `GET /scooters/{id}` (odnajdywaną przez Eurekę po nazwie logicznej) i nie zapisuje danych hulajnogi u siebie.

---

# LAB3 — rejestracja i odnajdywanie usług (Eureka)

Sekcje 1–12 opisują LAB1 i LAB2. W LAB3 usługa floty zachowuje swoje API, bazę SQLite i cache Redis bez zmian. Dochodzi do niej rejestracja w Eurece. Powstaje też druga, niezależna usługa: Payment Service.

## 13. Usługi i granice odpowiedzialności

| Usługa | Odpowiedzialność | Właściciel danych | Nazwa w Eurece | Port |
|---|---|---|---|---:|
| Scooter Rental Service (`scooter-service/`) | Rejestr hulajnóg, ich status, reguła wypożyczenia i zwrotu (LAB1), trwałość i cache (LAB2) | Tabela `scooters` w SQLite (`app.db`) i klucze Redis `lab3:131409:scooter-service:*` | `SCOOTER-SERVICE` | 8101 |
| Payment Service (`payment-service/`) | Rejestrowanie płatności za hulajnogi i ich statusu (`pending` → `paid`) | Płatności `id`, `scooter_id`, `amount`, `status`, przechowywane w pamięci procesu | `PAYMENT-SERVICE` | 8102 |
| Eureka Server (`eureka-server/`) | Rejestr instancji: nazwa logiczna → adres i port. Nie przekazuje danych domenowych. | Wpisy rejestru (nie dane biznesowe) | — | 8761 |

**Granice:**
- Payment Service **nie** ma dostępu do bazy ani do Redisa usługi floty. Trzyma tylko odniesienie `scooter_id`, a dane hulajnogi czyta wyłącznie przez `GET /scooters/{id}`. Nie zapisuje ich kopii.
- Payment Service **nie** zmienia statusu hulajnogi. `rent` i `return` zostają w usłudze floty, więc reguła „nie wypożyczysz zajętej hulajnogi” jest pilnowana w jednym miejscu.
- Payment Service przechowuje płatności w pamięci procesu. Na LAB3 to wystarcza: instrukcja dopuszcza mały zbiór danych w pamięci. Po restarcie płatności znikają (sekcja 17). Trwałość można dodać później, tak jak w LAB2.
- Sprawdzenie, czy hulajnoga istnieje, jest zdalnym odczytem. Nie jest rezerwacją: między odczytem a zapisem płatności stan hulajnogi może się zmienić.

**Endpointy Payment Service:**

| Metoda i ścieżka | Opis | Kody |
|---|---|---|
| `GET /health` | Proces żyje (nie sprawdza zależności) | 200 |
| `GET /payments` | Lista płatności | 200 |
| `GET /payments/{id}` | Szczegóły płatności (tylko własne dane, bez wywołania zależności) | 200, 404 |
| `POST /payments` | Utworzenie płatności `{"id", "scooter_id", "amount"}`. **Wywołuje `SCOOTER-SERVICE`.** | 201, 404, 409, 422, 502, 503 |
| `POST /payments/{id}/pay` | Opłacenie: tylko z `pending` do `paid` | 200, 404, 409 |
| `GET /payments/{id}/details` | Płatność razem z **aktualnymi** danymi hulajnogi. **Wywołuje `SCOOTER-SERVICE`.** | 200, 404, 502, 503 |

Reguła biznesowa Payment Service: płatność powstaje tylko dla hulajnogi, której istnienie potwierdziła usługa floty. Płatność można opłacić tylko raz (drugi `pay` daje `409 {"detail": "Payment is already paid"}`). Walidacja: `id > 0`, `scooter_id > 0`, `0 < amount ≤ 10000`. Błędne dane dają `422` bez wywołania zależności.

## 14. Konfiguracja i uruchomienie (LAB3)

- **Wersje:** Windows 11, Python 3.14.0, FastAPI 0.162.2, Starlette 0.47.3, Uvicorn 0.54.0, Pydantic 2.14.3, httpx 0.28.1, pytest 8.4.2, `py-eureka-client==0.13.3`, SQLAlchemy 2.0.57, redis-py 6.4.0 (usługa floty), Redis 7 (`redis:7-alpine`), Docker Desktop (Docker 29.9.3). Eureka Server: Spring Boot 4.1.1, Spring Cloud 2025.1.3, Java 21 (obraz `maven:3.9.11-eclipse-temurin-21`).
- **Zależności:** każda usługa ma własny `requirements.txt` i własne `.venv`. Do pliku LAB2 usługi floty dopisano tylko `py-eureka-client==0.13.3`, plik nie został zastąpiony plikiem z demo.
- **Adres Eureka Server:** `EUREKA_SERVER_URL=http://127.0.0.1:8761` (bez `/eureka`). Prefiks ścieżki `eureka_context="/eureka"` jest ustawiony w kodzie (`app/eureka.py`), zgodnie z serwerem Spring Cloud.
- **Rejestr uruchamiany lokalnie przez Docker** (`compose.yaml` zawiera tylko serwis `eureka` z pakietu pomocniczego, port opublikowany na `127.0.0.1:8761`). Panel: <http://localhost:8761/>.
- **Konfiguracja instancji (zmienne środowiskowe):**

  | Zmienna | `SCOOTER-SERVICE` | `PAYMENT-SERVICE` | Znaczenie |
  |---|---|---|---|
  | `EUREKA_SERVER_URL` | `http://127.0.0.1:8761` | `http://127.0.0.1:8761` | adres rejestru |
  | `SERVICE_NAME` | `SCOOTER-SERVICE` | `PAYMENT-SERVICE` | nazwa logiczna (domyślna ustawiona w kodzie) |
  | `SERVICE_PORT` | `8101` | `8102` | port rejestrowany, **musi być równy** `--port` Uvicorna |
  | `INSTANCE_IP` | `127.0.0.1` | `127.0.0.1` | adres osiągalny dla wywołującego (nigdy `0.0.0.0`) |
  | `INSTANCE_HOST` | `localhost` | `localhost` | nazwa hosta tej samej maszyny |
  | `DATABASE_URL`, `REDIS_URL`, `CACHE_PREFIX`, `CACHE_TTL_SECONDS` | jak w LAB2, `CACHE_PREFIX=lab3:131409:scooter-service` | — | zasoby LAB2 |

- **Cykl życia klienta Eureki i zasoby LAB2:** `create_app(database_url=None, redis_client=None, eureka_client=None)` tworzy `EurekaClient` w fabryce, a test może podać zamiennik. Lifespan z LAB2 nazywa się teraz `storage_lifespan`. Nowy `lifespan` go opakowuje: **otwarcie bazy i Redisa → `eureka_client.start()` (rejestracja) → obsługa żądań → `eureka_client.stop()` (wyrejestrowanie) → zamknięcie Redisa i bazy**. Instancja zgłasza się do rejestru dopiero wtedy, gdy ma gotowe zasoby, i wyrejestrowuje się, zanim je zamknie (test `test_eureka_client_started_and_stopped_with_storage`). Payment Service nie ma zasobów LAB2, więc jej lifespan tylko tworzy magazyn w pamięci i uruchamia oraz zatrzymuje klienta.
- `strict_service_error_policy=False`: błąd HTTP zależności dociera do kodu endpointu jako `HTTPError`, więc to my mapujemy go na kod odpowiedzi.

**Uruchomienie** (PowerShell, z katalogu `lab3`; każdy proces w osobnym terminalu, bez `--reload`):

```powershell
# 0. Rejestr i Redis
docker compose up --build -d eureka
docker start lab2-redis      # pierwszy raz: docker run --name lab2-redis -p 127.0.0.1:6379:6379 -d redis:7-alpine

# 1. Terminal 1 - Scooter Rental Service
cd scooter-service
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:EUREKA_SERVER_URL = 'http://127.0.0.1:8761'
$env:SERVICE_NAME = 'SCOOTER-SERVICE'
$env:SERVICE_PORT = '8101'
$env:INSTANCE_IP = '127.0.0.1'
$env:INSTANCE_HOST = 'localhost'
$env:DATABASE_URL = 'sqlite:///./app.db'
$env:REDIS_URL = 'redis://localhost:6379/0'
$env:CACHE_PREFIX = 'lab3:131409:scooter-service'
.\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8101

# 2. Terminal 2 - Payment Service
cd payment-service
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:EUREKA_SERVER_URL = 'http://127.0.0.1:8761'
$env:SERVICE_NAME = 'PAYMENT-SERVICE'
$env:SERVICE_PORT = '8102'
$env:INSTANCE_IP = '127.0.0.1'
$env:INSTANCE_HOST = 'localhost'
.\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8102
```

Po pojawieniu się obu wpisów `UP` w panelu Eureki (do ok. 30 s, bo serwer odświeża swoją listę z opóźnieniem):

```powershell
'{"id":1,"name":"Hulajnoga 1","model":"Xiaomi Mi 4 Pro"}' | Out-File -Encoding ascii scooter.json
curl.exe -i -X POST http://127.0.0.1:8101/scooters -H "Content-Type: application/json" --data-binary "@scooter.json"
'{"id":1,"scooter_id":1,"amount":12.5}' | Out-File -Encoding ascii payment.json
curl.exe -i -X POST http://127.0.0.1:8102/payments -H "Content-Type: application/json" --data-binary "@payment.json"
curl.exe -i http://127.0.0.1:8102/payments/1/details
```

**Testy** (nie wymagają Eureki, Redisa ani sieci):

```powershell
cd scooter-service; .\.venv\Scripts\python.exe -m pytest -q    # 23 passed
cd ..\payment-service; .\.venv\Scripts\python.exe -m pytest -q # 14 passed
```

**Zatrzymanie i reset:** `Ctrl+C` w obu terminalach (poprawne wyrejestrowanie), `docker compose down` (rejestr), `docker stop lab2-redis`. Reset danych: usunięcie `scooter-service/app.db` i własnego klucza `docker exec lab2-redis redis-cli DEL lab3:131409:scooter-service:scooter:1`. Płatności znikają po zatrzymaniu Payment Service. Nie należy używać `FLUSHALL`. Pliki `*.db`, `.venv/` i `.env` są w `.gitignore`. W repozytorium nie ma haseł ani sekretów.

## 15. Kontrakt komunikacji między usługami

- **Usługa wywołująca:** Payment Service (`PAYMENT-SERVICE`).
- **Nazwa logiczna odnajdywanej usługi:** `SCOOTER-SERVICE`. Adres i port wybiera klient Eureki z lokalnej kopii rejestru. W kodzie płatności nie ma adresu `localhost:8101`.
- **Metoda i ścieżka:** `GET /scooters/{scooter_id}`. Ścieżka jest budowana z `scooter_id` z żądania, czyli z ciała `POST /payments` albo z zapisanej płatności w `GET /payments/{id}/details`.
- **Wywołanie:** `await eureka_client.do_service("SCOOTER-SERVICE", f"/scooters/{scooter_id}", return_type="json", timeout=3)`.
- **Dane wejściowe i odpowiedź:** brak ciała żądania. Sukces to `200` z obiektem `{"id": 1, "name": "Hulajnoga 1", "model": "Xiaomi Mi 4 Pro", "status": "available"}` (kontrakt z LAB1, sekcja 3). Payment Service dodatkowo sprawdza, czy odpowiedź jest obiektem JSON z `id` równym żądanemu.
- **Obsługa błędów zależności** (kolejność: najpierw `HTTPError`, bo jest podklasą `URLError`):

  | Sytuacja w zależności | Odpowiedź Payment Service | Czy płatność zapisana? |
  |---|---|---|
  | `200` z poprawnym obiektem | `201` (`POST /payments`) / `200` (`/details`) | tak (`pending`) |
  | `404` (brak hulajnogi) | `404 {"detail": "Scooter not found"}` | nie |
  | inny błąd HTTP (np. `500`, `400`, `409`) | `502 {"detail": "Scooter Service returned an HTTP error"}` | nie |
  | odpowiedź niezgodna z kontraktem (np. inne `id`) | `502 {"detail": "Scooter Service returned an invalid response"}` | nie |
  | brak połączenia, brak instancji, timeout (`URLError`, `TimeoutError`) | `503 {"detail": "Scooter Service is unavailable"}` | nie |

  Własne kody kontraktu Payment Service, niezależne od zależności: `409` dla duplikatu `id` płatności (sprawdzany **przed** wywołaniem zależności) i dla ponownego opłacenia, `422` dla błędnych danych. Odpowiedzi nie zawierają tracebacków ani adresów wewnętrznych. Nie ma ponowień ani circuit breakera. Po awarii zależności nie zwracamy „udawanego” `200` z pustymi danymi.
- **Timeout:** 3 s na pojedyncze wywołanie HTTP (`DEPENDENCY_TIMEOUT_SECONDS`). Nie jest to limit całego żądania: przy kilku instancjach klient może próbować kolejnych adresów.
- **Diagram rejestracji i żądania biznesowego:**

```
  (1) rejestracja + heartbeat co 30 s           (1) rejestracja + heartbeat
SCOOTER-SERVICE :8101 ───────────►  EUREKA :8761  ◄─────────── PAYMENT-SERVICE :8102
                                       │
                                       │ (2) pobranie rejestru do lokalnej kopii
                                       │     (co 30 s, tylko adresy, bez danych domenowych)
                                       ▼
Klient ── (3) POST /payments {"scooter_id":1} ──────────────────► PAYMENT-SERVICE
                                                                       │
          (4) GET /scooters/1 bezpośrednio na adres z lokalnej kopii   │
SCOOTER-SERVICE ◄──────────────────────────────────────────────────────┘
      │  (5) 200 {"id":1,...} / 404 / błąd
      └──────────────────────────────────────────────────────────────► PAYMENT-SERVICE
Klient ◄── (6) 201 płatność / 404 / 502 / 503 ──────────────────────── PAYMENT-SERVICE
```

Żądanie domenowe (4–5) **nie przechodzi przez Eurekę**. Rejestr podaje tylko adres, a Payment Service łączy się z usługą floty bezpośrednio. Adres Eureki znają obie usługi (`EUREKA_SERVER_URL`). Adresu usługi floty nie zna nikt poza rejestrem i lokalną kopią rejestru w kliencie Payment Service.

## 16. Wyniki weryfikacji (LAB3)

Próby ręczne wykonano 2026-11-09: Windows 11, Python 3.14, Eureka w Dockerze (`docker compose up --build -d eureka`), Redis 7 w Dockerze, obie usługi przez Uvicorn. Stan rejestru sprawdzano w panelu i przez `GET http://127.0.0.1:8761/eureka/apps` z nagłówkiem `Accept: application/json`.

| Scenariusz | Stan początkowy i żądanie | Oczekiwany wynik | Wynik rzeczywisty | Przywrócenie stanu |
|---|---|---|---|---|
| Rejestracja | Uruchomienie Eureki i obu usług (8101, 8102) | Obie instancje `UP` | Po ok. 8 s w `/eureka/apps`: `SCOOTER-SERVICE` → `127.0.0.1:scooter-service:8101` `UP` (ip `127.0.0.1`, port `8101`); `PAYMENT-SERVICE` → `127.0.0.1:payment-service:8102` `UP` (port `8102`) | — |
| Odnajdywanie | W usłudze floty `POST /scooters` (`id=1`) → `201`. `POST /payments {"id":1,"scooter_id":1,"amount":12.5}`, potem `GET /payments/1/details` | `201`, a potem `200` z danymi hulajnogi z usługi floty | `POST /payments` → `201 {"id":1,"scooter_id":1,"amount":12.5,"status":"pending"}`. `/details` → `200 {"payment":{...},"scooter":{"id":1,"name":"Hulajnoga 1","model":"Xiaomi Mi 4 Pro","status":"available"}}`. Po `rent` w usłudze floty `/details` pokazuje `"status":"rented"`: dane są aktualne, a nie kopią. | usunięcie `app.db`, restart Payment Service |
| Brak zasobu | `POST /payments {"id":2,"scooter_id":999,...}` | `404`, procesy działają dalej | `404 {"detail":"Scooter not found"}`; `GET /payments` → tylko płatność `1`; obie usługi odpowiadają | — |
| Reguły własne | `pay` dwa razy; duplikat `POST /payments` z `id=1` | `200`, potem `409`; duplikat `409` | `pay` → `200 "status":"paid"`, drugi `pay` → `409 {"detail":"Payment is already paid"}`, duplikat → `409 {"detail":"Payment with this ID already exists"}` | restart Payment Service |
| Awaria zależności | Zabicie procesu usługi floty (`Stop-Process`, czyli crash bez wyrejestrowania). `GET /payments/1/details`, `POST /payments` (`id=3`), `GET /health` płatności | `503`; health wywołującej nadal `200` | `/details` → `503 {"detail":"Scooter Service is unavailable"}` (ok. 2,5 s, odmowa połączenia); `POST` → `503`, płatność `3` **nie** powstała (`GET /payments` → tylko `1`); `/health` → `200 {"status":"ok","service":"Payment Service"}`. Wpis `127.0.0.1:scooter-service:8101` nadal `UP` w Eurece. | restart usługi floty |
| Ponowne uruchomienie usługi wywoływanej | Start usługi floty z tym samym `SERVICE_PORT=8101` i tą samą bazą | ponownie `200` z danymi | Po ok. 5 s `/details` → `200`, hulajnoga ze statusem `rented`, który przetrwał restart dzięki SQLite. Adres się nie zmienił, więc lokalna kopia rejestru była od razu poprawna. | — |
| Zmiana portu (opcjonalne) | Zabicie usługi na 8101, start z `SERVICE_PORT=8111` i `--port 8111`, **bez zmian w kodzie** | Payment Service znajduje nowy adres | Przez ok. 55 s `503` (lokalna kopia rejestru Payment Service jeszcze bez 8111). Po ok. 59 s pierwsze `200`. Rejestr miał wtedy **dwa** wpisy `UP`: martwy `8101` (po crashu) i `8111`, więc kolejne wywołania dawały losowo `200` albo `503`. Po wygaśnięciu dzierżawy martwego wpisu (domyślnie 90 s bez heartbeatu) Eureka go usunęła i 6/6 wywołań → `200` (ok. 0,42 s). | zatrzymanie instancji 8111 |
| Poprawne zatrzymanie | Start instancji `SCOOTER-SERVICE` na 8121, zatrzymanie sygnałem `CTRL_BREAK` (jak `Ctrl+C`: Uvicorn wykonuje lifespan → `stop()`) | wpis znika z rejestru | Log: `Waiting for application shutdown. … Application shutdown complete.` Po ok. 40 s w rejestrze nie było już `…:8121`. Po crashu wpis zostawał, po poprawnym zatrzymaniu zniknął. | — |
| Awaria rejestru | `docker compose stop eureka`, potem 3× `GET /payments/1/details` | wywołania działają z lokalnej kopii rejestru | 3× `200` (ok. 0,41 s), `/health` → `200`. W logach klientów: `Cannot send heartbeat to server, try to register` i `All eureka servers ... are down`. Po `docker compose start eureka` obie usługi **same zarejestrowały się ponownie** przy kolejnym heartbeacie (`/eureka/apps` → oba wpisy `UP`). | `docker compose start eureka` |
| Testy automatyczne | `pytest -q` w obu usługach, bez Eureka Server | testy z atrapą, w tym mapowanie `502` | `scooter-service`: **`23 passed`** (8 LAB1 + 11 LAB2 + 4 LAB3). `payment-service`: **`14 passed`**. Jedyne ostrzeżenie (`DeprecationWarning` o `anyio.abc.BlockingPortal`) pochodzi z biblioteki Starlette. | — |

**Testy LAB3, Payment Service** (`payment-service/tests/test_lab3_payments.py`, atrapa `FakeEurekaClient` z asynchronicznymi `start()`, `stop()`, `do_service()`):

| Test | Co wykazuje |
|---|---|
| `test_create_payment_discovers_scooter_service_by_name` | **(1) odczyt po nazwie logicznej:** `201`. Wywołanie `("SCOOTER-SERVICE", "/scooters/1", "json", 3)`, czyli nazwa, ścieżka, typ i timeout. `start` i `stop` po jednym razie. |
| `test_create_payment_for_missing_scooter_returns_404_and_stores_nothing` | **(2) `404`** z zależności daje `404 Scooter not found`. Płatność nie powstaje. |
| `test_create_payment_returns_503_when_scooter_service_is_down` (×2: `URLError`, `TimeoutError`) | **(3) `503`**, a `/health` nadal `200`. Płatność nie powstaje. |
| `test_other_dependency_http_error_maps_to_502` (×3: `500`, `400`, `409`) | **(4) `502`** dla innego błędu HTTP zależności |
| `test_invalid_dependency_response_maps_to_502` | odpowiedź z innym `id` daje `502` |
| `test_invalid_body_returns_422_without_calling_dependency` | `422`, zero wywołań zależności |
| `test_duplicate_payment_returns_409_and_keeps_original` | `409` przed wywołaniem zależności, oryginał bez zmian |
| `test_pay_rule_pending_to_paid_only_once` | reguła `pending → paid`, drugi `pay` daje `409` |
| `test_missing_payment_returns_404` | `404` dla nieistniejącej płatności, bez wywołań zależności |
| `test_payment_details_reads_current_scooter_from_dependency` | `/details` zwraca aktualny stan hulajnogi z zależności |
| `test_payment_details_returns_503_but_payment_still_readable` | przy awarii zależności własne dane (`GET /payments/1`) są nadal dostępne |

**Testy LAB3, Scooter Rental Service** (`scooter-service/tests/test_lab3_registry.py`):

| Test | Co wykazuje |
|---|---|
| `test_eureka_client_started_and_stopped_with_storage` | kolejność cyklu życia: `start()` dopiero po utworzeniu repozytorium, `stop()` przed zamknięciem Redisa |
| `test_lab2_api_still_works_with_fake_registry` | API LAB2 działa z atrapą rejestru, usługa floty nie wywołuje innych usług |
| `test_eureka_client_configuration_from_environment` | `EurekaClient` dostaje `EUREKA_SERVER_URL`, `eureka_context="/eureka"`, `SERVICE_NAME`, `SERVICE_PORT`, `INSTANCE_IP`, `INSTANCE_HOST` i `strict_service_error_policy=False` |
| `test_eureka_client_defaults_use_logical_name_and_port` | domyślnie `SCOOTER-SERVICE`, port `8101`, nigdy `0.0.0.0` |

Testy LAB1 i LAB2 usługi floty dostają atrapę klienta Eureki przez `conftest.py` (`create_app(..., eureka_client=FakeEurekaClient())`), więc nie łączą się z siecią.

## 17. Ograniczenia i dokumentacja (LAB3)

- **Niedostępność usługi floty:** Payment Service nie może utworzyć płatności ani pokazać `/details` (`503`). Własne dane (`GET /payments`, `pay`) działają dalej. Nie ponawiamy wywołań, a klient musi spróbować ponownie.
- **Niedostępność rejestru:** usługi już działające nadal się komunikują dzięki lokalnej kopii rejestru (sprawdzone). Nowa instancja nie może się wtedy zarejestrować i nie zostanie odnaleziona. Zmiany adresów nie docierają do klientów. Po powrocie Eureki klienci rejestrują się ponownie sami.
- **Wpis po zatrzymaniu usługi i lokalna kopia rejestru:** `Ctrl+C` (poprawne zamknięcie) wyrejestrowuje instancję. Crash zostawia wpis `UP` do czasu wygaśnięcia dzierżawy (90 s bez heartbeatu) i eksmisji, a tryb self-preservation może to opóźnić (nie wyłączaliśmy go). Payment Service odświeża swoją kopię co 30 s, a serwer dodatkowo serwuje listę z własnego cache odpowiedzi. Przez to nowy adres był widoczny dopiero po ok. 60 s, a martwy wpis dawał losowe `503`. **Status `UP` w rejestrze, `200` z `/health` i poprawna odpowiedź domenowa to trzy różne dowody:** `UP` znaczy tylko, że instancja się zarejestrowała i wysyłała heartbeat. `/health` znaczy, że proces odpowiada. Dopiero `200` z `/payments/1/details` potwierdza, że odnajdywanie i wywołanie działają.
- **Różnica między awariami:** awaria rejestru → istniejące wywołania działają z kopii. Awaria usługi floty → `503`. Brak zasobu → `404` przy działających obu usługach.
- **Spójność:** sprawdzenie hulajnogi przy `POST /payments` to odczyt, a nie rezerwacja. Hulajnogę można usunąć albo zmienić jej stan zaraz po utworzeniu płatności. Nie ma wspólnej transakcji między usługami.
- **Trwałość płatności:** płatności są tylko w pamięci procesu Payment Service. Po restarcie znikają, a kilka instancji miałoby osobne magazyny.
- **Brak bezpieczeństwa:** brak uwierzytelniania między usługami i do Eureki. Rejestr słucha tylko na `127.0.0.1`.

**Dokumentacja wykorzystana w LAB3:**

| Źródło (sprawdzona wersja) | Problem | Zastosowany fragment | Weryfikacja |
|---|---|---|---|
| [py-eureka-client — README na GitHubie](https://github.com/keijack/python-eureka-client) i kod biblioteki `0.13.3` (`inspect.signature(EurekaClient.do_service)`). To biblioteka zewnętrzna, nie oficjalny klient Netflix. | Jak wywołać inną usługę po nazwie i dostać błąd HTTP do własnego mapowania; czy metody są asynchroniczne | `EurekaClient(..., eureka_context="/eureka", strict_service_error_policy=False)`, `await client.start()/stop()`, `await do_service(app_name, service, return_type="json", timeout=3)`. Sprawdziliśmy, że w 0.13.3 `start` i `do_service` to korutyny, a domyślny timeout to 5 s, więc ustawiamy 3. | Próby ręczne: `200` przez nazwę `SCOOTER-SERVICE`, `404` i `503` z rzeczywistej usługi. Testy z atrapą sprawdzają argumenty `do_service`. |
| [Spring Cloud Netflix — Service Discovery: Eureka Server](https://docs.spring.io/spring-cloud-netflix/reference/spring-cloud-netflix.html#spring-cloud-eureka-server) (Spring Cloud 2025.1.3) i [Netflix Eureka REST operations](https://github.com/Netflix/eureka/wiki/Eureka-REST-operations) | Pod jaką ścieżką serwer przyjmuje rejestrację i jak sprawdzić rejestr poza panelem; dlaczego wpisy znikają z opóźnieniem | Spring Cloud udostępnia API pod `/eureka/*` (Netflix opisuje `/eureka/v2`), stąd `eureka_context="/eureka"` i `EUREKA_SERVER_URL` bez prefiksu. `GET /eureka/apps` i `/eureka/apps/SCOOTER-SERVICE` z `Accept: application/json`. Dzierżawa (heartbeat 30 s, wygaśnięcie 90 s) i self-preservation. | `GET /eureka/apps` pokazał oba wpisy `UP` z poprawnym ip i portem. Zaobserwowaliśmy wpis po crashu i jego późniejsze usunięcie oraz wyrejestrowanie po `CTRL_BREAK`. |
| [FastAPI: Lifespan Events](https://fastapi.tiangolo.com/advanced/events/) | Jak połączyć `start()`/`stop()` klienta Eureki z istniejącym lifespanem LAB2 | `storage_lifespan` opakowany przez `lifespan` (`async with storage_lifespan(app): await start(); try: yield finally: await stop()`) | `test_eureka_client_started_and_stopped_with_storage` sprawdza kolejność. Log Uvicorna przy `CTRL_BREAK`: `Application shutdown complete`, a potem wpis zniknął z rejestru. |

**Weryfikacja sugestii AI:** każdą sugestię sprawdziliśmy uruchomieniem. Po pierwsze testy w obu usługach. Po drugie scenariusze ręczne z prawdziwą Eureką, Redisem i Uvicornem (tabela w sekcji 16). Po trzecie porównanie sygnatur `py-eureka-client` w zainstalowanej wersji. Przykład: pierwsza wersja testu konfiguracji odczytywała atrybut `client.app_name`, który w 0.13.3 nie istnieje. Test podstawia więc konstruktor i sprawdza przekazane argumenty.

## 18. Wkład autorów (LAB3)

Podział usług w całym projekcie: Oscar jest autorem usług 1 i 2 (Scooter Rental Service i Payment Service), Bartłomiej usług 3 i 4 (Insurance Service i Maintenance Service, sekcja 34). W LAB3 Oscar napisał Payment Service i zintegrował usługę floty z Eureką, a Bartłomiej przygotował rejestr (Eureka Server) i recenzował te zmiany.

- **Oscar Borowiec (nr albumu 131409):** integracja Scooter Rental Service z Eureką: `app/eureka.py`, `create_app(..., eureka_client=None)`, podział na `storage_lifespan` i `lifespan` z poprawną kolejnością start/stop, atrapa `FakeEurekaClient` w `conftest.py`, żeby testy LAB1 i LAB2 nie łączyły się z siecią, testy `test_lab3_registry.py`. Payment Service w całości: modele `PaymentCreate`, `Payment` i `PaymentDetails`, endpointy `/payments`, `/payments/{id}`, `/pay`, `/details`, reguła `pending → paid`, walidacja i `409`, magazyn w pamięci, `requirements.txt`, wywołanie `do_service` po nazwie i mapowanie błędów `404/502/503` (`_fetch_scooter`), testy `test_lab3_payments.py` (wymagane 1–4 i testy dodatkowe). Próby ręczne: rejestracja, awaria i restart zależności, zmiana portu, poprawne zatrzymanie. README: sekcje 14 i 16.
- **Bartłomiej Bogdan (nr albumu 131407):** przygotowanie rejestru (`compose.yaml`, `eureka-server/` z pakietu) i próba awarii rejestru. README: sekcje 13, 15 i 17.
- **Wspólnie:** kontrakt komunikacji (sekcja 15), wzajemny przegląd kodu, końcowe uruchomienie testów i scenariuszy w czystym środowisku.

**AI:**
- Narzędzie: Claude (Anthropic), Claude Code.
- Zakres: szkic Payment Service i integracji z Eureką, testy z atrapą klienta, przeprowadzenie i opis prób ręcznych, szkic README LAB3.
- Weryfikacja: `pytest -q` w obu usługach (23 + 14), scenariusze ręczne z prawdziwą Eureką i Redisem (sekcja 16), przeczytanie i zrozumienie kodu przez obu autorów. Każdy z nas potrafi wyjaśnić rejestrację, odnajdywanie i granice obu usług oraz zmienić port albo dodać test.

**Kolejny etap (LAB4):** Spring Cloud Gateway na porcie 8080 z trasami `lb://SCOOTER-SERVICE` i `lb://PAYMENT-SERVICE`, jako jedno wejście dla klienta.

---

# LAB4 — bramka API (Spring Cloud Gateway)

Sekcje 1–18 opisują LAB1–LAB3. W LAB4 obie usługi domenowe, baza SQLite, cache Redis i rejestracja w Eurece działają **bez zmian w kodzie**. Doszła bramka `gateway/`, która przyjmuje żądania klienta na porcie 8080 i przekazuje je do usług po nazwach logicznych z Eureki. Bramka nie zawiera logiki biznesowej ani połączeń z bazą. Dochodzą też testy integracyjne `tests/integration/`.

## 19. Autorzy i ciągłość projektu

- **Temat:** wypożyczalnia hulajnóg elektrycznych (bez zmian od LAB1).
- **Zachowane komponenty:** Scooter Rental Service z SQLite i cache Redis (LAB1–LAB2), Payment Service wywołująca usługę floty przez `do_service()` (LAB3), Eureka Server (LAB3). Wszystkie testy jednostkowe LAB1–LAB3 przechodzą: 23 + 14 (sekcja 21).
- **Dodane pliki:** `gateway/pom.xml` i `gateway/src/main/java/pl/ur/pawoom/lab4/GatewayApplication.java` (bez zmian z pakietu LAB4), `gateway/src/main/resources/application.yml` (własne trasy), `tests/integration/test_gateway_integration.py`, `tests/requirements.txt`.
- **Zmodyfikowane pliki:** `.gitignore` w katalogu głównym repozytorium (dodane `**/gateway/target/`), `README.md`. Testy usługi floty mają tylko nowy prefiks kluczy testowych `lab4:131409:scooter-service-test`. Kod usług się nie zmienił.
- Wkład autorów: sekcja 25.

## 20. API udostępniane przez bramkę i podział odpowiedzialności

### Tabela tras

| Metoda i ścieżka klienta (`:8080`) | `id` trasy | `uri` | Ścieżka w usłudze po `StripPrefix=1` | Właściciel danych i uzasadnienie |
|---|---|---|---|---|
| `GET /api/scooters` | `scooters` | `lb://SCOOTER-SERVICE` | `GET /scooters` | Scooter Rental Service (SQLite). Klient przegląda flotę. |
| `GET /api/scooters/{id}` | `scooters` | `lb://SCOOTER-SERVICE` | `GET /scooters/{id}` | Scooter Rental Service. Odczyt z cache Redis (`X-Cache`), główny odczyt klienta przed wypożyczeniem. |
| `POST /api/scooters` | `scooters` | `lb://SCOOTER-SERVICE` | `POST /scooters` | Scooter Rental Service. Rejestracja hulajnogi przez operatora (`201`/`409`/`422`). |
| `POST /api/scooters/{id}/rent` | `scooters` | `lb://SCOOTER-SERVICE` | `POST /scooters/{id}/rent` | Scooter Rental Service. Zapis w SQLite i unieważnienie cache, reguła LAB1 (`409`). |
| `POST /api/scooters/{id}/return` | `scooters` | `lb://SCOOTER-SERVICE` | `POST /scooters/{id}/return` | jak wyżej |
| `GET /api/payments`, `GET /api/payments/{id}` | `payments` | `lb://PAYMENT-SERVICE` | `GET /payments`, `GET /payments/{id}` | Payment Service (magazyn w pamięci). Własne dane płatności. |
| `POST /api/payments` | `payments` | `lb://PAYMENT-SERVICE` | `POST /payments` | Payment Service. Zapis płatności po potwierdzeniu hulajnogi w SCOOTER-SERVICE (przepływ LAB3). |
| `POST /api/payments/{id}/pay` | `payments` | `lb://PAYMENT-SERVICE` | `POST /payments/{id}/pay` | Payment Service. Reguła `pending → paid` (`409`). |
| `GET /api/payments/{id}/details` | `payments` | `lb://PAYMENT-SERVICE` | `GET /payments/{id}/details` | Payment Service + odczyt z SCOOTER-SERVICE. **Odczyt łączący dane obu usług** (przepływ LAB3). |

Predykaty: `Path=/api/scooters,/api/scooters/**` oraz `Path=/api/payments,/api/payments/**`. `StripPrefix=1` usuwa pierwszy segment (`/api`), a metoda HTTP, ciało JSON, parametry zapytania i nagłówki odpowiedzi usług (np. `X-Cache`) przechodzą bez zmian. Wspólny prefiks `/api` to tylko warstwa techniczna routingu. Nie łączy modeli domenowych i nie daje wspólnej bazy.

### Odpowiedzi na pytania projektowe

1. **Co jest wystawione pod `/api/...`, a co zostaje wewnątrz usług?** Wystawione są tylko zasoby domenowe `/scooters/**` i `/payments/**` (tabela wyżej). Wewnątrz zostają `/health` i `/ready` obu usług (to sondy dla operatora i rejestru, a nie API dla klienta; `/ready` zdradza stan bazy i Redisa) oraz `/docs`, `/redoc` i `/openapi.json` (dokumentacja techniczna konkretnej instancji; agregacja OpenAPI w bramce jest poza zakresem LAB4). Bramka nie ma trasy np. dla `/api/health`, więc taki adres daje `404` z bramki (sprawdza to test `test_internal_endpoints_are_not_exposed`). `GET /health` pod `:8080` to własny endpoint bramki (`API-GATEWAY`), a nie usług.
2. **Jaka ścieżka trafia do FastAPI po `StripPrefix=1`?** `/api/scooters/1/rent` → `/scooters/1/rent`, `/api/payments/1/details` → `/payments/1/details` (kolumna 4 tabeli). Potwierdza to log Uvicorna po żądaniu `GET :8080/api/scooters/999`: `"GET /scooters/999 HTTP/1.1" 404 Not Found`.
3. **Kto jest właścicielem zapisów SQLite i unieważniania Redisa i gdzie sprawdzana jest reguła LAB1?** Wyłącznie Scooter Rental Service: `ScooterRepository` (zapis i commit) oraz `_change_status` w `app/main.py` (unieważnienie po commicie). Reguła `rent` tylko z `available`, `return` tylko z `rented` jest sprawdzana w `ScooterRepository._change_status` wewnątrz transakcji. Bramka tylko przekazuje żądanie i odpowiedź (`409` przechodzi przez nią bez zmian).
4. **Dlaczego `do_service()` z LAB3 nadal idzie bezpośrednio między usługami, a nie przez 8080?** Bramka jest wejściem dla **klientów zewnętrznych**. Ruch usługa–usługa przez bramkę dodałby zbędny przeskok sieciowy i drugi timeout. Uzależniłby też Payment Service od działania bramki (pojedynczy punkt awarii także dla ruchu wewnętrznego) i mieszał ruch zewnętrzny z wewnętrznym. Payment Service ma już adres usługi floty z Eureki, więc nie potrzebuje pośrednika. Sprawdzone w scenariuszu 6: po zatrzymaniu bramki `GET :8102/payments/1/details` nadal zwraca `200` z danymi hulajnogi.
5. **Które trasy przestają działać po zatrzymaniu usługi 1, a które po zatrzymaniu usługi 2?** Zatrzymanie **Scooter Rental Service** wyłącza całą trasę `scooters` oraz endpointy Payment Service zależne od niej: `POST /api/payments` i `GET /api/payments/{id}/details` dają kontrolowane `503` z Payment Service. `GET /api/payments[/{id}]` i `/pay` działają dalej. Zatrzymanie **Payment Service** wyłącza całą trasę `payments`, a trasa `scooters` działa bez zmian (scenariusze 3 i 4).

### Podział odpowiedzialności

| Komponent | Odpowiada za | Nie odpowiada za |
|---|---|---|
| API Gateway (`:8080`) | Dopasowanie ścieżki do trasy, `StripPrefix`, wybór instancji `lb://` z lokalnej kopii rejestru (round-robin), timeouty, nagłówek `X-Gateway: lab4` | Logikę biznesową, walidację, dane, cache. Nie rejestruje się w Eurece. |
| Eureka Server (`:8761`) | Rejestr nazwa → adresy instancji | Przekazywanie żądań domenowych |
| Scooter Rental Service | Dane hulajnóg (SQLite), cache (Redis), reguła rent/return, walidacja | Płatności |
| Payment Service | Dane płatności, reguła `pending → paid`, mapowanie błędów zależności (`404/502/503`) | Dane i status hulajnóg (tylko odczyt przez API) |

### Timeouty

- `connect-timeout: 1000` (ms): bramka czeka najwyżej 1 s na nawiązanie połączenia TCP z instancją. Lokalnie połączenie trwa milisekundy, więc dłuższe czekanie oznaczałoby niedostępną instancję.
- `response-timeout: 5s`: tyle bramka czeka na odpowiedź usługi. Wartość jest **większa niż timeout 3 s** wywołania Payment → Scooter z LAB3 (`DEPENDENCY_TIMEOUT_SECONDS = 3`). Gdy usługa floty nie odpowiada, Payment Service po 3 s sama zwraca kontrolowane `503 {"detail": "Scooter Service is unavailable"}`, a bramka zdąży je przekazać klientowi. Przy `response-timeout` krótszym niż 3 s klient dostałby zamiast tego `504` z bramki i nie wiedziałby, która zależność zawiodła. Zmierzone: `503` z Payment Service przez bramkę przyszło po ok. 2,6 s (scenariusz 4).

### Diagram

```
                         Klient (curl, testy integracyjne)
                                    │  HTTP :8080  /api/scooters/** , /api/payments/**
                                    ▼
                    ┌──────────────────────────────┐   (a) fetch-registry co 30 s
                    │  API Gateway :8080           │ ─────────────────────────────┐
                    │  Path -> StripPrefix=1       │   register-with-eureka: false │
                    │  lb:// -> instancja          │                               ▼
                    │  + X-Gateway: lab4           │                 ┌─────────────────────┐
                    └──────────┬──────────┬────────┘                 │  Eureka :8761       │
          /scooters/**         │          │  /payments/**            │  SCOOTER-SERVICE    │
                               ▼          ▼                          │  PAYMENT-SERVICE    │
       ┌────────────────────────────┐   ┌──────────────────────────┐ └─────────────────────┘
       │ SCOOTER-SERVICE :8101      │◄──│ PAYMENT-SERVICE :8102    │   ▲ rejestracja +
       │ reguła rent/return         │(b)│ płatności (pamięć)       │   │ heartbeat (obie
       │ cache-aside                │   │ do_service("SCOOTER-...")│───┘ usługi)
       └─────┬───────────────┬──────┘   └──────────────────────────┘
             ▼               ▼
        SQLite app.db    Redis :6379  (klucze lab4:131409:scooter-service:*)

(b) GET /scooters/{id} bezpośrednio między usługami (adres z kopii rejestru Payment Service), bez bramki.
```

## 21. Uruchomienie, weryfikacja i zatrzymanie

- **Wersje:** Windows 11, Python 3.14.0, FastAPI 0.162.2, Uvicorn 0.54.0, httpx 0.28.1, pytest 8.4.2, `py-eureka-client` 0.13.3, SQLAlchemy 2.0.57, redis-py 6.4.0, Redis 7 (`redis:7-alpine`), Docker 29.9.3. Bramka: **JDK Temurin 21.0.13**, **Apache Maven 3.9.11**, Spring Boot 4.1.1, Spring Cloud 2025.1.3 (`spring-cloud-starter-gateway-server-webflux`, `spring-cloud-starter-netflix-eureka-client`, `spring-cloud-starter-loadbalancer`). Eureka Server: te same wersje Spring, w Dockerze.
- JDK i Maven są rozpakowane lokalnie w `C:\Users\oszcz\tools` (bez instalatora). W każdym nowym terminalu dla bramki trzeba ustawić:

  ```powershell
  $env:JAVA_HOME = 'C:\Users\oszcz\tools\jdk-21.0.13+9'
  $env:Path = "$env:JAVA_HOME\bin;C:\Users\oszcz\tools\apache-maven-3.9.11\bin;$env:Path"
  java -version; mvn -version
  ```

**Procesy** (wszystkie tylko na `127.0.0.1`):

| # | Proces | Katalog roboczy | Port | Zmienne środowiskowe |
|---|---|---|---|---|
| 1 | Redis | — (Docker, kontener `lab2-redis`) | 6379 | — |
| 2 | Eureka Server | `lab4` (`docker compose`) | 8761 | — |
| 3 | Scooter Rental Service | `lab4/scooter-service` | 8101 | `EUREKA_SERVER_URL=http://127.0.0.1:8761`, `SERVICE_NAME=SCOOTER-SERVICE`, `SERVICE_PORT=8101`, `INSTANCE_IP=127.0.0.1`, `INSTANCE_HOST=localhost`, `DATABASE_URL=sqlite:///./app.db`, `REDIS_URL=redis://localhost:6379/0`, `CACHE_PREFIX=lab4:131409:scooter-service` |
| 4 | Payment Service | `lab4/payment-service` | 8102 | `EUREKA_SERVER_URL=http://127.0.0.1:8761`, `SERVICE_NAME=PAYMENT-SERVICE`, `SERVICE_PORT=8102`, `INSTANCE_IP=127.0.0.1`, `INSTANCE_HOST=localhost` |
| 5 | API Gateway | `lab4/gateway` | 8080 | opcjonalnie `GATEWAY_PORT` (domyślnie `8080`), `GATEWAY_EUREKA_URL` (domyślnie `http://127.0.0.1:8761/eureka/`, musi kończyć się na `/eureka/`) |

**Uruchomienie w tej kolejności** (każdy proces Pythona i Maven w osobnym terminalu PowerShell):

```powershell
# Terminal 0 (katalog lab4): Redis i Eureka
docker start lab2-redis          # pierwszy raz: docker run --name lab2-redis -p 127.0.0.1:6379:6379 -d redis:7-alpine
docker compose up --build -d eureka

# Terminal 1 (lab4\scooter-service): pierwszy raz: python -m venv .venv; .\.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:EUREKA_SERVER_URL = 'http://127.0.0.1:8761'; $env:SERVICE_NAME = 'SCOOTER-SERVICE'; $env:SERVICE_PORT = '8101'
$env:INSTANCE_IP = '127.0.0.1'; $env:INSTANCE_HOST = 'localhost'
$env:DATABASE_URL = 'sqlite:///./app.db'; $env:REDIS_URL = 'redis://localhost:6379/0'; $env:CACHE_PREFIX = 'lab4:131409:scooter-service'
.\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8101

# Terminal 2 (lab4\payment-service): pierwszy raz: venv + pip install jak wyżej
$env:EUREKA_SERVER_URL = 'http://127.0.0.1:8761'; $env:SERVICE_NAME = 'PAYMENT-SERVICE'; $env:SERVICE_PORT = '8102'
$env:INSTANCE_IP = '127.0.0.1'; $env:INSTANCE_HOST = 'localhost'
.\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8102

# Terminal 3 (lab4\gateway): po wpisach UP w panelu http://localhost:8761/
$env:JAVA_HOME = 'C:\Users\oszcz\tools\jdk-21.0.13+9'
$env:Path = "$env:JAVA_HOME\bin;C:\Users\oszcz\tools\apache-maven-3.9.11\bin;$env:Path"
mvn spring-boot:run
```

Sprawdzenie (pierwsze uruchomienie Mavena pobiera zależności, a start samej bramki trwa ok. 2 s):

```powershell
curl.exe -i http://127.0.0.1:8080/health
'{"id":1,"name":"Hulajnoga 1","model":"Xiaomi Mi 4 Pro"}' | Out-File -Encoding ascii scooter.json
curl.exe -i -X POST http://127.0.0.1:8080/api/scooters -H "Content-Type: application/json" --data-binary "@scooter.json"
curl.exe -i http://127.0.0.1:8080/api/scooters/1        # x-cache: MISS, X-Gateway: lab4
curl.exe -i http://127.0.0.1:8080/api/scooters/1        # x-cache: HIT
'{"id":1,"scooter_id":1,"amount":12.5}' | Out-File -Encoding ascii payment.json
curl.exe -i -X POST http://127.0.0.1:8080/api/payments -H "Content-Type: application/json" --data-binary "@payment.json"
curl.exe -i http://127.0.0.1:8080/api/payments/1/details
```

- **Dane testowe bez kasowania bazy projektu:** testy integracyjne tworzą przy każdym uruchomieniu **nowe** hulajnogi i płatności z unikalnym `id` (`uuid4().int % 900_000_000 + 100_000_000`), więc ponowne uruchomienie nie daje `409`, a istniejące rekordy (np. hulajnoga `1`) nie są ruszane. Bazy nie trzeba usuwać. Rekordy testowe mają nazwę `IT-<id>` i model `Integration Test`, więc łatwo je rozpoznać. Ręczny reset, jeśli jest potrzebny: zatrzymać usługę floty, usunąć `lab4/scooter-service/app.db` i własne klucze `lab4:131409:scooter-service:*` (bez `FLUSHALL`).
- **Testy jednostkowe LAB1–LAB3** (szybkie, bez sieci, Eureki i Redisa; uruchamiane osobno w każdej usłudze, bo obie mają pakiet `app`):

  ```powershell
  cd lab4\scooter-service; .\.venv\Scripts\python.exe -m pytest tests -q    # 23 passed
  cd ..\payment-service;   .\.venv\Scripts\python.exe -m pytest tests -q    # 14 passed
  ```

- **Testy integracyjne LAB4** (wymagają działających procesów 1–5):

  ```powershell
  cd lab4
  python -m venv tests\.venv; .\tests\.venv\Scripts\python.exe -m pip install -r tests\requirements.txt   # pierwszy raz
  .\tests\.venv\Scripts\python.exe -m pytest tests\integration -q          # 8 passed
  # inny port bramki: $env:GATEWAY_URL = 'http://127.0.0.1:8088'
  ```

- **Zatrzymanie:** `Ctrl+C` w terminalu Mavena (bramka), potem `Ctrl+C` w terminalach obu usług (wyrejestrowanie z Eureki), na końcu `docker compose down` w `lab4` (Eureka) i `docker stop lab2-redis`.
- **Zmiana prefiksu (przykład na obronę):** w `application.yml` predykat `Path=/api/v2/scooters,/api/v2/scooters/**` i `StripPrefix=2`, bo trzeba usunąć dwa segmenty: `/api/v2/scooters/1` → `/scooters/1`. Potem restart Mavena i zmiana ścieżek w testach na `/api/v2/scooters`.

## 22. Wyniki weryfikacji i eksperymentów awarii

Próby wykonano 2026-11-09 przy działających procesach 1–5 z sekcji 21. Usługi zatrzymywano **poprawnie** (sygnał `CTRL_BREAK`, czyli to samo co `Ctrl+C`: Uvicorn wykonuje lifespan i klient Eureki się wyrejestrowuje), a bramkę przez zakończenie procesu Javy.

| Scenariusz | Żądanie i stan procesów | Oczekiwany wynik | Rzeczywisty status, treść i nagłówki | Wniosek techniczny |
|---|---|---|---|---|
| Odczyt z usługi 1 (MISS → HIT) | Wszystko działa. `POST /api/scooters` (`id=1`) → `201`, potem 2× `GET /api/scooters/1` | `200`, `X-Gateway: lab4`, `MISS` → `HIT` | 1.: `200`, `x-cache: MISS`, `X-Gateway: lab4`, `{"id":1,...,"status":"available"}`. 2.: `200`, `x-cache: HIT`, `X-Gateway: lab4` | Bramka przekazuje nagłówki usługi bez zmian i dodaje własny. Cache działa tak samo jak przy wywołaniu bezpośrednim. |
| Zapis, unieważnienie cache, ponowny odczyt | Kopia w cache (`HIT`). `POST /api/scooters/1/rent`, 2× `GET` | `200`, potem `MISS` z nowym stanem i `HIT` | `rent` → `200 {"status":"rented"}`, `X-Gateway: lab4`. `redis-cli EXISTS lab4:131409:scooter-service:scooter:1` → `0`. `GET` → `MISS` `rented`, kolejny → `HIT` `rented` | Unieważnienie odbywa się w usłudze po commicie. Bramka nie ma cache i nie zna Redisa. |
| `422` i `409` przez bramkę | `id=1` ma status `rented`. Ponowny `rent`; `POST /api/scooters {"id":-1,"name":"","model":"X"}` | `409` i `422`, oba z `X-Gateway`, stan bez zmian | `409 {"detail":"Scooter is not available for rental"}`, `X-Gateway: lab4`. `422 {"detail":[{"type":"greater_than","loc":["body","id"],...},{"type":"string_too_short",...}]}`, `X-Gateway: lab4`. Potem `GET` → `HIT` `rented` (kopia w cache została, `TTL` 60), `GET /api/scooters` → tylko hulajnoga `1` | Walidacja (Pydantic) i reguła (repozytorium) działają w usłudze. Odrzucone żądania nie zmieniają SQLite ani Redisa. |
| Odczyt z usługi 2 (przepływ LAB3) | `POST /api/payments {"id":1,"scooter_id":1,"amount":12.5}`, `GET /api/payments/1/details` | `201`, potem `200` z danymi obu usług | `201 {"id":1,"scooter_id":1,"amount":12.5,"status":"pending"}`. `/details` → `200`, `X-Gateway: lab4`, `{"payment":{...},"scooter":{"id":1,...,"status":"rented"}}` | Bramka → Payment Service → (bezpośrednio, przez Eurekę) Scooter Rental Service |
| **(1)** Brak zasobu (`404` z usługi) | `GET /api/scooters/999`, `GET /api/payments/999` | `404` z `detail` i `X-Gateway` | `404 {"detail":"Scooter not found"}` i `404 {"detail":"Payment not found"}`, oba z `X-Gateway: lab4`. W logu Uvicorna: `"GET /scooters/999 HTTP/1.1" 404 Not Found` | Trasa pasowała, usługa obsłużyła żądanie, rekordu nie ma |
| **(2)** Brak trasy (`404` z bramki) | `GET /api/not-a-route`, `GET /scooters/1` (bez `/api`) | `404` z bramki, bez `X-Gateway`, brak wpisu w Uvicornie | `404 {"timestamp":"...","path":"/api/not-a-route","status":404,"error":"Not Found","requestId":"..."}`, **bez** `X-Gateway`. W logach obu Uvicornów 0 nowych linii | Domyślna odpowiedź WebFlux: żaden predykat nie pasował, żądanie nie opuściło bramki. Źródło `404` rozpoznajemy po treści i nagłówku. |
| **(3)** Zatrzymana usługa 2 (Payment) | Poprawne zatrzymanie Payment Service. Co 2 s `GET /api/payments/1` i `GET /api/scooters/1` | Trasa `payments` nie działa, `scooters` działa | **t = 1–70 s:** `500 {"...","status":500,"error":"Internal Server Error"}` bez `X-Gateway`, ok. 2,2 s na żądanie. Log bramki: `Connection refused: getsockopt: localhost/127.0.0.1:8102`. **Od t ≈ 73 s:** `503 {"status":503,"error":"Service Unavailable"}` bez `X-Gateway`, log: `RoundRobinLoadBalancer: No servers available for service: PAYMENT-SERVICE`. Przez cały czas `/api/scooters/1` → `200`, a `:8101/health` → `200` | Mimo wyrejestrowania bramka przez ok. 70 s miała w swojej kopii stary adres (cache odpowiedzi Eureki, pobieranie rejestru co 30 s, cache LoadBalancera) i próbowała się łączyć, co dawało `500`. Po odświeżeniu kopii był `503` z LoadBalancera. Błąd powstał w bramce przed filtrem nagłówka, więc brak `X-Gateway`. |
| **(4)** Zatrzymana usługa 1 (zależność z LAB3) | Payment działa, poprawne zatrzymanie Scooter Rental Service. `GET /api/payments/1/details`, `GET /api/scooters/1`, `GET /api/payments/1`, `:8102/health` | Trasa usługi 1 nie działa. `/details` → kontrolowane `503` z `X-Gateway`. Health usługi 2 `200` | `/details` → `503 {"detail":"Scooter Service is unavailable"}` **z** `X-Gateway: lab4` (ok. 2,6 s). `/api/scooters/1` → `500` (bramka, `Connection refused`), po ok. 60 s → `503` (LoadBalancer). `GET /api/payments/1` → `200`. `:8102/health` → `200` | `503` z `detail` pochodzi z Payment Service (mapowanie z LAB3), a bramka tylko je przekazała. `500`/`503` bez `X-Gateway` to błędy samej bramki. Własne dane usługi 2 są dostępne. |
| **(5)** Ponowne uruchomienie usługi | a) Restart Payment Service (bramka działa bez restartu). b) Restart Scooter Rental Service po ok. 60 s przerwy | `200` na obu trasach bez restartu bramki | a) `GET /api/payments/1/details` → `503` przez ok. 35 s, **`200` po ok. 38 s** od startu usługi. b) Payment Service odzyskała zależność po ok. **51 s**, trasa `/api/scooters/1` → `200` po ok. **53 s** (`x-cache: HIT`, `status: rented`, czyli dane przetrwały w SQLite i Redisie) | Odświeżenie rejestru zajmuje **ok. 40–55 s**: cache odpowiedzi serwera Eureka (30 s), pobieranie rejestru przez bramkę i klienta Pythona (co 30 s) oraz cache LoadBalancera. Restart bramki nie jest potrzebny. |
| **(6)** Zatrzymany proces bramki | Koniec procesu Javy (`mvn spring-boot:run`). `curl.exe http://127.0.0.1:8080/api/scooters/1`, potem bezpośrednio `:8101` i `:8102` | Odmowa połączenia na 8080, bezpośrednie porty działają | `curl` kod wyjścia `7` (Failed to connect), **brak odpowiedzi HTTP**. `:8101/scooters/1` → `200`, `x-cache: HIT`, bez `X-Gateway`. `:8102/payments/1/details` → `200` z danymi hulajnogi | Bramka nie jest potrzebna do komunikacji usługa–usługa. Po ponownym `mvn spring-boot:run` trasy działały po ok. 5 s (`Started GatewayApplication in 1.629 seconds`). |

**Nagłówki:** `X-Gateway: lab4` jest w każdej odpowiedzi przekazanej przez trasę, także `404/409/422/503` z usług. Brakuje go w odpowiedziach generowanych przez samą bramkę (brak trasy, `500` przy odmowie połączenia, `503` z LoadBalancera) oraz przy wywołaniach bezpośrednich. `X-Cache` przechodzi przez bramkę bez zmian.

**Bramka w Eurece:** `GET /eureka/apps` → `['PAYMENT-SERVICE', 'SCOOTER-SERVICE']`. Bramki nie ma na liście (`register-with-eureka: false`).

### Testy integracyjne

`tests/integration/test_gateway_integration.py` wysyła prawdziwe żądania `httpx` na `GATEWAY_URL` (domyślnie `http://127.0.0.1:8080`). Wynik: **`8 passed`** w ok. 3 s. Uruchomione trzy razy z rzędu bez czyszczenia bazy, za każdym razem `8 passed`.

| Test | Asercje |
|---|---|
| `test_scooter_read_through_gateway_miss_then_hit` | **(1)** `201` przy tworzeniu. 2× `GET` → `200`, pełny JSON (`id`, `name`, `model`, `status`), `x-gateway: lab4`, `x-cache` najpierw `MISS` (lub `BYPASS`), potem `HIT` (lub `BYPASS`) |
| `test_payment_read_through_gateway_uses_lab3_flow` | **(2)** `POST /api/payments` → `201`. `GET /api/payments/{id}/details` → `200`, `x-gateway: lab4`, `payment` z płatności i `scooter.id`/`scooter.name` z usługi floty |
| `test_write_through_gateway_invalidates_cache` | **(3)** `GET` (kopia w cache), `POST .../rent` → `200` `rented`, `GET` → `rented` z `MISS`, kolejny → `HIT` |
| `test_business_rule_409_and_validation_422_forwarded` | **(4)** drugi `rent` → `409` z dokładnym `detail`, błędne ciało → `422` z `detail`, oba z `x-gateway: lab4`. Stan po błędach nadal `rented`. |
| `test_domain_404_vs_gateway_404` | `404 {"detail":"Scooter not found"}` z `x-gateway` vs `404` bez `x-gateway` dla `/api/not-a-route` |
| `test_internal_endpoints_are_not_exposed` | `/api/health`, `/api/ready`, `/api/docs`, `/api/openapi.json` → `404` bez `x-gateway` |
| `test_payment_for_missing_scooter_returns_404_through_gateway` | płatność dla nieistniejącej hulajnogi → `404 {"detail":"Scooter not found"}` z `x-gateway` |
| `test_gateway_own_health` | `GET /health` bramki → `{"status":"ok","service":"API-GATEWAY"}` |

### Opóźnienia i ograniczenia

- **Opóźnienie rejestru:** zmiana stanu instancji dociera do bramki po ok. 40–75 s (zmierzone: 38 s, 53 s, 73 s). W tym czasie bramka może kierować ruch na zatrzymaną instancję (`500`) albo nie widzieć nowej (`503`). Nie skracaliśmy interwałów ani nie wyłączaliśmy self-preservation.
- **Brak ponowień i circuit breakera** w bramce: przy jednej instancji każda awaria trafia do klienta jako `500/503`.
- **`500` zamiast `503` przy odmowie połączenia** z nieaktualnego wpisu: kod sam nie mówi, skąd pochodzi błąd. Trzeba patrzeć na treść (`{"detail":...}` z usługi vs `{"timestamp",...}` z bramki), nagłówek `X-Gateway` i logi.
- **Brak uwierzytelniania** i limitów żądań w bramce (poza zakresem LAB4). Bezpieczeństwo opiera się na nasłuchiwaniu tylko na `127.0.0.1`.
- Bezpośrednie porty usług (8101, 8102) nadal działają, więc bramka nie jest jedyną drogą do usług. W środowisku produkcyjnym usługi byłyby dostępne tylko w sieci wewnętrznej (LAB6).
- Płatności są w pamięci: restart Payment Service usuwa je (widoczne w próbach: płatność `1` trzeba było utworzyć ponownie).

## 23. Wykorzystana dokumentacja (EK_03)

| Źródło oficjalnej dokumentacji i wersja | Rozwiązywany problem | Zastosowana konfiguracja | Weryfikacja |
|---|---|---|---|
| [Spring Cloud Gateway — Path Route Predicate Factory](https://docs.spring.io/spring-cloud-gateway/reference/spring-cloud-gateway-server-webflux/request-predicates-factories/path-route-predicate-factory.html) i [StripPrefix GatewayFilter Factory](https://docs.spring.io/spring-cloud-gateway/reference/spring-cloud-gateway-server-webflux/gatewayfilter-factories/stripprefix-factory.html) (Spring Cloud 2025.1.3, Gateway Server WebFlux) | Jak dopasować `/api/scooters` **i** `/api/scooters/...` jedną trasą i jak usunąć `/api`, żeby usługa dostała swoją ścieżkę | `Path=/api/scooters,/api/scooters/**` (dwa wzorce, bo `/**` nie obejmuje samego `/api/scooters`), `StripPrefix=1` | `GET /api/scooters` → `200` (lista), `GET /api/scooters/999` → w Uvicornie `GET /scooters/999`. `/api/not-a-route` → `404` bramki. Test `test_domain_404_vs_gateway_404`. |
| [Spring Cloud Gateway — Global Filters: ReactiveLoadBalancerClientFilter](https://docs.spring.io/spring-cloud-gateway/reference/spring-cloud-gateway-server-webflux/global-filters.html) i [Spring Cloud Netflix — Eureka Client](https://docs.spring.io/spring-cloud-netflix/reference/spring-cloud-netflix.html) | Jak `uri: lb://NAZWA` zamienia się na adres bez portu w konfiguracji; dlaczego bramka nie ma być w rejestrze; co się dzieje, gdy nie ma instancji | `uri: lb://SCOOTER-SERVICE` / `lb://PAYMENT-SERVICE`, `eureka.client.fetch-registry: true`, `register-with-eureka: false`, `discovery.locator.enabled: false`. Dokumentacja filtra: brak instancji daje `503`. | Trasy działają bez portów w konfiguracji, a po zmianie stanu instancji bramka sama się dostosowała. Log `No servers available for service: PAYMENT-SERVICE` i `503` w scenariuszu 3. `/eureka/apps` bez bramki. |
| [Spring Cloud Gateway — Configuration properties (appendix)](https://docs.spring.io/spring-cloud-gateway/reference/appendix.html) | Jakie są właściwości timeoutów klienta HTTP i nagłówka domyślnego | `spring.cloud.gateway.server.webflux.httpclient.connect-timeout: 1000`, `response-timeout: 5s`, `default-filters: AddResponseHeader=X-Gateway, lab4` | `X-Gateway: lab4` w każdej odpowiedzi z trasy. `503` z Payment Service (ok. 2,6 s < 5 s) dotarło do klienta, a nie `504`. |
| [HTTPX — QuickStart / Client](https://www.python-httpx.org/quickstart/) (httpx 0.28.1) | Wspólny klient dla testów integracyjnych, bez proxy z systemu | `httpx.Client(base_url=GATEWAY_URL, timeout=10.0, trust_env=False)` w fixture | `8 passed`. Bez `trust_env=False` systemowe zmienne proxy mogłyby przekierować żądania na `127.0.0.1`. |

**Użycie AI:**
- Narzędzie: Claude (Anthropic), Claude Code.
- Zakres: konfiguracja tras w `application.yml`, testy integracyjne, przeprowadzenie scenariuszy awarii i pomiar czasów, szkic README LAB4.
- Weryfikacja: uruchomienie całego środowiska (Redis, Eureka, obie usługi, bramka), `curl` z podglądem nagłówków, logi Uvicorna i bramki, testy integracyjne uruchomione kilka razy, testy jednostkowe LAB1–LAB3 (23 + 14). Każda tabela w sekcji 22 zawiera wyniki rzeczywiste, a nie oczekiwane. Obaj autorzy przeczytali konfigurację i potrafią zmienić prefiks trasy oraz `StripPrefix` (przykład w sekcji 21).

## 24. Rola bramki na tle Eureki i BFF

- **API Gateway:** wspólne wejście dla wszystkich klientów. Odpowiada za routing, przepisanie ścieżki, wybór instancji i nagłówki. Nie zna modeli domenowych.
- **Eureka:** rejestr adresów. Odpowiada na pytanie „gdzie jest `SCOOTER-SERVICE`?”, ale nie przekazuje żądań. Bez niej bramka nie rozwiązałaby `lb://`.
- **BFF (Backend for Frontend):** bramka **dla jednego typu klienta**, np. aplikacji mobilnej. Może składać odpowiedzi z kilku usług pod potrzeby konkretnego interfejsu. Nasza bramka nie robi agregacji: składanie danych płatności i hulajnogi (`/details`) odbywa się w Payment Service, a nie w bramce.

## 25. Wkład autorów (LAB4)

Role konfigurującego i weryfikującego zostały zamienione względem LAB3. Teraz Oscar konfigurował bramkę, a Bartłomiej ją weryfikował: testy integracyjne i scenariusze awarii. W LAB3 Oscar wykonywał próby ręczne.

- **Oscar Borowiec (nr albumu 131409):** przygotowanie `gateway/` z pakietu, trasy `scooters` i `payments` w `application.yml` (`lb://`, `Path`, `StripPrefix=1`, timeouty, `X-Gateway`), `.gitignore` (`gateway/target/`), tabela tras i odpowiedzi na pytania projektowe, diagram, instrukcja uruchomienia z JDK i Mavenem. README: sekcje 19, 20, 21 i 24.
- **Bartłomiej Bogdan (nr albumu 131407):** testy integracyjne `tests/integration/test_gateway_integration.py` (unikalne ID przez `uuid4`, 4 wymagane i 4 dodatkowe testy), cztery sprawdzenia przez bramkę (MISS/HIT, zapis i unieważnienie, `409/422`, przepływ LAB3), sześć scenariuszy awarii z pomiarem czasu odświeżenia rejestru i analizą logów bramki. README: sekcje 22 i 23.
- **Wspólnie:** wzajemny przegląd konfiguracji i testów, końcowe uruchomienie środowiska i wszystkich testów (23 + 14 jednostkowych, 8 integracyjnych).

---

# LAB5 — komunikacja asynchroniczna (RabbitMQ)

Sekcje 1–25 opisują LAB1–LAB4. Wszystkie wcześniejsze mechanizmy działają dalej: SQLite i Redis, Eureka, bramka, synchroniczne `do_service()` przy tworzeniu płatności oraz testy. W LAB5 doszło jedno zdarzenie domenowe. Payment Service publikuje je po opłaceniu płatności, a Scooter Rental Service je odbiera i aktualizuje swój stan.

## 26. Autorzy i ciągłość projektu

- **Zachowane komponenty:** Scooter Rental Service (SQLite, Redis, Eureka), Payment Service (Eureka, `do_service()` do usługi floty), Eureka Server, API Gateway (konfiguracja tras bez zmian, bo nowe endpointy mieszczą się pod `/api/scooters/**` i `/api/payments/**`). Kontrakt LAB1 `GET /scooters/{id}` jest bez zmian: rekord hulajnogi nie dostał nowych pól (test `test_payment_summary_404_for_missing_scooter_and_scooter_record_untouched`).
- **Dodane pliki:** `scooter-service/app/events.py` (kontrakt, parser zdarzenia, repozytorium zdarzeń), `scooter-service/app/messaging.py` i `payment-service/app/messaging.py` (z pakietu LAB5, z dwiema poprawkami opisanymi w sekcji 28), `scooter-service/tests/test_lab5_consumer.py`, `payment-service/tests/test_lab5_events.py`, `tests/integration/test_async_integration.py`.
- **Zmodyfikowane pliki:** `scooter-service/app/main.py` (parametr `event_broker`, `bind_queue` w lifespanie, 2 endpointy), `scooter-service/app/db_models.py` (2 tabele), `scooter-service/app/models.py` (`PaymentSummary`), `payment-service/app/main.py` (parametr `event_broker`, publikacja w `/pay`), `requirements.txt` obu usług (`pika>=1.3,<2.0`), `tests/conftest.py` obu usług i helper `run()` w testach LAB3 Payment Service (wstrzyknięcie `InMemoryEventBroker`, żeby stare testy nie łączyły się z RabbitMQ), `compose.yaml` (dodany `rabbitmq`), `tests/requirements.txt` (`pika`).
- Wkład autorów: sekcja 33.

## 27. Projekt komunikacji asynchronicznej i kontrakt zdarzenia

| Element kontraktu | Wartość w projekcie | Uzasadnienie |
|---|---|---|
| Producent | **Payment Service** (`PAYMENT-SERVICE`) | Jest właścicielem płatności i jedyną usługą, która wie, że płatność została opłacona |
| Operacja wyzwalająca | `POST /payments/{id}/pay` (przez bramkę `POST /api/payments/{id}/pay`), przejście `pending → paid` | Fakt biznesowy „płatność zakończona” interesuje inne usługi, ale klient nie musi czekać na ich reakcję |
| `event_type` | `PaymentCompleted` | Czas przeszły: zdarzenie opisuje fakt, który już zaszedł |
| Exchange | `pawoom.events`, typ **`topic`**, `durable=True` | Wspólny exchange projektu. `topic` pozwala później dodać np. `payment.*` dla usługi ubezpieczeń bez zmian u producenta. |
| Routing key | `payment.completed` | Schemat `<zasób>.<zdarzenie>` |
| Kolejka | `scooter.payment-events`, `durable=True` | Należy do konsumenta (`<konsument>.<źródło>-events`). Deklaruje ją i wiąże konsument w `lifespan` (`bind_queue`). |
| Konsument | **Scooter Rental Service** (`SCOOTER-SERVICE`) | Flota prowadzi statystyki przychodu każdej hulajnogi (np. do decyzji o serwisie) |
| Skutek u konsumenta | W jednej transakcji SQLite: `scooter_payment_stats` (`paid_payments_count += 1`, `total_paid_amount += amount`, `last_payment_id`, `last_paid_at`) i wpis `event_id` w `processed_events`. Po commicie `summary_cache.delete(scooter_id)` w Redis, potem `basic_ack`. | Stan widoczny przez `GET /api/scooters/{id}/payment-summary` (cache-aside, `X-Cache`) |

**Przykładowy ładunek** (rzeczywista wiadomość z kolejki, odczytana w panelu przez *Get messages*: `routing_key=payment.completed`, `delivery_mode=2`, `content_type=application/json`, `message_id=evt-024663d28cfb`):

```json
{"event_id": "evt-024663d28cfb", "event_type": "PaymentCompleted", "payment_id": 1,
 "scooter_id": 1, "amount": 12.5, "occurred_at": "2026-11-09T13:43:29.906912+00:00"}
```

`event_id` to `evt-` i 12 znaków hex z `uuid4`, a `occurred_at` to ISO 8601 w UTC. Płaski JSON bez pola wersji schematu (decyzja własna, bo instrukcja jej nie wymaga). Nowe pola można dodawać, bo konsument je ignoruje (Tolerant Reader).

**Nowe endpointy usługi floty** (dostępne przez bramkę, bo pasują do `/api/scooters/**`):

| Endpoint | Opis |
|---|---|
| `GET /scooters/{id}/payment-summary` | Podsumowanie płatności hulajnogi, cache-aside z `X-Cache` (klucz `<prefiks>:scooter-payment-summary:<id>`, TTL 60 s). `404`, gdy hulajnoga nie istnieje. |
| `POST /scooters/payment-events/consume` | Pobiera dostępne wiadomości (do 50) przez `basic_get(auto_ack=False)` i je przetwarza. Zwraca `consumed_messages`, `applied_events`, `duplicate_events`, `ignored_events` i `unique_events_processed` (liczba wierszy `processed_events`). `503` przy niedostępnym brokerze, `422` przy błędnym zdarzeniu. |

### Odpowiedzi na pytania projektowe

1. **Dlaczego zdarzenie jest asynchroniczne, a co zostaje synchroniczne?** Po opłaceniu klient potrzebuje tylko potwierdzenia, że jego płatność ma status `paid`. Aktualizacja statystyk floty nie wpływa na tę odpowiedź i może nastąpić później. Dzięki temu `pay` działa także przy wyłączonej usłudze floty (scenariusz 1), a usługi nie są związane czasowo. **Synchroniczne zostaje** sprawdzenie hulajnogi przy `POST /payments` (`do_service("SCOOTER-SERVICE", "/scooters/{id}")` z LAB3), bo bez natychmiastowej odpowiedzi nie da się podjąć decyzji, czy płatność w ogóle może powstać (`404`).
2. **Gdzie jest `publish(...)` względem walidacji, reguły i zapisu?** Kolejność w `pay`: walidacja ścieżki przez Pydantic/FastAPI (`422`) → odczyt płatności (`404`) → reguła `pending → paid` (`409`) → zbudowanie zdarzenia → **`publish`** → zapis `paid` w magazynie płatności. Przy `404/409/422` nie dochodzi do publikacji. Payment Service trzyma płatności w pamięci procesu i nie ma transakcji, więc zmianę stanu zatwierdzamy **dopiero po udanej publikacji** (tak samo robi `PARCEL-SERVICE` w pakiecie LAB5). Przy `BrokerUnavailableError` zwracamy `503`, a płatność zostaje `pending`, więc nie ma „opłaconej” płatności bez zdarzenia i klient może ponowić (scenariusz 4). **Ryzyko:** gdy proces padnie między `publish` a zapisem, zdarzenie zostanie wysłane, a płatność zostanie `pending`. Ponowny `pay` wyśle wtedy drugie zdarzenie z **innym** `event_id` i konsument policzy płatność dwa razy. Produkcyjnie rozwiązałby to Transactional Outbox, czyli tabela `outbox` zapisywana w tej samej transakcji co płatność i osobny proces publikujący. Wymaga to trwałej bazy w Payment Service.
3. **Co robi konsument w SQLite i Redis, żeby `GET` przez bramkę nie zwrócił starej wartości?** Zapisuje zmianę i `event_id` w jednej transakcji (`PaymentEventRepository.apply_payment_completed`), a **po commicie** usuwa klucz `lab5:131409:scooter-service:scooter-payment-summary:<id>`. Kolejny `GET /api/scooters/{id}/payment-summary` daje `MISS` z nową wartością, a następny `HIT` (sprawdzone ręcznie i w teście integracyjnym). Gdy Redis nie działa w chwili `delete`, stara kopia może przetrwać do końca TTL (60 s), tak jak w LAB2.
4. **Jak konsument rozpoznaje duplikat i dlaczego ACK dopiero po zapisie?** Tabela `processed_events` ma klucz główny `event_id`. W tej samej transakcji, w której zmienia stan, konsument najpierw sprawdza, czy `event_id` już jest. Jeśli tak, nie zmienia nic i wysyła ACK (duplikat jest „przetworzony”). Gdyby dwa procesy jednocześnie przetwarzały ten sam `event_id`, klucz główny odrzuci drugi zapis (`IntegrityError`), a cała jego transakcja zostanie wycofana. Lista przetworzonych zdarzeń jest w SQLite, a nie w pamięci, więc przetrwa restart konsumenta (test `test_processed_event_ids_survive_restart`). **ACK po zapisie:** gdyby ACK poszedł przed commitem, a proces padł w trakcie zapisu, broker uznałby wiadomość za dostarczoną i zmiana zginęłaby bezpowrotnie. Przy ACK po zapisie najgorszy przypadek to ponowne dostarczenie, które idempotentność zamienia w brak skutku (*at-least-once* + idempotentny konsument ≈ efekt *exactly-once*).
5. **Co dzieje się z wiadomością, gdy konsument jest zatrzymany?** Kolejka jest trwała (`durable=True`) i istnieje niezależnie od procesu konsumenta, a wiadomość ma `delivery_mode=2` (persistent). Wiadomość czeka w kolejce (`Ready: 1`) i zostanie pobrana przy następnym `/consume` po starcie usługi (scenariusz 1). Przetrwała nawet restart samego RabbitMQ (scenariusz 4). **Warunek:** kolejka musi zostać utworzona (pierwszy start konsumenta) **przed** pierwszą publikacją. Exchange bez powiązanej kolejki odrzuca wiadomości (brak trasy).

### Diagram LAB2–LAB5

```mermaid
flowchart LR
    K[Klient] -->|HTTP :8080 /api/...| G[API Gateway LAB4]
    G -->|lb://PAYMENT-SERVICE| P[Payment Service :8102]
    G -->|lb://SCOOTER-SERVICE| S[Scooter Rental Service :8101]
    P -. rejestracja / pobranie rejestru .-> E[(Eureka :8761)]
    S -. rejestracja .-> E
    G -. pobranie rejestru .-> E
    P -->|"(1) POST /payments: GET /scooters/{id} synchronicznie (LAB3)"| S
    P -->|"(2) POST /payments/{id}/pay: publish payment.completed (LAB5)"| X{{exchange pawoom.events topic}}
    X -->|binding payment.completed| Q[[kolejka scooter.payment-events durable]]
    S -->|"(3) POST /scooters/payment-events/consume: basic_get auto_ack=False, ACK po commicie"| Q
    S -->|zapis stats + processed_events w 1 transakcji| DB[(SQLite app.db LAB2)]
    S -->|po commicie: DEL scooter-payment-summary:id| R[(Redis LAB2)]
```

Wersja tekstowa dla podglądów bez Mermaid:

```
Klient ─► Gateway :8080 ─► PAYMENT-SERVICE :8102 ──(1) HTTP przez Eurekę, LAB3──► SCOOTER-SERVICE :8101
                                    │                                                   ▲   │
                                    │(2) publish payment.completed                      │   ├─► SQLite (stats + processed_events)
                                    ▼                                                   │   └─► Redis (DEL po commicie)
                        exchange pawoom.events (topic)                                  │
                                    │ binding payment.completed                         │(3) basic_get + ACK
                                    ▼                                                   │
                        kolejka scooter.payment-events (durable) ───────────────────────┘
```

### Saga: choreografia i orkiestracja

Przepływ „opłacenie → aktualizacja floty” to najprostsza **choreografia**: nie ma centralnego koordynatora. Payment Service ogłasza fakt (`PaymentCompleted`), a Scooter Rental Service sam decyduje, co z nim zrobić. Usługi znają tylko kontrakt zdarzenia, a nie siebie nawzajem. W pełnej Sadze kolejne kroki (np. ubezpieczenie przejazdu z planu projektu) reagowałyby na zdarzenia poprzednich. Kroki kompensujące, np. `PaymentRefunded` cofające statystyki, byłyby publikowane jako kolejne zdarzenia. W **orkiestracji** osobny orkiestrator z własną bazą stanów Sagi wysyła polecenia do usług po kolei i przy błędzie sam uruchamia kompensacje. Daje to jedno miejsce z widokiem całego procesu, ale tworzy dodatkowy komponent i centralną zależność. Orkiestratora nie budujemy (poza zakresem LAB5). Konsument już teraz ignoruje nieznane typy zdarzeń, np. `PaymentRefunded` (test `test_tolerant_reader_ignores_unknown_fields_and_other_event_types`), co pozwala rozwijać choreografię bez łamania istniejących usług.

## 28. Implementacja producenta i konsumenta

**Producent (`payment-service/app/main.py`, `pay`):** endpoint jest zwykłym `def`, bo `RabbitEventBroker.publish` (pika `BlockingConnection`) blokuje, a FastAPI uruchamia go w puli wątków, nie blokując pętli zdarzeń. Kolejność i obsługa `503` są opisane w odpowiedzi 2 w sekcji 27. Producent **nie deklaruje kolejki**. Zna tylko exchange i routing key, a `basic_publish` nie przyjmuje nazwy kolejki. O tym, które kolejki dostaną wiadomość, decydują powiązania (bindings) w brokerze.

**Konsument (`scooter-service/app/events.py`, `main.py`):**
1. `lifespan`: zasoby LAB2 → `broker.bind_queue("scooter.payment-events", "payment.completed")` (`BrokerUnavailableError` jest łapany, więc start HTTP nie pada bez brokera) → `eureka_client.start()`. Przy zamykaniu: `stop()` → `broker.close()` → zamknięcie Redisa i bazy.
2. `consume_available` pobiera wiadomości przez `basic_get(auto_ack=False)`.
3. `parse_payment_completed` (Tolerant Reader): wymaga `event_id`, `scooter_id`, `payment_id` (dodatnie int) i `amount > 0`. Pozostałe pola ignoruje, a inny `event_type` daje ACK bez skutku (`ignored_events`).
4. `apply_payment_completed`: jedna transakcja (sprawdzenie duplikatu → zmiana statystyk → zapis `event_id` → commit).
5. Po commicie `summary_cache.delete(scooter_id)`.
6. Powrót handlera bez wyjątku → `basic_ack`. Wyjątek (błędne pola, nieznana hulajnoga, niepoprawny JSON) → `basic_nack(requeue=True)` i odpowiedź `422`.

**Poprawki w `messaging.py` z pakietu LAB5** (opisane komentarzem w kodzie):
- `params.BlockedConnectionTimeout = 2.0` rzucał `AttributeError: 'URLParameters' object has no attribute 'BlockedConnectionTimeout'` (pika 1.4.4) i **przerywał start usługi floty** (`Application startup failed`). Poprawna nazwa to `blocked_connection_timeout`. Testy pakietu tego nie wykrywały, bo używają tylko `InMemoryEventBroker`. Dodaliśmy test regresyjny `test_rabbit_broker_maps_connection_failure_to_broker_unavailable`.
- W `RabbitEventBroker.consume_available` błąd handlera był po `basic_nack` przepakowywany na `BrokerUnavailableError`, co dawało mylące `503` „broker niedostępny” przy złym zdarzeniu. Teraz `ValueError` i `LookupError` są przekazywane dalej, a endpoint zwraca `422`.

## 29. Uruchomienie, konfiguracja i zatrzymanie

- **Wersje:** Python 3.14.0, **pika 1.4.4**, **RabbitMQ 3.13.7** (obraz `rabbitmq:3.13-management-alpine`), FastAPI 0.162.2, SQLAlchemy 2.0.57, redis-py 6.4.0, Redis 7, `py-eureka-client` 0.13.3, httpx 0.28.1, pytest 8.4.2. Bramka: JDK Temurin 21.0.13, Maven 3.9.11, Spring Boot 4.1.1, Spring Cloud 2025.1.3.
- **Procesy** (wszystkie na `127.0.0.1`):

| Proces | Katalog | Port | Zmienne środowiskowe |
|---|---|---|---|
| Redis | Docker `lab2-redis` | 6379 | — |
| Eureka + RabbitMQ | `lab5` (`docker compose up --build -d`) | 8761; 5672 (AMQP), 15672 (panel `guest`/`guest`) | — |
| Scooter Rental Service | `lab5/scooter-service` | 8101 | `EUREKA_SERVER_URL=http://127.0.0.1:8761`, `SERVICE_NAME=SCOOTER-SERVICE`, `SERVICE_PORT=8101`, `INSTANCE_IP=127.0.0.1`, `INSTANCE_HOST=localhost`, `DATABASE_URL=sqlite:///./app.db`, `REDIS_URL=redis://localhost:6379/0`, `CACHE_PREFIX=lab5:131409:scooter-service`, **`RABBITMQ_URL=amqp://guest:guest@127.0.0.1:5672/%2F`** |
| Payment Service | `lab5/payment-service` | 8102 | `EUREKA_SERVER_URL`, `SERVICE_NAME=PAYMENT-SERVICE`, `SERVICE_PORT=8102`, `INSTANCE_IP`, `INSTANCE_HOST` jak wyżej, **`RABBITMQ_URL=amqp://guest:guest@127.0.0.1:5672/%2F`** |
| API Gateway | `lab5/gateway` | 8080 | `JAVA_HOME` i `Path` jak w sekcji 21 |

**Kolejność uruchomienia** (każdy proces w osobnym terminalu PowerShell):

```powershell
# Terminal 0 (lab5): infrastruktura
docker start lab2-redis
docker compose up --build -d          # eureka + rabbitmq

# Terminal 1 (lab5\scooter-service) - KONSUMENT uruchamiany przed pierwszą publikacją (tworzy kolejkę)
# pierwszy raz: python -m venv .venv; .\.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:EUREKA_SERVER_URL = 'http://127.0.0.1:8761'; $env:SERVICE_NAME = 'SCOOTER-SERVICE'; $env:SERVICE_PORT = '8101'
$env:INSTANCE_IP = '127.0.0.1'; $env:INSTANCE_HOST = 'localhost'
$env:DATABASE_URL = 'sqlite:///./app.db'; $env:REDIS_URL = 'redis://localhost:6379/0'; $env:CACHE_PREFIX = 'lab5:131409:scooter-service'
$env:RABBITMQ_URL = 'amqp://guest:guest@127.0.0.1:5672/%2F'
.\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8101

# Terminal 2 (lab5\payment-service) - PRODUCENT
$env:EUREKA_SERVER_URL = 'http://127.0.0.1:8761'; $env:SERVICE_NAME = 'PAYMENT-SERVICE'; $env:SERVICE_PORT = '8102'
$env:INSTANCE_IP = '127.0.0.1'; $env:INSTANCE_HOST = 'localhost'
$env:RABBITMQ_URL = 'amqp://guest:guest@127.0.0.1:5672/%2F'
.\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8102

# Terminal 3 (lab5\gateway)
$env:JAVA_HOME = 'C:\Users\oszcz\tools\jdk-21.0.13+9'
$env:Path = "$env:JAVA_HOME\bin;C:\Users\oszcz\tools\apache-maven-3.9.11\bin;$env:Path"
mvn spring-boot:run
```

**Weryfikacja przez bramkę** (po wpisach `UP` w Eurece; panel kolejki: <http://127.0.0.1:15672/#/queues/%2F/scooter.payment-events>):

```powershell
'{"id":1,"name":"Hulajnoga 1","model":"Xiaomi Mi 4 Pro"}' | Out-File -Encoding ascii scooter.json
curl.exe -i -X POST http://127.0.0.1:8080/api/scooters -H "Content-Type: application/json" --data-binary "@scooter.json"
curl.exe -i http://127.0.0.1:8080/api/scooters/1/payment-summary       # MISS, potem HIT
'{"id":1,"scooter_id":1,"amount":12.5}' | Out-File -Encoding ascii payment.json
curl.exe -i -X POST http://127.0.0.1:8080/api/payments -H "Content-Type: application/json" --data-binary "@payment.json"
curl.exe -i -X POST http://127.0.0.1:8080/api/payments/1/pay           # publikacja -> kolejka Ready: 1
docker exec lab5-rabbitmq rabbitmqctl list_queues name messages_ready messages_unacknowledged
curl.exe -i -X POST http://127.0.0.1:8080/api/scooters/payment-events/consume
curl.exe -i http://127.0.0.1:8080/api/scooters/1/payment-summary       # MISS z paid_payments_count=1, potem HIT
```

Panel Management odświeża liczniki kolejek co ok. 5 s. Do dokładnych odczytów używaliśmy `rabbitmqctl list_queues`, który pokazuje stan bieżący.

**Testy:**

```powershell
cd lab5\scooter-service; .\.venv\Scripts\python.exe -m pytest tests -q     # 33 passed (23 LAB1-LAB3 + 10 LAB5)
cd ..\payment-service;   .\.venv\Scripts\python.exe -m pytest tests -q     # 18 passed (14 LAB3 + 4 LAB5)
cd ..                    # testy integracyjne: wymagają wszystkich procesów
python -m venv tests\.venv; .\tests\.venv\Scripts\python.exe -m pip install -r tests\requirements.txt   # pierwszy raz
.\tests\.venv\Scripts\python.exe -m pytest tests\integration -q            # 11 passed (8 LAB4 + 3 LAB5)
```

**Zatrzymanie:** `Ctrl+C` w terminalu bramki, potem w terminalach obu usług, `docker compose down` w `lab5` (Eureka i RabbitMQ; kolejka i wiadomości giną razem z kontenerem), `docker stop lab2-redis`. Reset danych: usunięcie `lab5/scooter-service/app.db` i własnych kluczy `lab5:131409:scooter-service:*` (bez `FLUSHALL`). Opróżnienie kolejki: `POST /api/scooters/payment-events/consume` albo *Purge* w panelu.

## 30. Wyniki weryfikacji i eksperymentów

Wykonano 2026-11-09 przy działających: Redis, Eureka, RabbitMQ 3.13.7, obu usługach i bramce. Usługi zatrzymywano poprawnie (`CTRL_BREAK`, jak `Ctrl+C`). Stan kolejki odczytywano przez `rabbitmqctl list_queues` (`ready`/`unacked`), a stan bazy przez `sqlite3`.

| Scenariusz | Stan początkowy i działanie | Oczekiwany wynik | Rzeczywisty wynik: HTTP, kolejka, dane | Wniosek techniczny |
|---|---|---|---|---|
| Konfiguracja brokera po starcie konsumenta | Start Scooter Rental Service z `RABBITMQ_URL` | exchange, kolejka i powiązanie istnieją | API panelu: `pawoom.events topic durable=True`; `scooter.payment-events durable=True ready=0`; binding `pawoom.events -> scooter.payment-events payment.completed` | `bind_queue` w lifespanie deklaruje topologię idempotentnie (`*_declare`) |
| Publikacja po poprawnym zapisie (przez `:8080`) | Hulajnoga `1`, płatność `1` `pending`. `POST /api/payments/1/pay` | `200 paid`, wiadomość w kolejce | `200 {"id":1,...,"status":"paid"}`, `X-Gateway: lab4`. Wiadomość w kolejce: `routing_key=payment.completed`, `delivery_mode=2`, ładunek z sekcji 27 | Utworzenie płatności (`POST /api/payments`) niczego nie publikuje. Zdarzenie powstaje dopiero przy zmianie `pending → paid`. |
| Odbiór, `ACK`, aktualizacja SQLite, unieważnienie Redis | Podsumowanie hulajnogi `1` w cache (`MISS`, potem `HIT`, `paid_payments_count: 0`). `POST /api/scooters/payment-events/consume`, 2× `GET .../payment-summary` | `consumed_messages: 1`, kolejka `0`, `MISS` z nowym stanem, potem `HIT` | `{"consumed_messages":1,"applied_events":1,"duplicate_events":0,"ignored_events":0,"unique_events_processed":1}`; kolejka `ready=0 unacked=0`; `GET` → `x-cache: MISS` `{"paid_payments_count":1,"total_paid_amount":12.5,"last_payment_id":1,...}`, kolejny → `HIT`. `GET /api/scooters/1` bez zmian (`available`). | ACK dopiero po commicie, a klucz Redis usunięty po commicie, więc bramka nie pokazała starej wartości |
| **(1)** Zatrzymany konsument | Płatność `2` utworzona przy działającej usłudze floty. Poprawne zatrzymanie Scooter Rental Service, `POST /api/payments/2/pay`, start usługi, `consume` | wiadomość czeka (`Ready: 1`), po starcie przetworzona (`Ready: 0`) | Przy zatrzymanym konsumencie: `pay` → `200 paid` (producent działa niezależnie), kolejka `ready=1 unacked=0`, 0 konsumentów. Po starcie usługi nadal `ready=1`. `consume` → `consumed_messages: 1`, `applied_events: 1`, `unique_events_processed: 2`, kolejka `ready=0`. `payment-summary` → `MISS`, `paid_payments_count: 2`, `total_paid_amount: 20.0` | Trwała kolejka buforuje zdarzenia niezależnie od procesu konsumenta. Spójność jest ostateczna: przez czas przestoju statystyki były nieaktualne. |
| **(2)** Duplikat tego samego `event_id` | Panel Management → API `POST /api/exchanges/%2F/pawoom.events/publish`, 2× ta sama wiadomość `event_id=evt-manual-dup-01`, `amount=3.0` | `consumed_messages: 2`, `unique_events_processed` +1, skutek raz | Obie publikacje `{"routed":true}`, kolejka `ready=2`. `consume` przez bramkę → `{"consumed_messages":2,"applied_events":1,"duplicate_events":1,...,"unique_events_processed":3}` (było 2). `paid_payments_count` 2 → **3** (nie 4), `total_paid_amount` 20.0 → 23.0. W SQLite `processed_events` jest jeden wiersz `evt-manual-dup-01`. Kolejka `ready=0`. | Oba egzemplarze dostały ACK, ale zmiana została zastosowana raz (klucz główny `event_id`) |
| **(3)** Dane odrzucone u producenta | Płatność `1` już `paid`. `POST /api/payments/1/pay`, `/api/payments/999/pay`, `/api/payments/abc/pay`, `POST /api/payments` z `amount: -1` | `409`, `404`, `422`, brak nowych wiadomości | `409 {"detail":"Payment is already paid"}`, `404 {"detail":"Payment not found"}`, `422`, `422` (wszystkie z `X-Gateway: lab4`). Kolejka przed i po: `ready=0`. Licznik `publish_in` exchange'a bez zmian (`4` = 2 płatności + 2 ręczne duplikaty). | Publikacja jest po walidacji i regule, więc odrzucona operacja nie produkuje zdarzenia |
| **(4)** Zatrzymany broker | Płatność `3` opłacona (kolejka `ready=1`), płatność `4` `pending`. `docker compose stop rabbitmq`, `pay 4`, `consume`, `docker compose start rabbitmq`, ponowny `pay 4`, `consume` | kontrolowane `503`, brak niespójności; po starcie komunikacja wraca | `pay 4` → `503 {"detail":"RabbitMQ broker is unavailable"}` (ok. 2,0 s, `socket_timeout`), `X-Gateway: lab4`. Płatność `4` nadal `pending`. `consume` → `503` z tym samym `detail`. `:8102/health` → `200`, `payment-summary` → `200`. W logach obu usług 0 `Traceback`. Po `docker compose start rabbitmq` kolejka nadal `ready=1` (wiadomość płatności `3` **przetrwała restart brokera**). Ponowny `pay 4` → `200 paid`, kolejka `ready=2`. `consume` → `consumed_messages: 2`, `applied_events: 2`, kolejka `0`. `paid_payments_count: 5`, `total_paid_amount: 33.0`. | Awaria brokera nie psuje stanu: producent nie zatwierdza `paid` bez publikacji, a konsument niczego nie zmienia. Trwała kolejka i `delivery_mode=2` chronią wiadomości przy restarcie RabbitMQ. |

### Testy automatyczne LAB5

Testy jednostkowe używają `InMemoryEventBroker` (bez RabbitMQ). Wszystkie wcześniejsze testy dostają ten broker przez fixture, więc nie łączą się z siecią.

| Plik i test | Co sprawdza |
|---|---|
| `payment-service/tests/test_lab5_events.py::test_pay_publishes_payment_completed_event` | **(1) publikacja:** `routing_key == "payment.completed"`, dokładny zestaw pól JSON, `event_type`, `event_id` z prefiksem `evt-`, `occurred_at` w UTC, wiadomość w kolejce związanej kluczem. Utworzenie płatności nie publikuje. |
| `scooter-service/tests/test_lab5_consumer.py::test_consumer_binds_queue_processes_event_and_invalidates_cache` | **(1) odbiór i przetwarzanie:** `bind_queue` w lifespanie, konsumpcja, zmiana w SQLite, usunięcie klucza Redis, potem `MISS` z nowym stanem i `HIT`, kolejka pusta |
| `test_duplicate_event_id_is_applied_exactly_once` | **(2) idempotentność:** 3 dostarczenia tego samego `event_id` (2 w jednym `consume`, 1 w kolejnym), stan zmieniony raz |
| `test_processed_event_ids_survive_restart` | idempotentność po restarcie konsumenta (lista w SQLite) |
| `payment-service/...::test_rejected_operations_do_not_publish` | **(3) brak publikacji przy `409`, `404`, `422`:** `broker.published == []` |
| `payment-service/...::test_broker_outage_returns_503_and_payment_stays_pending` | **(4) awaria brokera** (`down=True`): `503`, płatność `pending`, po powrocie brokera ponowienie się udaje |
| `scooter-service/...::test_broker_outage_returns_503_and_keeps_state` | **(4)** po stronie konsumenta: `503`, stan bez zmian, wiadomość czeka |
| `test_invalid_event_is_rejected_requeued_and_changes_nothing`, `test_event_for_unknown_scooter_is_rejected_without_changes` | błędne zdarzenie daje `422`, wiadomość zostaje w kolejce (NACK), brak zmian |
| `test_tolerant_reader_ignores_unknown_fields_and_other_event_types` | nieznane pola i inny `event_type` są ignorowane |
| `test_payment_summary_404_for_missing_scooter_and_scooter_record_untouched`, `test_two_events_accumulate_amounts` | `404`, kontrakt LAB1 bez zmian, sumowanie kwot |
| `test_rabbit_broker_maps_connection_failure_to_broker_unavailable` | regresja poprawki `blocked_connection_timeout` |
| `payment-service/...::test_broker_closed_on_shutdown_and_each_pay_has_unique_event_id` | `broker.close()` przy zamknięciu, unikalne `event_id` |

**Testy integracyjne LAB5** (`tests/integration/test_async_integration.py`, prawdziwy RabbitMQ przez `pika` i bramka): `test_pay_publishes_event_consumer_updates_state_and_cache` (kolejka `1` po `pay`, `0` po `consume`, `MISS`/`HIT`), `test_duplicate_delivery_is_applied_once` (2× ta sama wiadomość wysłana bezpośrednio do exchange'a, skutek raz), `test_rejected_operations_do_not_publish` (`409/404/422` przy pustej kolejce). Razem z testami LAB4: **`11 passed`**, dwa razy z rzędu.

**Wyniki:** `scooter-service` **33 passed**, `payment-service` **18 passed**, integracyjne **11 passed**.

## 31. Ograniczenia (spójność ostateczna)

- **Spójność ostateczna:** między `pay` a `consume` statystyki floty są nieaktualne. Konsumpcja jest wyzwalana ręcznie endpointem (wymóg ćwiczenia), więc opóźnienie zależy od tego, kiedy ktoś go wywoła. Produkcyjnie konsument działałby stale (`basic_consume`) w osobnym wątku lub procesie.
- **Ryzyko między publikacją a zapisem u producenta** (odpowiedź 2 w sekcji 27): przy awarii procesu w tym miejscu ponowny `pay` może wysłać drugie zdarzenie z nowym `event_id`. Rozwiązaniem byłby Transactional Outbox (wymaga trwałej bazy w Payment Service).
- **Brak DLQ i limitu ponowień:** błędne zdarzenie (`422`) wraca do kolejki (`basic_nack(requeue=True)`) i blokuje następne wiadomości przy każdym `consume`, bo `basic_get` pobiera je w kolejności. Trzeba je usunąć ręcznie z panelu albo dodać dead-letter exchange z limitem prób (poza zakresem).
- **Kolejność wiadomości** nie ma znaczenia dla naszego skutku (sumowanie), ale `last_payment_id` i `last_paid_at` pokazują wiadomość przetworzoną **ostatnio**, a nie płatność najpóźniejszą w czasie.
- **Kolejka musi istnieć przed publikacją:** zdarzenia opublikowane, zanim konsument choć raz wystartował, są przez exchange odrzucane (brak powiązania). Można by temu zapobiec przez `mandatory=True` u producenta albo deklarowanie topologii w osobnym kroku wdrożenia.
- **Nowe połączenie AMQP na każdą publikację i konsumpcję** (tak działa `RabbitEventBroker` z pakietu): proste i odporne na restart brokera, ale wolniejsze niż stałe połączenie z kanałem.
- **`create_all` nie migruje:** nowe tabele powstają automatycznie, ale zmiana istniejących kolumn wymagałaby migracji (Alembic).
- Brak publisher confirms: `basic_publish` bez potwierdzeń nie gwarantuje, że broker zapisał wiadomość przed odpowiedzią `200`.

## 32. Wykorzystana dokumentacja (EK_03)

| Źródło i wersja | Rozwiązywany problem | Zastosowanie | Weryfikacja |
|---|---|---|---|
| [RabbitMQ — AMQP 0-9-1 Model Explained](https://www.rabbitmq.com/tutorials/amqp-concepts) i [Tutorial 4/5: Routing / Topics (Python, pika)](https://www.rabbitmq.com/tutorials/tutorial-four-python) (RabbitMQ 3.13) | Jak producent ma trafić do kolejki konsumenta, nie znając jej nazwy | Exchange `pawoom.events` typu `topic`, producent podaje tylko `routing_key="payment.completed"`, a konsument wiąże swoją kolejkę (`queue_bind`) | Binding widoczny w API panelu; publikacja przez panel z samym routing key trafiła do kolejki (`{"routed":true}`) |
| [RabbitMQ — Consumer Acknowledgements and Publisher Confirms](https://www.rabbitmq.com/docs/confirms) i [Queues: Durability](https://www.rabbitmq.com/docs/queues) | Kiedy potwierdzać wiadomość i jak sprawić, żeby przetrwała zatrzymanie konsumenta i brokera | `basic_get(auto_ack=False)`, `basic_ack` po commicie, `basic_nack(requeue=True)` przy błędzie; `queue_declare(durable=True)`, `delivery_mode=2` | Scenariusz 1 (wiadomość czekała), scenariusz 4 (przetrwała restart brokera), test NACK (`test_invalid_event_is_rejected_requeued_and_changes_nothing`) |
| [Pika — Connection parameters / BlockingConnection & Channel](https://pika.readthedocs.io/en/stable/modules/parameters.html) (pika 1.4.4) | Start usługi floty przerywał `AttributeError` w `messaging.py` z pakietu | `params.socket_timeout = 2.0`, `params.blocked_connection_timeout = 2.0` (nazwy z dokumentacji `URLParameters`) | Usługa startuje, przy zatrzymanym brokerze `503` po ok. 2 s, test regresyjny sprawdza obie wartości |

**Użycie AI:**
- Narzędzie: Claude (Anthropic), Claude Code.
- Zakres: projekt kontraktu zdarzenia, kod producenta i konsumenta, testy jednostkowe i integracyjne, przeprowadzenie scenariuszy, szkic README LAB5.
- Weryfikacja: wszystkie testy (33 + 18 jednostkowych, 11 integracyjnych), scenariusze z prawdziwym RabbitMQ i odczytem kolejki przez `rabbitmqctl`, podgląd wiadomości w panelu, sprawdzenie tabel w SQLite. Błąd w `messaging.py` wyszedł dopiero przy uruchomieniu z prawdziwym brokerem, a testy z `InMemoryEventBroker` go nie pokazały. To przykład, dlaczego same testy z atrapami nie wystarczają.

## 33. Wkład autorów (LAB5)

- **Oscar Borowiec (nr albumu 131409):** producent w Payment Service: kontrakt zdarzenia `PaymentCompleted`, publikacja w `/pay` po regule i obsługa `503`, wstrzyknięcie `InMemoryEventBroker` do testów LAB3, testy `test_lab5_events.py`. Konsument w Scooter Rental Service: tabele `scooter_payment_stats` i `processed_events`, `app/events.py` (Tolerant Reader, idempotentna transakcja), `bind_queue` w lifespanie, endpointy `/payment-summary` (cache-aside) i `/payment-events/consume`, unieważnianie Redisa po commicie, testy `test_lab5_consumer.py`. Poprawka `blocked_connection_timeout` z testem regresyjnym. Scenariusze 1 i 2. README: sekcje 27 (pytania 3–5), 28 i 30.
- **Bartłomiej Bogdan (nr albumu 131407):** RabbitMQ w `compose.yaml`, testy integracyjne `test_async_integration.py`, scenariusze 3 i 4, poprawka przekazywania błędów handlera w `messaging.py`. README: sekcje 26, 27 (pytania 1–2, Saga), 29, 31 i 32.
- **Wspólnie:** wybór zdarzenia i granic usług, diagram, wzajemny przegląd kodu, końcowe uruchomienie wszystkich testów.

---

# LAB5 (rozszerzenie) — usługi 3 i 4: ubezpieczenia i serwis

Plan projektu (sekcja 1) zakładał cztery usługi: flotę, płatności, ubezpieczenia i serwis. Dwie pierwsze działały od LAB3. Teraz dochodzą pozostałe dwie, zbudowane według tego samego wzorca co Payment Service (własny magazyn, odczyt hulajnogi z `SCOOTER-SERVICE` przez Eurekę, mapowanie błędów `404/502/503`). Usługi 3 i 4 napisał Bartłomiej Bogdan (commit `76506a0`). Poprzednie usługi i ich kontrakty **nie zmieniły się** — Payment Service nadal publikuje to samo zdarzenie `PaymentCompleted`.

## 34. Insurance Service i Maintenance Service

| Usługa | Odpowiedzialność | Właściciel danych | Nazwa w Eurece | Port |
|---|---|---|---|---:|
| Insurance Service (`insurance-service/`) | Polisy ubezpieczeniowe hulajnóg oraz automatyczne rekordy pokrycia tworzone ze zdarzeń płatności | Polisy (`id`, `scooter_id`, `rate_percent`, `status`) i rekordy pokrycia — w pamięci procesu | `INSURANCE-SERVICE` | 8103 |
| Maintenance Service (`maintenance-service/`) | Zlecenia serwisowe i ich cykl życia | Zlecenia (`id`, `scooter_id`, `description`, `status`) — w pamięci procesu | `MAINTENANCE-SERVICE` | 8104 |

**Granice:** żadna z usług nie ma dostępu do bazy ani Redisa floty i nie zmienia statusu hulajnogi. Trzymają tylko odniesienie `scooter_id`, a aktualne dane hulajnogi czytają przez `GET /scooters/{id}` (`do_service("SCOOTER-SERVICE", ..., timeout=3)`, błędy mapowane tak jak w sekcji 15).

### Insurance Service

| Metoda i ścieżka (po `StripPrefix`) | Opis | Kody |
|---|---|---|
| `GET /health` | Proces żyje | 200 |
| `GET /insurances`, `GET /insurances/{id}` | Lista i szczegóły polis | 200, 404 |
| `POST /insurances` | Polisa `{"id", "scooter_id", "rate_percent"}` (stawka składki w % płatności). **Wywołuje `SCOOTER-SERVICE`.** | 201, 404, 409, 422, 502, 503 |
| `POST /insurances/{id}/cancel` | Anulowanie: tylko z `active` do `cancelled` | 200, 404, 409 |
| `GET /insurances/{id}/details` | Polisa z **aktualnymi** danymi hulajnogi. **Wywołuje `SCOOTER-SERVICE`.** | 200, 404, 502, 503 |
| `GET /coverage` | Rekordy pokrycia utworzone ze zdarzeń | 200 |
| `POST /insurances/payment-events/consume` | Pobiera do 50 wiadomości z kolejki i tworzy pokrycie | 200, 422, 503 |

Walidacja: `id > 0`, `scooter_id > 0`, `0 < rate_percent ≤ 100`. Polisę można anulować tylko raz (drugi raz `409 {"detail": "Insurance is already cancelled"}`). Błędne dane dają `422` bez wywołania zależności.

**Dwa różne pojęcia, które łatwo pomylić.** *Polisa* (`/insurances`) jest tworzona ręcznie przez klienta i określa stawkę składki w procentach (`rate_percent`, np. `5` = 5%). *Rekord pokrycia* (`/coverage`) powstaje **automatycznie** ze zdarzenia `PaymentCompleted`, a składka w PLN to stawka polisy od kwoty płatności (`premium = round(amount × rate_percent / 100, 2)`; rekord przechowuje też użytą `rate_percent`). Pokrycie powstaje **tylko dla hulajnogi z aktywną polisą** (stan w chwili odbioru zdarzenia) i wskazuje ją w polu `insurance_id`; przy kilku aktywnych polisach wybierana jest ta o najmniejszym `id`. Płatność za hulajnogę bez polisy (lub z polisą anulowaną) jest potwierdzana (ACK) i liczona jako `uninsured_events`, a rekord pokrycia nie powstaje.

**Konsument zdarzenia** (`app/events.py`, `app/main.py`): kolejka `insurance.payment-events` (`durable`), wiązana z exchange `pawoom.events` kluczem `payment.completed` w `lifespan`. Zasady są takie same jak w usłudze floty (sekcja 28): Tolerant Reader (`parse_payment_completed`), `basic_get(auto_ack=False)`, ACK po przetworzeniu, `basic_nack(requeue=True)` i `422` przy błędnym zdarzeniu, `503` przy niedostępnym brokerze. Idempotentność: zbiór `processed_events` (po `event_id`), a dodatkowo rekord pokrycia jest kluczowany po `payment_id`, więc ta sama płatność nie utworzy dwóch rekordów. Odpowiedź `consume` zawiera `consumed_messages`, `applied_events`, `duplicate_events`, `ignored_events`, `uninsured_events` i `total_coverage_records`.

### Maintenance Service

| Metoda i ścieżka (po `StripPrefix`) | Opis | Kody |
|---|---|---|
| `GET /health` | Proces żyje | 200 |
| `GET /jobs`, `GET /jobs/{id}` | Lista i szczegóły zleceń | 200, 404 |
| `POST /jobs` | Zlecenie `{"id", "scooter_id", "description"}` (opis 1–500 znaków). **Wywołuje `SCOOTER-SERVICE`.** | 201, 404, 409, 422, 502, 503 |
| `POST /jobs/{id}/start` | `pending → in_progress` | 200, 404, 409 |
| `POST /jobs/{id}/complete` | `in_progress → completed` | 200, 404, 409 |
| `GET /jobs/{id}/details` | Zlecenie z aktualnymi danymi hulajnogi. **Wywołuje `SCOOTER-SERVICE`.** | 200, 404, 502, 503 |

Reguła biznesowa (maszyna stanów): `pending → in_progress → completed`. Rozpocząć można tylko zlecenie `pending`, zakończyć tylko `in_progress`. Odrzucona operacja (`409`, `detail` zawiera aktualny status) nie zmienia stanu. Usługa **nie publikuje i nie konsumuje zdarzeń**, więc nie potrzebuje `RABBITMQ_URL`.

### Trasy w bramce

Do `gateway/src/main/resources/application.yml` doszły dwie trasy (obie z `StripPrefix=1`, `lb://` po nazwie z Eureki). **Po zmianie konfiguracji trzeba przebudować jar** (`mvn package` w `gateway/`), bo uruchamiany jest `target/api-gateway.jar`.

| Klient (`:8080`) | `id` trasy | `uri` | Ścieżka w usłudze |
|---|---|---|---|
| `/api/insurances/**` oraz `/api/coverage/**` | `insurances` | `lb://INSURANCE-SERVICE` | `/insurances/**`, `/coverage/**` |
| `/api/jobs/**` | `maintenance` | `lb://MAINTENANCE-SERVICE` | `/jobs/**` |

### Jedno zdarzenie, dwóch konsumentów (fan-out)

Producent (Payment Service) publikuje `PaymentCompleted` **raz**, z kluczem `payment.completed`, i nie zna konsumentów. Każdy konsument ma **własną kolejkę** związaną tym samym kluczem, więc broker kopiuje wiadomość do obu. Każdy odbiera ją niezależnie i we własnym tempie.

```
                                                  ┌─► kolejka scooter.payment-events    ─► SCOOTER-SERVICE   (statystyki hulajnogi)
PAYMENT-SERVICE ─ publish payment.completed ─► exchange pawoom.events (topic)
                                                  └─► kolejka insurance.payment-events  ─► INSURANCE-SERVICE (pokrycie, składka = stawka % z polisy)
```

Dodanie konsumenta nie wymagało żadnej zmiany w producencie. To praktyczne zastosowanie uzasadnienia z sekcji 27, dlaczego exchange jest typu `topic`.

## Uruchomienie (usługi 3 i 4)

Najprościej jednym poleceniem z katalogu głównego repozytorium (Docker Desktop musi działać):

```powershell
.\lab5\scripts\start-lab5.ps1      # Redis (kontener lab5), Eureka, RabbitMQ, 4 usługi, bramka; czeka na wszystkie trasy
.\lab5\scripts\stop-lab5.ps1       # zatrzymanie (opcje: -ResetData kasuje app.db, -StopRedis zatrzymuje Redisa)
```

Ręcznie, w osobnych konsolach, dochodzą do sekcji 29 dwa procesy. Zmienne jak dla Payment Service, zmieniają się tylko nazwa i port:

```powershell
# lab5\insurance-service  (uruchom PRZED pierwszym pay - tworzy swoją kolejkę)
$env:SERVICE_NAME = 'INSURANCE-SERVICE'; $env:SERVICE_PORT = '8103'
# + EUREKA_SERVER_URL, INSTANCE_IP, INSTANCE_HOST, RABBITMQ_URL jak w Payment Service
.\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8103

# lab5\maintenance-service  (bez RABBITMQ_URL)
$env:SERVICE_NAME = 'MAINTENANCE-SERVICE'; $env:SERVICE_PORT = '8104'
# + EUREKA_SERVER_URL, INSTANCE_IP, INSTANCE_HOST
.\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8104
```

Pierwszy raz: `py -m venv .venv` i `.\.venv\Scripts\python.exe -m pip install -r requirements.txt` w obu katalogach.

## Wyniki weryfikacji (usługi 3 i 4)

Wykonano 2026-11-17: Windows 11, Python 3.14, Redis 7, RabbitMQ 3.13 i Eureka w Dockerze, cztery usługi i bramka przez Uvicorn i Javę 21. Usługi zatrzymywano przez zakończenie procesu.

| Scenariusz | Stan i żądanie | Wynik rzeczywisty |
|---|---|---|
| Rejestracja | Start wszystkich procesów | W Eurece `PAYMENT-SERVICE`, `INSURANCE-SERVICE`, `MAINTENANCE-SERVICE`, `SCOOTER-SERVICE` ze statusem `UP`. Bramka zaczęła widzieć wszystkie cztery trasy po ok. minucie (opóźnienie rejestru z sekcji 22). |
| Odczyt hulajnogi przez Eurekę | `POST /api/insurances`, `GET /api/insurances/{id}/details`, to samo dla `/api/jobs` | `201`, a `/details` zwraca `scooter` z danymi z usługi floty. Dla nieistniejącej hulajnogi `404 {"detail":"Scooter not found"}` i rekord nie powstaje. |
| Reguły | Dwukrotne `cancel`. `complete` na zleceniu `pending`. Powtórne `start` i `complete`. | `409` za każdym razem, stan bez zmian. Poprawna sekwencja `start` → `complete` daje `200`. |
| Fan-out | Płatność `200.0`, `POST /api/payments/{id}/pay` | `200 paid`. W obu kolejkach po jednej wiadomości (`messages_ready = 1`). Odbiór przez flotę nie zabiera wiadomości ubezpieczeniom. Po odbiorze w obu usługach: `paid_payments_count: 1`, `total_paid_amount: 200.0` oraz rekord pokrycia ze składką `10.0`. Obie kolejki puste. |
| Odrzucone `pay` | Drugie `pay` i `pay` nieistniejącej płatności | `409` i `404`, żadna z kolejek nie dostała wiadomości. |
| Duplikat | To samo zdarzenie (`event_id`) wysłane dwa razy bezpośrednio do exchange'a | `consumed_messages: 2`, `applied_events: 1`, `duplicate_events: 1`, jeden rekord pokrycia. |
| Ubezpieczenia wyłączone w trakcie `pay` | Zakończenie procesu Insurance Service, `pay`, ponowny start, `consume` | `pay` → `200 paid` (producent działa niezależnie). Wiadomość czekała w kolejce. Po starcie `consume` odebrał zaległości (5 wiadomości: 4 zastosowane, 1 duplikat) i pokrycie dla tej płatności powstało. |

**Testy automatyczne:** `insurance-service` **24 passed**, `maintenance-service` **17 passed**, `scooter-service` **33 passed**, `payment-service` **18 passed**. Testy integracyjne przez bramkę: **19 passed** (11 z LAB4/LAB5 oraz 8 nowych w `tests/integration/test_insurance_maintenance_integration.py`). Powtórzone kilka razy, także w odwrotnej kolejności plików, za każdym razem `19 passed`.

| Nowy test integracyjny | Co wykazuje |
|---|---|
| `test_insurance_created_and_details_read_scooter_through_eureka` | `201` i `/details` z danymi hulajnogi z floty, `x-gateway: lab4` |
| `test_insurance_for_missing_scooter_returns_404_and_stores_nothing` | `404` z floty, polisa nie powstaje |
| `test_insurance_cancel_rule_and_validation` | `cancel` raz `200`, drugi raz `409`, duplikat `409`, `422` dla ujemnej składki |
| `test_job_state_machine_through_gateway` | pełna maszyna stanów, `409` przy złej kolejności, stan bez zmian po odrzuceniu |
| `test_job_for_missing_scooter_returns_404_and_missing_job_404` | `404` dla nieistniejącej hulajnogi i zlecenia, `422` dla błędnych danych |
| `test_pay_fans_out_to_both_queues_and_each_consumer_applies_it` | jedna publikacja, dwie kolejki, niezależny odbiór, składka 5% (stawka polisy) |
| `test_insurance_consumer_is_idempotent` | duplikat `event_id` zastosowany raz |
| `test_rejected_pay_publishes_to_neither_queue` | `409`/`404` nie publikują do żadnej kolejki |

## Ograniczenia (usługi 3 i 4)

- **Dane tylko w pamięci procesu.** Restart Insurance Service kasuje polisy, rekordy pokrycia i zbiór `processed_events`. Zdarzenia już odebrane i potwierdzone (ACK) są wtedy bezpowrotnie utracone dla tej usługi — broker trzyma tylko te, których jeszcze nie odebrano. Restart Maintenance Service kasuje zlecenia.
- **Kolejka powstaje dopiero przy pierwszym starcie konsumenta.** Płatności opłacone, zanim Insurance Service choć raz wystartował, nie trafią do jego kolejki (exchange rozsyła tylko do związanych kolejek). Dlatego usługi konsumujące uruchamia się przed Payment Service.
- **Starsze testy zostawiają zdarzenia w kolejce ubezpieczeń.** `test_async_integration.py` konsumuje tylko kolejkę floty, a każde `pay` trafia też do kolejki ubezpieczeń (po serii testów było tam 4 zaległe wiadomości). Nowe testy opróżniają obie kolejki na starcie.
- **Konsumpcja jest ręczna** (`POST .../consume`), jak w usłudze floty, więc pokrycie powstaje dopiero po wywołaniu endpointu.
- **Serwis nie zmienia statusu hulajnogi.** Maintenance Service tylko potwierdza, że hulajnoga istnieje. Status `maintenance` w usłudze floty nadal nie ma operacji, która do niego prowadzi, więc hulajnogę w serwisie można wypożyczyć.
- **Polisa jest sprawdzana dopiero przy odbiorze zdarzenia.** Jeśli polisa powstanie po przetworzeniu płatności, pokrycie nie powstaje wstecz (zdarzenie jest już potwierdzone i zapamiętane jako przetworzone). Usługa floty nie sprawdza ubezpieczenia przy wypożyczeniu, a `payments_covered` w rekordzie pokrycia zawsze ma wartość `1`, bo rekord powstaje raz na płatność.
- **Pozostałe ograniczenia** (opóźnienie rejestru, brak DLQ, brak uwierzytelniania, brak publisher confirms) są takie same jak w sekcjach 17, 22 i 31.

---

# LAB6 — konteneryzacja systemu (Docker / Docker Compose)

Sekcje 1–34 opisują LAB1–LAB5. W LAB6 **kod usług, reguły biznesowe i kontrakty API pozostają bez zmian**. Dochodzą pliki `Dockerfile` i `.dockerignore` dla każdego komponentu oraz jeden `compose.yaml`, który zastępuje ręczne uruchamianie ośmiu procesów w osobnych terminalach. Zmienione zostały tylko testy integracyjne (sekcja 36) i skrypty uruchomieniowe (w lab6 nie ma skryptów `start-lab5.ps1`, bo wszystko uruchamia Compose).

## 35. Autorzy i kompletność systemu z LAB1–LAB6

**Podział usług (wymaganie: min. dwie różne mikrousługi na osobę):**

| Usługa | Autor | Obiekty domenowe i właściciel danych | Dane |
|---|---|---|---|
| Scooter Rental Service (usługa 1) | Oscar Borowiec (131409) | Hulajnoga (`id`, `name`, `model`, `status`), statystyki płatności hulajnogi, identyfikatory przetworzonych zdarzeń | SQLite na wolumenie, cache w Redis |
| Payment Service (usługa 2) | Oscar Borowiec (131409) | Płatność (`id`, `scooter_id`, `amount`, `status`) | pamięć procesu |
| Insurance Service (usługa 3) | Bartłomiej Bogdan (131407) | Polisa (`id`, `scooter_id`, `rate_percent`, `status`), rekord pokrycia (tworzony ze zdarzenia `PaymentCompleted`) | pamięć procesu |
| Maintenance Service (usługa 4) | Bartłomiej Bogdan (131407) | Zlecenie serwisowe (`id`, `scooter_id`, `description`, `status`) | pamięć procesu |

- **Skonteneryzowane komponenty (8 kontenerów):** `eureka`, `redis`, `rabbitmq`, `scooter-service`, `payment-service`, `insurance-service`, `maintenance-service`, `api-gateway`.
- **Dodane pliki:** `compose.yaml`, `Dockerfile` i `.dockerignore` w `scooter-service/`, `payment-service/`, `insurance-service/`, `maintenance-service/`, `gateway/` i `eureka-server/`, oraz `tests/integration/rabbit_api.py`. Dodatkowo opcjonalny podgląd w przeglądarce `frontend/` (`py lab6\frontend\server.py`).
- **Zmienione względem LAB5:** testy integracyjne (zamiast `pika` na `127.0.0.1:5672` korzystają z API zarządzania RabbitMQ, bo port AMQP nie jest już opublikowany na hoście), prefiks kluczy w testach jednostkowych usługi floty (`lab6:131409:...`) oraz `Dockerfile` serwera Eureka (JRE Alpine, użytkownik nieuprzywilejowany).
- **Wkład autorów w LAB6:** *do uzupełnienia przez autorów (kto przygotował `Dockerfile`, `compose.yaml`, testy i opisy scenariuszy).*

## 36. Architektura kontenerowa, sieć i wolumeny

| Usługa w `compose.yaml` | Obraz / `Dockerfile` | Port wewnętrzny | Port na hoście (`ports`) | Zmienne środowiskowe, zależności i wolumeny |
|---|---|---|---|---|
| `eureka` | `./eureka-server` (Maven → JRE Alpine) | `8761` | `127.0.0.1:8761:8761` | `healthcheck`: `wget` na `/` |
| `redis` | `redis:7-alpine` | `6379` (`expose`) | brak | `healthcheck`: `redis-cli ping` |
| `rabbitmq` | `rabbitmq:3.13-management-alpine` | `5672` (`expose`), `15672` | `127.0.0.1:15672:15672` (tylko panel) | `RABBITMQ_DEFAULT_USER/PASS=guest`; `healthcheck`: `rabbitmq-diagnostics -q check_port_connectivity` |
| `scooter-service` | `./scooter-service` (`python:3.12-slim`) | `8101` (`expose`) | brak | `INSTANCE_HOST=INSTANCE_IP=scooter-service`, `EUREKA_SERVER_URL=http://eureka:8761`, `RABBITMQ_URL=amqp://guest:guest@rabbitmq:5672/%2F`, `REDIS_URL=redis://redis:6379/0`, `DATABASE_URL=sqlite:////data/app.db`, `CACHE_PREFIX=lab6:131409:scooter-service`; wolumen `scooter_data:/data`; `depends_on`: eureka, redis, rabbitmq (`service_healthy`) |
| `insurance-service` | `./insurance-service` | `8103` (`expose`) | brak | `INSTANCE_HOST=INSTANCE_IP=insurance-service`, Eureka, RabbitMQ; `depends_on`: eureka, rabbitmq |
| `payment-service` | `./payment-service` | `8102` (`expose`) | brak | `INSTANCE_HOST=INSTANCE_IP=payment-service`, Eureka, RabbitMQ; `depends_on`: eureka, rabbitmq, **scooter-service i insurance-service** (kolejki konsumentów powstają przy ich starcie) |
| `maintenance-service` | `./maintenance-service` | `8104` (`expose`) | brak | `INSTANCE_HOST=INSTANCE_IP=maintenance-service`, Eureka; `depends_on`: eureka |
| `api-gateway` | `./gateway` (Maven → JRE Alpine) | `8080` | `127.0.0.1:8080:8080` | `SERVER_ADDRESS=0.0.0.0`, `GATEWAY_PORT=8080`, `GATEWAY_EUREKA_URL=http://eureka:8761/eureka/`; `depends_on`: eureka i wszystkie 4 usługi (`service_healthy`) |

Wolumen nazwany: `scooter_data` (jedyna usługa z SQLite). Pozostałe trzy usługi trzymają dane w pamięci procesu (LAB3–LAB5), więc wolumenu nie potrzebują.

```mermaid
flowchart TB
    Client["Klient na hoście (curl / pytest / przeglądarka)"] -->|"127.0.0.1:8080"| GW

    subgraph DockerNet["Sieć wewnętrzna Docker Compose"]
        GW["api-gateway :8080"]
        EU["eureka :8761"]
        S1["scooter-service :8101<br/>(expose only)"]
        S2["payment-service :8102<br/>(expose only)"]
        S3["insurance-service :8103<br/>(expose only)"]
        S4["maintenance-service :8104<br/>(expose only)"]
        RD[("redis :6379<br/>(expose only)")]
        RMQ[["rabbitmq :5672 (expose) / :15672"]]

        GW -->|"lb://SCOOTER-SERVICE"| S1
        GW -->|"lb://PAYMENT-SERVICE"| S2
        GW -->|"lb://INSURANCE-SERVICE"| S3
        GW -->|"lb://MAINTENANCE-SERVICE"| S4
        S2 -->|"HTTP (Eureka)"| S1
        S3 -->|"HTTP (Eureka)"| S1
        S4 -->|"HTTP (Eureka)"| S1
        S2 -->|"AMQP publish"| RMQ
        RMQ -->|"AMQP consume + ACK"| S1
        RMQ -->|"AMQP consume + ACK"| S3
        S1 -->|"GET / SET / DEL"| RD
        S1 -.->|"rejestracja"| EU
        S2 -.->|"rejestracja"| EU
        S3 -.->|"rejestracja"| EU
        S4 -.->|"rejestracja"| EU
        GW -.->|"fetch-registry"| EU
    end

    VOL[("Nazwany wolumen<br/>scooter_data (/data/app.db)")]
    S1 -->|"SQLAlchemy"| VOL
    Client -.->|"127.0.0.1:8761 / :15672 (panele)"| EU
```

**`127.0.0.1` na hoście a nazwy DNS w sieci Compose.** W LAB1–LAB5 wszystkie procesy dzieliły interfejs pętli zwrotnej hosta. W kontenerze `127.0.0.1` oznacza sam kontener, więc `http://127.0.0.1:8101` wywołane z `payment-service` kończy się `Connection refused` (sprawdzone, sekcja 38). Dlatego adresy to nazwy usług z `compose.yaml` (`eureka`, `redis`, `rabbitmq`), a `INSTANCE_HOST` i `INSTANCE_IP` każdej usługi to jej własna nazwa. Eureka zwraca ją innym kontenerom jako adres, pod którym mają się łączyć.

**`0.0.0.0` w kontenerze, `127.0.0.1:8080` na hoście.** Uvicorn startuje z `--host 0.0.0.0`, a bramka z `SERVER_ADDRESS=0.0.0.0`, bo inaczej nie przyjęłyby połączeń z wirtualnej sieci Dockera. Na hoście port bramki jest publikowany tylko na pętli zwrotnej (`127.0.0.1:8080:8080`), więc nie jest widoczny z sieci zewnętrznej.

**`expose` zamiast `ports`.** Porty usług, Redisa i AMQP są dostępne wyłącznie w sieci Compose. Z hosta jedyną drogą do usług jest bramka, która zachowuje trasy i nagłówki z LAB4. Publikowane są dodatkowo panele diagnostyczne Eureki (`8761`) i RabbitMQ (`15672`).

**Trwałość.** `DATABASE_URL=sqlite:////data/app.db` wskazuje katalog zamontowany z wolumenu `scooter_data`. W `Dockerfile` usługi floty katalog `/data` jest tworzony i oddawany użytkownikowi `appuser` przed przełączeniem na tego użytkownika, dzięki czemu nowy wolumen dziedziczy uprawnienia i SQLite może zapisywać `app.db` (sprawdzone: `/data` należy do `appuser`).

**Obrazy.** Usługi Pythona: `python:3.12-slim`, zależności instalowane w osobnej warstwie przed skopiowaniem kodu (cache warstw), proces jako `appuser`. Bramka i Eureka: budowanie wieloetapowe (etap `maven:3.9.11-eclipse-temurin-21` kompiluje jar, obraz końcowy `eclipse-temurin:21-jre-alpine` zawiera tylko JRE i jar, bez Mavena, JDK i pamięci podręcznej `~/.m2`), proces jako użytkownik `app`. Rozmiary zbudowanych obrazów: bramka 404 MB, Eureka 401 MB, usługi Pythona 261–302 MB. Każdy `.dockerignore` wyklucza m.in. `.venv`, `target`, `*.db` i testy, żeby lokalne artefakty Windows nie trafiały do obrazu Linuksa.

**Kolejność startu.** `depends_on` z `condition: service_healthy` zapewnia, że usługi startują dopiero po gotowości Eureki, Redisa i RabbitMQ, a bramka po gotowości wszystkich usług. `Payment Service` czeka dodatkowo na `scooter-service` i `insurance-service`, bo to one tworzą kolejki, do których trafiają jego zdarzenia (kolejka musi istnieć przed publikacją, sekcja 31).

**Wniosek z weryfikacji: `healthcheck` RabbitMQ.** Pierwsza wersja używała `rabbitmq-diagnostics -q ping` (jak w przykładzie z instrukcji). Potwierdza ono tylko, że węzeł Erlanga odpowiada. W logach widać, że usługi wystartowały o 09:21:18, a RabbitMQ otworzył port AMQP dopiero o 09:21:24. Usługi nie powiązały wtedy kolejek z exchange'em (log `RabbitMQ unavailable at startup; queue ... not bound yet`), a zdarzenia z `/pay` były po cichu odrzucane (`{"routed": false}`). Rozwiązaniem jest `rabbitmq-diagnostics -q check_port_connectivity`, które sprawdza, że listener AMQP naprawdę przyjmuje połączenia. Po zmianie usługi startują po otwarciu portu (09:23:59 kontra 09:23:56), w logach nie ma ostrzeżeń, a oba powiązania istnieją od razu po starcie.

## 37. Instrukcja zbudowania, uruchomienia, przetestowania i zatrzymania

Wymagania: Docker Desktop (`docker version`), wolne porty `8080`, `8761` i `15672` (zatrzymaj procesy i kontenery z LAB3–LAB5).

```powershell
cd lab6
docker compose up --build -d      # budowanie obrazów i start całego systemu
docker compose ps                 # wszystkie kontenery mają mieć status (healthy)
docker compose logs --tail=30 scooter-service   # logi wybranej usługi
```

**Po starcie odczekaj ok. 1–1,5 minuty.** Bramka i klienci Eureki w usługach odświeżają lokalną kopię rejestru co ok. 30 s (sekcja 22), więc tuż po `up` bramka lub wywołanie usługa→usługa może zwrócić `503`. Podczas weryfikacji wywołania Payment/Insurance/Maintenance → flota zaczęły działać po 62–87 s od startu.

```powershell
curl.exe -i http://127.0.0.1:8080/api/scooters      # przez bramkę (X-Gateway: lab4)
# panele: Eureka http://127.0.0.1:8761/   RabbitMQ http://127.0.0.1:15672/ (guest / guest)
```

**Testy.** Jednostkowe nie wymagają sieci (w każdej usłudze: `python -m venv .venv`, `.\.venv\Scripts\python.exe -m pip install -r requirements.txt`, `.\.venv\Scripts\python.exe -m pytest tests -q`). Integracyjne działają na hoście przeciw bramce kontenerów:

```powershell
python -m venv tests\.venv; .\tests\.venv\Scripts\python.exe -m pip install -r tests\requirements.txt   # pierwszy raz
.\tests\.venv\Scripts\python.exe -m pytest tests\integration -q       # 19 passed
```

Opcjonalny podgląd w przeglądarce: `py lab6\frontend\server.py`, adres `http://127.0.0.1:8090`.

**Zatrzymanie.** `docker compose down` zatrzymuje i usuwa kontenery, **zachowując wolumen z bazą**. `docker compose down -v` usuwa także wolumen (pełny reset danych, w tym bazy SQLite).

## 38. Wyniki weryfikacji i eksperymentów kontenerowych

Wykonano 2026-11-19: Windows 11, Docker Engine 29.5.3, Docker Compose 5.1.4. **Uwaga:** na tym samym komputerze działał wtedy system z lab5 zajmujący porty `8080`, `8761`, `15672` i `8101`–`8104`, dlatego do prób użyto tymczasowego pliku nadpisującego wyłącznie porty hosta (bramka `8180`, Eureka `8861`, panel RabbitMQ `15772`). Wewnętrzna konfiguracja i `compose.yaml` w repozytorium są niezmienione (`127.0.0.1:8080:8080`).

| Scenariusz | Wykonane działanie | Oczekiwany rezultat | Rzeczywisty wynik i obserwacja | Wniosek techniczny |
|---|---|---|---|---|
| **1. Start i rejestracja** | `docker compose up --build -d`, `docker compose ps`, `GET /eureka/apps` | 8 kontenerów `healthy`, usługi `UP` pod nazwami z sieci Compose | Start kontenerów 27–36 s (obrazy zbudowane wcześniej w ok. 1 min). Wszystkie `healthy`. Eureka: `SCOOTER-SERVICE` (`hostName=ipAddr=scooter-service`, port 8101), `PAYMENT-SERVICE` (8102), `INSURANCE-SERVICE` (8103), `MAINTENANCE-SERVICE` (8104), wszystkie `UP` | Rejestracja po nazwach DNS zamiast `localhost` działa. Wywołania usługa→usługa zaczęły działać po 62–87 s (odświeżanie kopii rejestru) |
| **2. Izolacja sieciowa** | `curl -i /api/scooters` przez bramkę, `docker port` dla każdego kontenera, wywołania z kontenera `payment-service` | Bramka `200` z `X-Gateway`, porty usług nieopublikowane | Bramka: `200 OK`, `X-Gateway: lab4`. `docker port`: opublikowane tylko `api-gateway` (8080), `eureka` (8761), `rabbitmq` (15672). Usługi i Redis: „brak opublikowanych portów”. Z kontenera `payment-service`: `GET http://scooter-service:8101/health` → `200`, a `GET http://127.0.0.1:8101` → `Connection refused` | Usługi są dostępne tylko w sieci Compose, a `127.0.0.1` w kontenerze to on sam. **Bezpośrednia próba `curl http://127.0.0.1:8101/...` z hosta nie była rozstrzygająca, bo port 8101 zajmował wtedy proces z lab5**; dowodem izolacji jest brak mapowania w `docker port` |
| **3. Przepływ synchroniczny i cache (LAB1–LAB4)** | Zapis, odczyt, `rent`, błędne dane, płatność/polisa/zlecenie przez bramkę | Kody i nagłówki jak w LAB1–LAB4 | `POST /api/scooters` `201`; `GET` `X-Cache: MISS` → `HIT`; `rent` `200`, powtórny `rent` `409`; `id: 0` `422`; brak hulajnogi `404`. `POST /api/payments` `201`, `/details` `200` z danymi hulajnogi; płatność dla nieistniejącej hulajnogi `404`. Polisa i zlecenie `201`, `/details` `200`, maszyna stanów zlecenia `pending → in_progress → completed`. Wszędzie `X-Gateway: lab4` | Walidacja, reguły, cache w kontenerze `redis` i wywołania usługa→usługa po nazwach z Eureki działają w kontenerach |
| **4. Przepływ asynchroniczny (RabbitMQ)** | `pay`, odbiór zdarzeń przez Scooter i Insurance, duplikat przez API zarządzania | Zdarzenie przetworzone idempotentnie, cache unieważniony | Po `pay` (`200 paid`): kolejki `scooter.payment-events` i `insurance.payment-events` po 1 wiadomości. Odbiór: `applied_events: 1`; `payment-summary` najpierw `MISS` z `paid_payments_count: 1`, potem `HIT`; pokrycie: składka `10.0` (5% z 200). Duplikat tego samego `event_id` (2 publikacje, `routed: true`): `consumed_messages: 2`, `applied_events: 1`, `duplicate_events: 1`. Kolejki puste po odbiorze | Broker w kontenerze, konsumenci idempotentni, cache w kontenerze Redis unieważniany po zapisie. AMQP nie jest opublikowany, więc duplikat wysłano przez API zarządzania (`15672`) |
| **5. Trwałość na wolumenie** | Zapis (`rent` hulajnogi 7001), `docker compose down`, `docker compose up -d`, odczyt | Rekord przetrwa odtworzenie kontenerów | Po `down` brak kontenerów, wolumen `lab6_scooter_data` istnieje. Po `up -d` hulajnoga 7001 nadal `rented`, a pierwszy odczyt `X-Cache: MISS` (nowy, pusty Redis), drugi `HIT`. Statystyki zdarzeń (`paid_payments_count: 2`, `280.0`) też przetrwały. **Płatność z pamięci procesu zniknęła** (`404`). Kontrola: `docker compose down -v` usuwa wolumen, po `up` hulajnoga 7001 → `404`, lista `[]` | Dane w SQLite na nazwanym wolumenie przeżywają `down`/`up`, a cache nie. Dane trzymane w pamięci procesu (Payment, Insurance, Maintenance) nie przeżywają odtworzenia kontenera |
| **6. Restart jednego kontenera** | `docker compose restart scooter-service`, `docker compose logs`, odczyt przez bramkę | Tylko ta usługa wstaje ponownie, obsługa wraca | `docker compose ps`: `scooter-service` „Up Less than a second”, pozostałe 7 kontenerów działa bez przerwy. Logi: `Shutting down` → `Application shutdown complete` → `Started server process` → `Application startup complete`. `GET /api/scooters/7001` → `200` po 3 s od restartu. Eureka: `SCOOTER-SERVICE` `UP`. Payment (nie restartowany) od razu woła flotę: `POST /api/payments` `201`, `/details` `200` | Restart jednej usługi nie wymaga restartu pozostałych. Adres kontenera się nie zmienił, więc lokalne kopie rejestru pozostały poprawne |

**Testy automatyczne.** Jednostkowe (kod lab6): `scooter-service` **33 passed**, `payment-service` **18 passed**, `insurance-service` **24 passed**, `maintenance-service` **17 passed**. Integracyjne przez kontenerową bramkę: **19 passed** (8 z LAB4, 3 z LAB5, 8 dla usług 3 i 4), stan kolejek i duplikat wysyłane przez API zarządzania RabbitMQ.

**Ograniczenia zaobserwowane w kontenerach.**
- Po `up` trzeba odczekać ok. 1–1,5 minuty na odświeżenie rejestru (sekcja 37).
- Trzy usługi trzymają dane w pamięci procesu, więc `down`/`up` ani `restart` ich nie zachowuje.
- Konsumpcja zdarzeń nadal jest ręczna (`POST .../consume`).
- Jeśli RabbitMQ nie jest gotowy w chwili startu usługi, `bind_queue` kończy się tylko ostrzeżeniem w logu, a `consume_available` deklaruje kolejkę bez powiązania z exchange'em. Zabezpiecza to `healthcheck` RabbitMQ z sekcji 36, ale kod nie ponawia powiązania samodzielnie.
- `guest/guest` w RabbitMQ i brak uwierzytelniania usług są akceptowalne tylko przy dostępie z pętli zwrotnej hosta (`127.0.0.1`).

## 39. Wykorzystana dokumentacja techniczna (EK_03) i użycie AI

| Źródło oficjalnej dokumentacji | Rozwiązywany problem | Zastosowana dyrektywa | Sposób weryfikacji |
|---|---|---|---|
| [Control startup and shutdown order in Compose](https://docs.docker.com/compose/how-tos/startup-order/) | Usługi nie mogą startować przed gotowością Eureki, Redisa i RabbitMQ | `healthcheck` + `depends_on: condition: service_healthy` | Kolejność startu w `docker inspect`; wykryto zbyt słaby `healthcheck` RabbitMQ (`ping`), po zmianie na `check_port_connectivity` brak ostrzeżeń w logach, powiązania kolejek istnieją od startu (sekcja 36) |
| [Compose file reference — services, networks, volumes](https://docs.docker.com/reference/compose-file/) oraz [Networking in Compose](https://docs.docker.com/compose/how-tos/networking/) | Izolacja portów, komunikacja po nazwach, trwały wolumen | `expose` zamiast `ports`, DNS po nazwach usług, `INSTANCE_HOST`/`INSTANCE_IP`, `volumes: scooter_data:/data` | Scenariusze 2 i 5 (sekcja 38): `docker port`, wywołania po nazwach z kontenera, rekord po `down`/`up` oraz po `down -v` |
| [Dockerfile reference](https://docs.docker.com/reference/dockerfile/) oraz [Multi-stage builds](https://docs.docker.com/build/building/multi-stage/) | Powtarzalne obrazy, cache warstw, mały obraz JVM | warstwa `requirements.txt` przed kodem, `USER`, `--host 0.0.0.0`, etap `build` (Maven) i obraz końcowy (JRE Alpine) | Budowanie obrazów, użytkownik `appuser`/`app` w `docker exec`, uprawnienia `/data` |

**Zakres wykorzystania narzędzi AI i sposób samodzielnej weryfikacji:** *do uzupełnienia przez autorów.*

## 40. Podsumowanie architektury projektu semestralnego (LAB1–LAB6)

**Rozliczenie usług:** Oscar Borowiec: Scooter Rental Service i Payment Service. Bartłomiej Bogdan: Insurance Service i Maintenance Service (tabela w sekcji 35).

**Spójność i sprzężenie.** Każda usługa ma jedną odpowiedzialność i **własne dane**: żadna nie czyta cudzej bazy, a flota jest jedynym właścicielem stanu hulajnóg. Usługi 2–4 trzymają tylko `scooter_id` i pytają flotę przez `GET /scooters/{id}`. Współdzielone są wyłącznie cienkie adaptery techniczne (`eureka.py`, `messaging.py`), a modele domenowe i ORM nie są wspólne, więc nie powstaje ukryte sprzężenie wynikające z nadmiernego DRY. Antywzorca monolitu rozproszonego unikamy tym, że usługi można wdrażać niezależnie (każda ma własny `Dockerfile`). Uczciwe zastrzeżenie: tworzenie płatności, polisy i zlecenia wymaga synchronicznej odpowiedzi floty (przy jej awarii `503`), a nie wszystkie usługi mają trwałą bazę.

**Komunikacja.** Synchroniczna: klient → bramka (`lb://NAZWA`, `StripPrefix`) → usługa, oraz usługa → flota przez Eurekę (`do_service`, timeout 3 s, mapowanie `404/502/503`). Asynchroniczna: Payment publikuje `PaymentCompleted` do exchange'a `pawoom.events` (typ `topic`), a dwóch niezależnych konsumentów (flota, ubezpieczenia) odbiera go z własnych kolejek, idempotentnie po `event_id`. To najprostsza choreografia Sagi bez orkiestratora.

**Ewolucja kontraktu i wdrożenie.** Zmiany kontraktu wprowadza się wstecznie kompatybilnie (nowe pola opcjonalne, konsument ignoruje nieznane pola). Zmianę niekompatybilną można wystawić równolegle w bramce jako `/api/v2/...` obok `/api/...`. Bramka pozwala też na wzorzec *Strangler Fig*: trasę `/api/scooters/**` można stopniowo przełączyć z dotychczasowej implementacji na nową usługę w jednej linii konfiguracji. Proponowany potok CI/CD: (1) testy jednostkowe z atrapami, (2) `docker compose build`, (3) `docker compose up -d` i `pytest tests/integration` przez bramkę. Na Kubernetes: usługi → `Deployment` + `Service`, `expose` → `ClusterIP`, port bramki → `Ingress`, zmienne → `ConfigMap`/`Secret`, wolumen → `PersistentVolumeClaim`, `healthcheck` → `livenessProbe`/`readinessProbe`.


---

# LAB7 — zmiany po konsultacji z prowadzącym

Po obronie LAB6 ustaliliśmy z prowadzącym rozszerzenie domeny: identyfikację hulajnóg numerem seryjnym i kategorią, cenę liczoną z liczby dni i kategorii, katalog polis od zewnętrznego ubezpieczyciela, ubezpieczenie z danymi osoby i kaucją zwracaną po sprawdzeniu hulajnogi, okresowy serwis oraz GUI z perspektywy klienta, uruchamiane razem z systemem.

## 41. Autorzy i zakres zmian

| Usługa | Autor | Zmiana w LAB7 |
|---|---|---|
| Scooter Rental Service | Oscar Borowiec (131409) | numer seryjny (unikalny), kategoria S/A/B/C, status `inspection` po zwrocie, licznik wypożyczeń do serwisu, zdarzenie `ScooterReturned` |
| Payment Service | Oscar Borowiec (131409) | okres wypożyczenia w dniach, kwota = dni × stawka kategorii, `GET /payments/pricing` |
| Insurance Service | Bartłomiej Bogdan (131407) | ubezpieczenie **wypożyczenia** (płatności) z danymi osoby i kaucją; warunki z Policy Service |
| Maintenance Service | Bartłomiej Bogdan (131407) | przegląd po zwrocie tworzony ze zdarzenia, wynik `ok`/`damaged`, automatyczny serwis, zdarzenie `InspectionCompleted` |
| **Policy Service (nowa)** | Bartłomiej Bogdan (131407) | katalog polis fikcyjnego ubezpieczyciela „ZGON – Zintegrowana Gwarancja Ochrony Niefortunnej”: warunki, stawka, kaucje dla kategorii, wycena |
| wspólne (`messaging.py`, compose, GUI) | obaj autorzy | konsument zdarzeń w tle, kolejka martwych wiadomości, frontend w kontenerze |

## 42. Model domeny i reguły biznesowe

**Hulajnoga.** `serial_number` (wzorzec `^[A-Z0-9-]{4,32}$`, UNIQUE w SQLite) i `category` (`S`, `A`, `B`, `C`, CHECK w SQLite). Cykl życia:

```
available --rent--> rented --return--> inspection --przegląd ok--------------------> available
                                                   \--uszkodzona albo N wypożyczeń--> maintenance --koniec serwisu--> available (licznik = 0)
```

Serwis okresowy: po zwrocie licznik `rentals_since_service` rośnie o 1. Jeśli po przeglądzie licznik osiągnął `SERVICE_INTERVAL_RENTALS` (w compose `3`), hulajnoga idzie do serwisu, nawet gdy jest sprawna. Hulajnogi w statusie `inspection` ani `maintenance` nie da się wypożyczyć ani opłacić (409).

**Cena.** `pricing.py` w Payment Service: S 120 zł, A 90 zł, B 60 zł, C 40 zł za dzień; okres 1–30 dni. Klient podaje tylko `rental_days`, a płatność przechowuje kopię kategorii i stawki z chwili utworzenia.

**Ubezpieczenie i kaucja.** Ubezpieczenie dotyczy jednej płatności (wypożyczenia). Przy zawarciu Insurance pobiera z Payment Service płatność i hulajnogę, a z Policy Service wycenę: składka = kwota × stawka polisy, kaucja zależy od kategorii hulajnogi. Kopia warunków zostaje w ubezpieczeniu.

```
awaiting_payment --PaymentCompleted--> held --InspectionCompleted ok------> returned
       \                                     \--InspectionCompleted damaged--> retained
        \--cancel (tylko przed płatnością)--> cancelled
```

**Opis usterki.** Gdy przegląd kończy się wynikiem `damaged`, obsługa wpisuje, co jest nie tak (`damage_description`, 3–500 znaków; bez opisu 422). Opis zostaje na zleceniu przeglądu, trafia do opisu automatycznego zlecenia naprawy („Naprawa po przeglądzie #N: …”) i w zdarzeniu `InspectionCompleted` do Insurance, gdzie uzasadnia zatrzymanie kaucji (klient widzi go w GUI).

## 43. Kontrakt API (nowe i zmienione endpointy, ścieżki przez bramkę)

| Endpoint | Usługa | Opis | Kody |
|---|---|---|---|
| `POST /api/scooters` `{id, serial_number, name, model, category}` | Scooter | nowa hulajnoga | 201, 409 (id lub numer seryjny zajęty), 422 |
| `GET /api/scooters?status=&category=` | Scooter | lista z filtrami (widok klienta: dostępne) | 200, 422 |
| `GET /api/scooters/by-serial/{serial}` | Scooter | identyfikacja po numerze seryjnym | 200, 404 |
| `POST /api/scooters/{id}/return` | Scooter | `rented → inspection` + `ScooterReturned` | 200, 404, 409, 503 (broker, zmiana wycofana) |
| `POST /api/scooters/{id}/inspection-result` `{result}` | Scooter | wołane przez Maintenance | 200, 404, 409, 422 |
| `POST /api/scooters/{id}/service-complete` | Scooter | wołane przez Maintenance | 200, 404, 409 |
| `POST /api/payments` `{id, scooter_id, rental_days}` | Payment | wycena wypożyczenia | 201, 404, 409 (hulajnoga niedostępna), 422, 502, 503 |
| `GET /api/payments/pricing` | Payment | cennik | 200 |
| `GET /api/policies?category=&active=` | Policy | katalog polis | 200, 422 |
| `GET /api/policies/{id}/quote?category=&amount=` | Policy | składka i kaucja | 200, 404, 409 (kategoria nieobjęta, polisa wycofana), 422 |
| `POST /api/policies`, `POST /api/policies/{id}/deactivate` | Policy | dodanie i wycofanie polisy | 201/200, 409, 422 |
| `POST /api/insurances` `{id, payment_id, policy_id, insured{first_name, last_name, email, phone}}` | Insurance | ubezpieczenie z kaucją | 201, 404, 409 (płatność opłacona, już ubezpieczona, polisa nie obejmuje kategorii), 422, 502, 503 |
| `GET /api/insurances?scooter_id=&payment_id=&deposit_status=` | Insurance | lista z filtrami | 200 |
| `POST /api/insurances/{id}/cancel` | Insurance | tylko przed płatnością | 200, 404, 409 |
| `POST /api/jobs` `{id, scooter_id, description, type: service/repair}` | Maintenance | ręczne zlecenie (przeglądu nie można) | 201, 404, 409, 422 |
| `POST /api/jobs/{id}/complete` `{result, damage_description}` | Maintenance | przegląd wymaga `ok`/`damaged`; przy `damaged` obsługa musi opisać usterkę (3–500 znaków), przy `ok` opisu nie podaje się | 200, 404, 409, 422, 503 |
| `GET /api/jobs?type=&status=&scooter_id=` | Maintenance | lista dla panelu obsługi | 200, 422 |

`GET /api/coverage` i rekordy pokrycia z LAB5 usunięto: składka jest polem ubezpieczenia. Endpointy `/consume` zostały do diagnostyki (patrz sekcja 45). Bramka ma limit odpowiedzi 10 s, bo zawarcie ubezpieczenia to dwa kolejne wywołania po 3 s.

## 44. Zdarzenia i przepływ wypożyczenia

| Zdarzenie | Routing key | Producent | Konsument (kolejka) | Skutek |
|---|---|---|---|---|
| `PaymentCompleted` (+ `rental_days`, `category`) | `payment.completed` | Payment | Scooter (`scooter.payment-events`), Insurance (`insurance.payment-events`) | statystyki płatności; kaucja `held` |
| `ScooterReturned` | `scooter.returned` | Scooter | Maintenance (`maintenance.scooter-events`) | zlecenie przeglądu |
| `InspectionCompleted` (+ `damage_description`) | `maintenance.inspection.completed` | Maintenance | Insurance (`insurance.inspection-events`) | kaucja `returned` / `retained`; opis usterki zapisany przy ubezpieczeniu jako uzasadnienie zatrzymania kaucji |

```mermaid
sequenceDiagram
    actor K as Klient (frontend)
    participant P as Payment
    participant I as Insurance
    participant PO as Policy
    participant S as Scooter
    participant M as Maintenance
    participant R as RabbitMQ
    K->>P: POST /payments {scooter_id, rental_days}
    P->>S: GET /scooters/{id} (kategoria, status)
    K->>I: POST /insurances {payment_id, policy_id, insured}
    I->>P: GET /payments/{id}/details
    I->>PO: GET /policies/{id}/quote
    K->>P: POST /payments/{id}/pay
    P-)R: PaymentCompleted
    R-)I: kaucja held
    K->>S: POST /scooters/{id}/rent
    K->>S: POST /scooters/{id}/return
    S-)R: ScooterReturned
    R-)M: zlecenie przeglądu
    Note over M: obsługa: start, complete {result, damage_description}
    M->>S: POST /scooters/{id}/inspection-result
    M-)R: InspectionCompleted
    R-)I: kaucja returned / retained
```

Kolejność startu w `compose.yaml` (konsument przed producentem): `policy → insurance → maintenance → scooter → payment → api-gateway → frontend`.

## 45. Konsument w tle i kolejka martwych wiadomości

W LAB5–LAB6 zdarzenia odbierało się ręcznie (`POST …/consume`). W LAB7 każdy konsument ma wątek w tle (`RabbitEventBroker.start_consumer` w `messaging.py`): własne połączenie, `basic_qos(prefetch_count=10)`, `basic_consume`, ACK po przetworzeniu. Przełącznik `EVENT_CONSUMER=background|manual` (domyślnie `background`).

- **Błędna treść** (brak pola, zły typ, niepoprawny JSON, nieznana hulajnoga): `basic_nack(requeue=False)`. Kolejki mają argument `x-dead-letter-exchange: pawoom.dead-letter`, więc wiadomość trafia do kolejki `pawoom.dead-letter`. Usuwa to problem „zatrutej wiadomości” z LAB6, która wracała na początek kolejki i blokowała resztę.
- **Błąd chwilowy** (np. wyjątek po stronie usługi): `basic_nack(requeue=True)` i sekunda przerwy.
- **Brak RabbitMQ przy starcie albo zerwane połączenie**: ponowna próba co 5 s, razem z ponownym `queue_bind`. Usuwa ograniczenie z sekcji 38 („kod nie ponawia powiązania samodzielnie”).
- Stan Insurance, Maintenance i Payment jest chroniony blokadą połączoną z transakcją SQLite (`Database.transaction()` w `storage.py`, sekcja 48.5), bo zapisują go równocześnie żądania HTTP i wątki konsumentów.
- Kolejność kroków przy zakończeniu przeglądu jest odporna na ponowienia: wynik do floty, publikacja `InspectionCompleted`, zapis `completed`. Każdy wykonany krok jest zapisany na zleceniu, więc ponowienie po 503 nie wysyła wyniku do floty drugi raz.

## 46. Uruchomienie, testy i wyniki

```powershell
cd lab7
docker compose up --build -d      # 10 kontenerów, wszystkie (healthy)
docker compose ps
# po ok. 1–1,5 min (rejestr Eureki): aplikacja http://127.0.0.1:8090
```

W przeglądarce: **Klient** (wybór hulajnogi → dni → polisa → dane → „Zapłać i jedź” → „Zwróć hulajnogę” → status kaucji i, przy zatrzymaniu, opis usterki), **Obsługa** (przeglądy „Sprawna”/„Uszkodzona” z polem „Co jest nie tak?”, serwis, flota z licznikiem do serwisu, kaucje, katalog polis), **Panel techniczny** (ręczne `/consume`, dowolne zapytanie API, testy negatywne). Jak w LAB6, w każdym widoku górny pasek pokazuje plakietki stanu (bramka, usługi w Eurece, kolejki RabbitMQ z liczbą konsumentów i DLQ), a na dole strony jest „Wynik ostatniej akcji” i „Log zapytań” (z X-Cache i X-Gateway; opcjonalnie także odświeżanie w tle). Hulajnogi dodaje się w widoku Obsługa.

**Testy jednostkowe** (bez sieci; atrapy Eureki i `InMemoryEventBroker`), w każdej usłudze `python -m pytest tests -q`:

| Usługa | Wynik |
|---|---|
| scooter-service | 70 passed (w tym rezerwacja, wygasanie, start wypożyczenia po PaymentCompleted, zwrot po terminie, migracja starej bazy, flota startowa) |
| payment-service | 45 passed (w tym kaucja w płatności, anulowanie, DepositSettled, trwałość) |
| policy-service | 24 passed |
| insurance-service | 59 passed (w tym `settlement.py`, DepositSettled, rollback przy awarii brokera, trwałość kaucji) |
| maintenance-service | 54 passed (w tym wycena naprawy, dni spóźnienia, trwałość zleceń) |

**Testy integracyjne** przez bramkę kontenerów (`python -m pytest tests/integration -q`): **19 passed** (2026-11-30). Obejmują pełny przepływ klienta, uszkodzoną hulajnogę i serwis, serwis okresowy, DLQ, duplikat `InspectionCompleted`, a z sekcji 48: rezerwację (drugi klient 409), płatność za całość, anulowanie przed zapłatą, rozliczenie szkody ponad kaucję (ZGON 450 zł, płatność `closed`), częściowy zwrot kaucji, pełny zwrot oraz role (8 endpointów → 403 bez klucza, przepływ klienta działa bez klucza). Testy czekają na skutek zdarzeń, bo konsumpcja działa w tle. Zaraz po `docker compose restart` usług pierwszy przebieg może mieć błędy, dopóki usługi nie odświeżą rejestru Eureki i nie połączą się z RabbitMQ (ok. 30–60 s).

**Testy negatywne w GUI:** 30 z 30 zgodnych z oczekiwanym kodem (2026-11-30), w tym nowe: druga rezerwacja → 409, płatność bez ubezpieczenia → 409, uszkodzona bez wyceny → 422 i cztery testy ról → 403.

**Trwałość (ręcznie, 2026-11-30):** `docker compose restart payment-service insurance-service maintenance-service policy-service` → po restarcie wszystkie rekordy na miejscu (15 płatności, 12 ubezpieczeń, 14 zleceń, 3 polisy). Przy tej próbie wyszedł błąd bramki: kontenery dostały po restarcie inne adresy IP, a resolver Netty trzymał stary adres z DNS Dockera przez 600 s (500 `Connection refused`). Poprawka: `DnsRefreshConfig` (resolver JVM) i `networkaddress.cache.ttl=5` w `GatewayApplication`; po niej bramka trafia pod nowy adres po ok. 3 s.

**Uwaga z weryfikacji.** Po nagłym zamknięciu Docker Desktop kontener RabbitMQ nie wystartował (`Error when reading /var/lib/rabbitmq/.erlang.cookie: eacces` w logu). Pomogło `docker compose rm -sfv rabbitmq` i `docker compose up -d`, czyli nowy kontener z nowym anonimowym wolumenem; dane floty na `scooter_data` zostają.

**Zatrzymanie:** `docker compose down` (baza floty zostaje), `docker compose down -v` (pełny reset).

## 47. Ograniczenia LAB7

Stan po zmianach z sekcji 48 (pierwsza wersja tej listy dotyczyła LAB7 sprzed tych zmian):

- ~~Dane Insurance, Payment, Maintenance i Policy w pamięci procesu~~ → SQLite na wolumenach (48.5).
- ~~Brak rezerwacji hulajnogi między wyceną a `rent`~~ → rezerwacja przy tworzeniu płatności, wypożyczenie startuje samo po `PaymentCompleted` (48.3).
- ~~Brak kompensacji przy błędzie w środku sekwencji~~ → frontend anuluje ubezpieczenie i płatność, co zwalnia rezerwację; bez tego rezerwacja i tak wygasa po 15 minutach (48.3).
- Publikacja „przed commitem” (zwrot hulajnogi, opłacenie płatności, rozliczenie kaucji) to nie jest Transactional Outbox: awaria między publikacją a zapisem może dać zdarzenie bez zmiany stanu. Konsumenci są idempotentni, więc ponowienie nie dubluje skutku.
- Wyjątkowo rzadki przypadek: `PaymentCompleted` dociera po wygaśnięciu rezerwacji, a hulajnogę zdążył zarezerwować ktoś inny. Flota zapisuje to jako `conflict` w logu i nie wydaje hulajnogi; zwrot pieniędzy w takim przypadku nie jest zautomatyzowany.
- Klucz obsługi to jeden wspólny klucz pokazowy w `compose.yaml`, a nie konta pracowników (OAuth2/JWT). `guest/guest` w RabbitMQ jest akceptowalne tylko przy dostępie z pętli zwrotnej hosta. Dane osobowe nie są szyfrowane.
- Wypłata ubezpieczyciela (`insurer_payout`) jest tylko wyliczana i zapisywana w rozliczeniu; Policy Service nie przyjmuje zgłoszeń szkód.
- Historia „Moje wypożyczenia” w GUI jest zapisywana w przeglądarce (`localStorage`), bo system nie ma kont klientów.

## 48. Sens biznesowy: pieniądze, szkody, rezerwacja, terminy, trwałość i role

Po pierwszej wersji LAB7 przepływ działał technicznie, ale w kilku miejscach tylko „na papierze”: płatność pobierała samą kwotę wypożyczenia (składki i kaucji nikt nie pobierał), „kaucja zwrócona” była tylko statusem, limit polisy nie był nigdzie używany, a klient tracił całą kaucję niezależnie od wielkości szkody. Poniższe zmiany zamykają te luki.

### 48.1 Pieniądze przechodzą przez cały łańcuch (Insurance, Payment)

1. Przy zawarciu ubezpieczenia Insurance dopisuje składkę i kaucję do płatności: `POST /payments/{id}/insurance {insurance_id, premium, deposit}` (HTTP przez Eurekę). Payment liczy `total_amount = amount + premium + deposit` i przyjmuje **jedno** ubezpieczenie na płatność, więc rozstrzyga wyścig dwóch równoległych ubezpieczeń.
2. `POST /payments/{id}/pay` pobiera całość i wymaga ubezpieczenia z kaucją (bez niego 409 `Rental requires an insurance with a deposit`).
3. Po przeglądzie Insurance publikuje **`DepositSettled`** (`insurance.deposit.settled`). Payment odbiera je w tle (kolejka `payment.deposit-events`) i zamyka płatność: `paid → closed`, z polami `deposit_deducted`, `deposit_refund`, `amount_due` i `settled_at`.
4. Anulowanie przed zapłatą: najpierw `POST /insurances/{id}/cancel` (zdejmuje kaucję z płatności, `DELETE /payments/{id}/insurance/{insurance_id}`), potem `POST /payments/{id}/cancel` (zwalnia rezerwację hulajnogi).

```
Payment:  pending --pay--> paid --DepositSettled--> closed
          pending --cancel--> cancelled        pending --pay po czasie rezerwacji--> expired
```

### 48.2 Szkoda i polisa (Maintenance, Insurance, Policy)

Przy wyniku `damaged` serwisant oprócz opisu usterki **wycenia naprawę** (`repair_cost`, 0–50 000 zł; bez wyceny 422). Koszt jedzie w `InspectionCompleted` razem z `payment_id` i dniami spóźnienia. Insurance rozlicza kaucję czystą funkcją `settlement.py`:

| Pozycja | Wzór |
|---|---|
| udział własny klienta (z kaucji) | `min(koszt naprawy, kaucja)` |
| wypłata ZGON | `min(koszt − udział własny, limit polisy)` |
| szkoda ponad limit (do dopłaty) | `koszt − udział własny − wypłata ZGON` |
| opłata za przetrzymanie | `dni spóźnienia × 1,5 × stawka dzienna` |
| potrącenie z kaucji / zwrot / dopłata | potrącenie = `min(udział + ponad limit + przetrzymanie, kaucja)`, zwrot = kaucja − potrącenie, dopłata = reszta |

Przykład (Komfort, kategoria A: kaucja 200 zł, limit 5000 zł; naprawa 650 zł, 1 dzień spóźnienia): udział własny 200, ZGON 450, przetrzymanie 135 → zwrot 0, dopłata 135. Polisy naprawdę się teraz różnią: Premium ma niską kaucję (mniejsze ryzyko klienta) i wysoki limit, Podstawowa odwrotnie. Wycena polisy (`/quote`) zwraca też `max_coverage_pln`, a Insurance kopiuje go do umowy.

Status kaucji po rozliczeniu: `returned` (cała), `partially_returned` (część), `retained` (nic nie wraca).

### 48.3 Rezerwacja i saga wypożyczenia (Scooter, Payment)

- `POST /payments` rezerwuje hulajnogę we flocie: `POST /scooters/{id}/reserve {payment_id, minutes}` (`available → reserved`). Druga płatność za tę samą hulajnogę dostaje **409 od razu**, a nie dopiero po zapłacie. Ponowienie tej samej płatności jest idempotentne.
- Rezerwacja wygasa po `RESERVATION_MINUTES` (15). Wygaśnięcie jest sprawdzane przy odczycie, bez osobnego zadania w tle; kopia w Redis z wygasłą rezerwacją jest pomijana. `pay` po terminie zmienia płatność na `expired` (409).
- Wypożyczenie startuje **samo** po `PaymentCompleted`: konsument floty zmienia `reserved → rented` w tej samej transakcji co statystyki płatności. Klient nie woła już `/rent` (zostało jako ręczne wydanie przez obsługę). To choreografia sagi: każda usługa reaguje na zdarzenie poprzedniej.

```
available --reserve--> reserved --PaymentCompleted--> rented --return--> inspection --> available / maintenance
    ^------ release / wygaśnięcie ------+
```

### 48.4 Termin zwrotu (Scooter → Maintenance → Insurance)

Przy starcie wypożyczenia flota zapisuje `rented_at` i `rental_due_at = start + rental_days × doba` (`RENTAL_DAY_SECONDS`, domyślnie 86 400; na pokazie np. `60`, wtedy doba trwa minutę). Zwrot liczy `late_days` (każda rozpoczęta doba po terminie) i wysyła je w `ScooterReturned` razem z `payment_id`. Maintenance przenosi je na zlecenie przeglądu (obsługa widzi „zwrot po terminie: N dni”) i dalej do `InspectionCompleted`. Dzięki temu Insurance dostaje komplet danych w jednym zdarzeniu i nie zależy od kolejności dostarczenia dwóch różnych zdarzeń. GUI klienta pokazuje „zwrot do …” i ostrzeżenie po terminie.

### 48.5 Trwałość danych (Payment, Insurance, Maintenance, Policy)

Wspólny moduł `storage.py` (biblioteka standardowa `sqlite3`, bez nowych zależności): `Table` zachowuje się jak słownik `{id: model Pydantic}` i każdy zapis od razu utrwala, `KeySet` przechowuje przetworzone `event_id`. `Database.transaction()` to blokada i transakcja naraz, więc wątki HTTP i konsumentów widzą spójny stan, a wyjątek wycofuje cały blok. Logika usług prawie się nie zmieniła (zamiast `dict` dostaje `Table`). W `compose.yaml` każda usługa ma wolumen (`payment_data`, `insurance_data`, `maintenance_data`, `policy_data`) i `DATABASE_PATH`. Bez tej zmiennej baza jest w pamięci (testy).

Flota: istniejąca baza z poprzedniej wersji jest migrowana przy starcie (`upgrade_schema`: nowe kolumny i status `reserved` w CHECK, dane i klucz obcy statystyk zostają). `SEED_DEMO_FLEET=true` dodaje 5 hulajnóg startowych, gdy tabela jest pusta.

### 48.6 Role: klient a obsługa (API Gateway)

`StaffAccessFilter` (GlobalFilter w bramce) wymaga nagłówka `X-Staff-Key` równego `STAFF_API_KEY` dla:

- akcji obsługi: `POST /api/jobs/**`, `POST /api/scooters`, `POST /api/scooters/*/rent`, `POST /api/policies/**`, `POST /api/**/consume`;
- endpointów wewnętrznych: `reserve`, `release`, `inspection-result`, `service-complete`, `POST/DELETE /api/payments/*/insurance…`;
- `GET /api/insurances` (lista z danymi osobowymi wszystkich klientów).

Bez klucza bramka zwraca **403** i nie przekazuje żądania. Wcześniej klient mógł sam zawołać `POST /jobs/{id}/complete {"result":"ok"}` i odzyskać kaucję za rozbitą hulajnogę. Usługi wołają się nawzajem przez Eurekę bezpośrednio, więc filtr ich nie blokuje. Klucz porównywany jest w stałym czasie (`MessageDigest.isEqual`). GUI: widok Klient nie wysyła klucza, widok Obsługa ma pole z kluczem (sessionStorage), a log zapytań oznacza zapytania z kluczem jako „+klucz”.

### 48.7 Nowe i zmienione endpointy i zdarzenia

| Endpoint / zdarzenie | Usługa | Kody / uwagi |
|---|---|---|
| `POST /scooters/{id}/reserve` `{payment_id, minutes}` | Scooter (woła Payment) | 200, 404, 409 (zajęta / zarezerwowana przez innego), 422 |
| `POST /scooters/{id}/release` `{payment_id}` | Scooter (woła Payment) | 200, 404, 409 |
| `POST /payments` | Payment | jak wcześniej + rezerwacja; 409 z opisem floty |
| `POST /payments/{id}/insurance`, `DELETE /payments/{id}/insurance/{insurance_id}` | Payment (woła Insurance) | 200, 404, 409, 422 |
| `POST /payments/{id}/pay` | Payment | 409: brak ubezpieczenia, rezerwacja wygasła, już opłacona |
| `POST /payments/{id}/cancel` | Payment | 200, 404, 409 (najpierw anuluj ubezpieczenie) |
| `GET /payments?scooter_id=` | Payment | filtr |
| `POST /jobs/{id}/complete` `{result, damage_description, repair_cost}` | Maintenance | 422 bez wyceny przy `damaged` albo z wyceną przy `ok` |
| `ScooterReturned` + `payment_id`, `rented_at`, `due_at`, `returned_at`, `late_days` | Scooter → Maintenance | Tolerant Reader: pola opcjonalne |
| `InspectionCompleted` + `payment_id`, `repair_cost`, `late_days` | Maintenance → Insurance | brak `repair_cost` przy `damaged` (stary producent) = cała kaucja |
| `PaymentCompleted` + `insurance_id`, `premium`, `deposit`, `total_amount` | Payment → Scooter, Insurance | flota startuje wypożyczenie |
| **`DepositSettled`** `{insurance_id, payment_id, deposit, deposit_deducted, deposit_refund, amount_due, settlement}` | Insurance → Payment (`payment.deposit-events`) | publikacja przed zapisem; błąd brokera = rollback i ponowienie |

```mermaid
sequenceDiagram
    actor K as Klient
    participant P as Payment
    participant S as Scooter
    participant I as Insurance
    participant PO as Policy
    participant M as Maintenance
    actor O as Obsługa
    K->>P: POST /payments {scooter_id, rental_days}
    P->>S: POST /scooters/{id}/reserve
    K->>I: POST /insurances {payment_id, policy_id, insured}
    I->>P: GET /payments/{id}/details
    I->>PO: GET /policies/{id}/quote (składka, kaucja, limit)
    I->>P: POST /payments/{id}/insurance (składka + kaucja)
    K->>P: POST /payments/{id}/pay (całość)
    P-)S: PaymentCompleted → reserved → rented, termin zwrotu
    P-)I: PaymentCompleted → kaucja held
    K->>S: POST /scooters/{id}/return
    S-)M: ScooterReturned (payment_id, late_days) → przegląd
    O->>M: complete {damaged, opis, repair_cost} (X-Staff-Key)
    M->>S: POST /scooters/{id}/inspection-result
    M-)I: InspectionCompleted (repair_cost, late_days)
    Note over I: settlement.py: udział własny, ZGON do limitu, przetrzymanie
    I-)P: DepositSettled → płatność closed, zwrot kaucji
```
