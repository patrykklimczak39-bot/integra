# =============================================================================
# KONFIGURACJA INTEGRATORA
# Wypełnij swoje dane przed uruchomieniem
# =============================================================================

SHOPER = {
    "shop_url": "https://TWOJ-SKLEP.shoper.pl",  # URL sklepu bez trailing slash
    "client_id": "TWOJ_CLIENT_ID",               # Z panelu Shoper → API
    "client_secret": "TWOJ_CLIENT_SECRET",       # Z panelu Shoper → API
}

ALLEGRO = {
    "client_id": "TWOJ_ALLEGRO_CLIENT_ID",       # Z apps.developer.allegro.pl
    "client_secret": "TWOJ_ALLEGRO_CLIENT_SECRET",
    "redirect_uri": "http://localhost:8888/callback",
    "sandbox": False,                             # True = tryb testowy (sandbox)
}

# Interwały synchronizacji (w sekundach)
SYNC_INTERVALS = {
    "stock":    300,   # stany magazynowe co 5 minut
    "prices":   600,   # ceny co 10 minut
    "products": 3600,  # produkty co godzinę
    "orders":   120,   # zamówienia co 2 minuty
}

# Ścieżka do bazy danych SQLite
DATABASE_PATH = "data/integrator.db"

# Logi
LOG_LEVEL = "INFO"   # DEBUG / INFO / WARNING / ERROR
LOG_FILE  = "logs/integrator.log"
