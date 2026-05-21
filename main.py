#!/usr/bin/env python3
"""
Shoper ↔ Allegro Integrator
============================
Użycie:
  python main.py --auth          # Pierwsza autoryzacja Allegro (wymagane raz)
  python main.py --sync-all      # Jednorazowa synchronizacja wszystkiego
  python main.py --sync-stock    # Jednorazowa sync stanów
  python main.py --sync-orders   # Jednorazowa sync zamówień
  python main.py --sync-products # Jednorazowy eksport produktów
  python main.py --daemon        # Tryb ciągły (harmonogram automatyczny)
  python main.py --status        # Status ostatnich synchronizacji
"""

import sys
import time
import logging
import argparse
from pathlib import Path

# ── Konfiguracja logowania ────────────────────────────────────────────────────
from config.settings import LOG_LEVEL, LOG_FILE

Path("logs").mkdir(exist_ok=True)
Path("data").mkdir(exist_ok=True)

logging.basicConfig(
    level=getattr(logging, LOG_LEVEL, logging.INFO),
    format="%(asctime)s [%(levelname)-8s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(LOG_FILE, encoding="utf-8"),
    ],
)
logger = logging.getLogger("main")

# ── Importy po konfiguracji logowania ─────────────────────────────────────────
from core.database import init_db, get_connection
from core.sync import SyncEngine
from config.settings import SYNC_INTERVALS


def cmd_auth():
    """Pierwsza autoryzacja Allegro."""
    from marketplaces.allegro import AllegroClient
    client = AllegroClient()
    client.authorize_device_flow()


def cmd_sync_all(engine: SyncEngine):
    logger.info("═══ Pełna synchronizacja ═══")
    engine.sync_products()
    engine.sync_stock()
    engine.sync_prices()
    engine.sync_orders()


def cmd_status():
    """Wyświetla status ostatnich synchronizacji."""
    conn = get_connection()
    rows = conn.execute("""
        SELECT sync_type, marketplace, status, items_ok, items_err,
               datetime(started_at, 'unixepoch', 'localtime') as started,
               datetime(finished_at, 'unixepoch', 'localtime') as finished
        FROM sync_log
        ORDER BY started_at DESC
        LIMIT 20
    """).fetchall()
    conn.close()

    if not rows:
        print("Brak historii synchronizacji.")
        return

    print(f"\n{'Typ':<12} {'Marketplace':<12} {'Status':<10} {'OK':>5} {'Błąd':>5}  {'Start':<20}")
    print("─" * 75)
    for r in rows:
        status_icon = {"ok": "✓", "error": "✗", "partial": "⚠", "running": "⟳"}.get(r["status"], "?")
        print(f"{r['sync_type']:<12} {r['marketplace']:<12} {status_icon} {r['status']:<8} "
              f"{r['items_ok']:>5} {r['items_err']:>5}  {r['started']}")
    print()


def cmd_daemon(engine: SyncEngine):
    """
    Tryb daemon – ciągła praca według harmonogramu.
    Każdy typ synca ma własny interwał z settings.py
    """
    import threading

    logger.info("═══ Tryb daemon – start ═══")
    logger.info("Interwały: stany=%ds, ceny=%ds, produkty=%ds, zamówienia=%ds",
                SYNC_INTERVALS["stock"], SYNC_INTERVALS["prices"],
                SYNC_INTERVALS["products"], SYNC_INTERVALS["orders"])

    last_run = {
        "stock":    0,
        "prices":   0,
        "products": 0,
        "orders":   0,
    }

    # Zamki żeby nie puszczać dwóch sync jednocześnie
    locks = {k: threading.Lock() for k in last_run}

    def run_with_lock(name: str, fn):
        if not locks[name].acquire(blocking=False):
            logger.warning("⚠ %s już w toku – pomijam", name)
            return
        try:
            fn()
        except Exception as e:
            logger.exception("Błąd w %s: %s", name, e)
        finally:
            locks[name].release()
            last_run[name] = time.time()

    print("\nIntegrator uruchomiony. Ctrl+C aby zatrzymać.\n")

    try:
        while True:
            now = time.time()

            if now - last_run["orders"] >= SYNC_INTERVALS["orders"]:
                t = threading.Thread(
                    target=run_with_lock, args=("orders", engine.sync_orders), daemon=True
                )
                t.start()

            if now - last_run["stock"] >= SYNC_INTERVALS["stock"]:
                t = threading.Thread(
                    target=run_with_lock, args=("stock", engine.sync_stock), daemon=True
                )
                t.start()

            if now - last_run["prices"] >= SYNC_INTERVALS["prices"]:
                t = threading.Thread(
                    target=run_with_lock, args=("prices", engine.sync_prices), daemon=True
                )
                t.start()

            if now - last_run["products"] >= SYNC_INTERVALS["products"]:
                t = threading.Thread(
                    target=run_with_lock, args=("products", engine.sync_products), daemon=True
                )
                t.start()

            time.sleep(10)

    except KeyboardInterrupt:
        logger.info("Zatrzymano przez użytkownika.")
        print("\nIntegrator zatrzymany.")


# ── Punkt wejścia ─────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Shoper ↔ Allegro Integrator",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("--auth",          action="store_true", help="Autoryzacja Allegro (wymagane raz)")
    parser.add_argument("--sync-all",      action="store_true", help="Synchronizuj wszystko jednorazowo")
    parser.add_argument("--sync-stock",    action="store_true", help="Synchronizuj stany magazynowe")
    parser.add_argument("--sync-orders",   action="store_true", help="Synchronizuj zamówienia")
    parser.add_argument("--sync-products", action="store_true", help="Eksportuj produkty do Allegro")
    parser.add_argument("--sync-prices",   action="store_true", help="Synchronizuj ceny")
    parser.add_argument("--daemon",        action="store_true", help="Tryb ciągły (harmonogram)")
    parser.add_argument("--status",        action="store_true", help="Status synchronizacji")
    parser.add_argument("--limit",         type=int, default=None, help="Ogranicz liczbę produktów")

    args = parser.parse_args()

    # Inicjalizacja bazy danych
    init_db()

    if args.auth:
        cmd_auth()
        return

    if args.status:
        cmd_status()
        return

    # Pozostałe komendy wymagają silnika
    engine = SyncEngine()

    if args.sync_all:
        cmd_sync_all(engine)
    elif args.sync_stock:
        engine.sync_stock()
    elif args.sync_orders:
        engine.sync_orders()
    elif args.sync_products:
        engine.sync_products(limit=args.limit)
    elif args.sync_prices:
        engine.sync_prices()
    elif args.daemon:
        cmd_daemon(engine)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
