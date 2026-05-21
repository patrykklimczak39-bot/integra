# Shoper ↔ Allegro Integrator

Mini-integrator wzorowany na BaseLinkerze. Napisany w Pythonie, łatwy do rozbudowy
o kolejne marketplace'y (Erlim, eBay, Amazon, itd.).

---

## Struktura projektu

```
shoper-integrator/
├── main.py                   # Punkt wejścia, CLI, scheduler
├── requirements.txt
├── config/
│   └── settings.py           # ← TUTAJ WPISUJESZ SWOJE DANE
├── core/
│   ├── database.py           # SQLite – tokeny, mapowania, logi
│   └── sync.py               # Silnik synchronizacji
├── marketplaces/
│   ├── shoper.py             # Klient Shoper REST API
│   └── allegro.py            # Klient Allegro REST API
├── data/
│   └── integrator.db         # Baza SQLite (tworzona automatycznie)
└── logs/
    └── integrator.log        # Logi (tworzone automatycznie)
```

---

## Instalacja

### Wymagania
- Python 3.11+
- Pip

### Kroki

```bash
# 1. Zainstaluj zależności (tylko requests)
pip install -r requirements.txt

# 2. Wypełnij dane w config/settings.py
#    - URL sklepu Shoper
#    - Client ID i Secret z panelu Shoper → API
#    - Client ID i Secret z apps.developer.allegro.pl

# 3. Pierwsza autoryzacja Allegro (wymagane raz – otworzysz link w przeglądarce)
python main.py --auth
```

---

## Konfiguracja

### Shoper API
1. Zaloguj się do panelu admina Shopera
2. Idź do: Ustawienia → Aplikacje → API
3. Skopiuj `Client ID` i `Client Secret`
4. Wklej do `config/settings.py`

### Allegro API
1. Wejdź na https://apps.developer.allegro.pl
2. Utwórz nową aplikację:
   - Typ: **Aplikacja na serwerze**
   - Redirect URI: `http://localhost:8888/callback`
3. Skopiuj `Client ID` i `Client Secret`
4. Wklej do `config/settings.py`
5. Ustaw `"sandbox": True` dla testów, `False` dla produkcji

---

## Użycie

```bash
# Jednorazowa pełna synchronizacja
python main.py --sync-all

# Tylko stany magazynowe
python main.py --sync-stock

# Tylko zamówienia
python main.py --sync-orders

# Tylko eksport produktów (pierwsze uruchomienie)
python main.py --sync-products

# Eksport max 10 produktów (testowanie)
python main.py --sync-products --limit 10

# Status ostatnich synchronizacji
python main.py --status

# Tryb ciągły (daemon) – uruchamia sync automatycznie wg harmonogramu
python main.py --daemon
```

### Tryb daemon – interwały (edytuj w settings.py)

| Operacja        | Domyślnie |
|----------------|-----------|
| Stany magazynowe | co 5 min |
| Ceny            | co 10 min |
| Zamówienia      | co 2 min  |
| Produkty        | co 1 godz |

---

## Pierwsze uruchomienie – kolejność kroków

1. **Wypełnij `config/settings.py`**
2. **Autoryzuj Allegro**: `python main.py --auth`
3. **Testowo wyeksportuj kilka produktów**: `python main.py --sync-products --limit 5`
4. **Sprawdź status**: `python main.py --status`
5. **Sprawdź oferty na Allegro** – będą jako drafty (trzeba uzupełnić kategorie)
6. **Uruchom daemon**: `python main.py --daemon`

---

## Mapowanie kategorii Shoper → Allegro

To jedyne miejsce które **musisz uzupełnić ręcznie** przed pierwszą synchronizacją produktów.
Kategorie Allegro mają swoje ID – znajdziesz je przez API lub na stronie Allegro.

Edytuj metodę `product_to_allegro_offer()` w `marketplaces/shoper.py`:

```python
# Przykładowe mapowanie kategorii
CATEGORY_MAP = {
    "5":  "257530",   # Shoper: Elektronika → Allegro: RTV i AGD
    "12": "165",      # Shoper: Odzież     → Allegro: Moda
    # itd.
}
category_id = CATEGORY_MAP.get(str(product.get("category_id", "")))
offer["category"]["id"] = category_id
```

---

## Jak dodać nowy marketplace (np. Erlim, eBay)

1. Stwórz plik `marketplaces/erlim.py` (wzoruj się na `allegro.py`)
2. Dodaj konfigurację w `config/settings.py`
3. W `core/sync.py` dodaj nową metodę `sync_products_erlim()` itd.
4. W `main.py` dodaj nowy argument CLI

Baza danych obsługuje wiele marketplace'ów od razu – kolumna `marketplace`
w tabelach `product_mapping`, `orders`, `sync_log` przechowuje nazwę platformy.

---

## Uruchomienie jako usługa systemowa (Linux)

```ini
# /etc/systemd/system/shoper-integrator.service
[Unit]
Description=Shoper Allegro Integrator
After=network.target

[Service]
Type=simple
User=www-data
WorkingDirectory=/opt/shoper-integrator
ExecStart=/usr/bin/python3 main.py --daemon
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl enable shoper-integrator
sudo systemctl start shoper-integrator
sudo journalctl -u shoper-integrator -f
```

---

## Baza danych – podgląd

```bash
sqlite3 data/integrator.db

# Zmapowane produkty:
SELECT * FROM product_mapping LIMIT 20;

# Historia synchronizacji:
SELECT sync_type, status, items_ok, items_err,
       datetime(started_at,'unixepoch','localtime') as czas
FROM sync_log ORDER BY started_at DESC LIMIT 10;

# Zamówienia:
SELECT marketplace, external_order_id, status,
       datetime(created_at,'unixepoch','localtime') as czas
FROM orders ORDER BY created_at DESC LIMIT 10;
```
