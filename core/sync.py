"""
Silnik synchronizacji
Łączy Shoper ↔ Allegro (i kolejne marketplace'y w przyszłości)

Operacje:
  sync_products()  – eksport produktów z Shoper → Allegro
  sync_stock()     – aktualizacja stanów magazynowych
  sync_orders()    – import zamówień z Allegro → Shoper
"""

import json
import logging
import time
from datetime import datetime, timezone

from marketplaces.shoper import ShoperClient
from marketplaces.allegro import AllegroClient
from core import database as db

logger = logging.getLogger(__name__)

MARKETPLACE = "allegro"


class SyncEngine:
    def __init__(self):
        self.shoper = ShoperClient()
        self.allegro = AllegroClient()

    # ── PRODUKTY ──────────────────────────────────────────────────────────────

    def sync_products(self, limit: int = None):
        """
        Eksportuje produkty ze Shopera na Allegro.
        - Nowe produkty: tworzy oferty (jako draft)
        - Istniejące: pomija (aktualizacja przez sync_stock/sync_prices)
        """
        log_id = db.log_sync_start("products", MARKETPLACE)
        ok = err = 0

        logger.info("▶ Synchronizacja produktów Shoper → Allegro")
        count = 0

        try:
            for product in self.shoper.get_products():
                if limit and count >= limit:
                    break
                count += 1

                product_id = str(product["product_id"])

                # Sprawdź czy już zmapowany
                existing = db.get_mapping(product_id, MARKETPLACE)
                if existing:
                    logger.debug("Produkt %s już zmapowany → pomijam", product_id)
                    continue

                try:
                    offer_data = self.shoper.product_to_allegro_offer(product)

                    # UWAGA: category.id musi być wypełniony przed publikacją!
                    # Poniżej zostawiamy jako draft jeśli brak kategorii
                    if not offer_data["category"]["id"]:
                        logger.warning(
                            "Produkt %s: brak mapowania kategorii – tworzę jako draft",
                            product_id
                        )

                    result = self.allegro.create_offer(offer_data)
                    offer_id = result.get("id")

                    if offer_id:
                        db.upsert_mapping(
                            shoper_id=product_id,
                            marketplace=MARKETPLACE,
                            external_id=offer_id,
                            external_sku=product.get("code", ""),
                        )
                        logger.info("✓ Produkt %s → oferta Allegro %s", product_id, offer_id)
                        ok += 1
                    else:
                        logger.error("✗ Produkt %s: brak offer_id w odpowiedzi", product_id)
                        err += 1

                except Exception as e:
                    logger.error("✗ Produkt %s: %s", product_id, str(e))
                    db.upsert_mapping(product_id, MARKETPLACE, "error", status="error")
                    err += 1

                time.sleep(0.5)  # rate limiting – Allegro ma limity wywołań

        except Exception as e:
            logger.exception("Krytyczny błąd sync_products: %s", e)
            db.log_sync_finish(log_id, "error", ok, err, str(e))
            return

        status = "ok" if err == 0 else ("partial" if ok > 0 else "error")
        db.log_sync_finish(log_id, status, ok, err)
        logger.info("✓ sync_products: %d OK, %d błędów", ok, err)

    # ── STANY MAGAZYNOWE ──────────────────────────────────────────────────────

    def sync_stock(self):
        """
        Synchronizuje stany magazynowe:
        Shoper (źródło prawdy) → Allegro
        """
        log_id = db.log_sync_start("stock", MARKETPLACE)
        ok = err = 0

        logger.info("▶ Synchronizacja stanów: Shoper → Allegro")
        mappings = db.get_all_mappings(MARKETPLACE)

        if not mappings:
            logger.info("Brak zmapowanych produktów – pomijam sync stanów")
            db.log_sync_finish(log_id, "ok", 0, 0, "brak mapowań")
            return

        for mapping in mappings:
            shoper_id = mapping["shoper_id"]
            offer_id  = mapping["external_id"]

            try:
                # Pobierz stan z Shopera
                stocks = self.shoper.get_product_stocks(shoper_id)
                if not stocks:
                    continue

                # Sumuj stany wszystkich wariantów
                total_stock = sum(
                    int(s.get("stock", 0)) for s in stocks
                    if s.get("stock") is not None
                )

                # Aktualizuj na Allegro
                self.allegro.update_offer_stock(offer_id, total_stock)
                logger.debug("Stan: shoper#%s → allegro#%s = %d szt.",
                             shoper_id, offer_id, total_stock)
                ok += 1

            except Exception as e:
                logger.error("✗ Stan shoper#%s: %s", shoper_id, str(e))
                err += 1

            time.sleep(0.2)

        status = "ok" if err == 0 else ("partial" if ok > 0 else "error")
        db.log_sync_finish(log_id, status, ok, err)
        logger.info("✓ sync_stock: %d OK, %d błędów", ok, err)

    # ── ZAMÓWIENIA ────────────────────────────────────────────────────────────

    def sync_orders(self, hours_back: int = 24):
        """
        Pobiera nowe zamówienia z Allegro i importuje je do Shopera.
        hours_back: ile godzin wstecz szukać zamówień
        """
        log_id = db.log_sync_start("orders", MARKETPLACE)
        ok = err = 0

        logger.info("▶ Synchronizacja zamówień: Allegro → Shoper")

        # Timestamp od kiedy szukamy
        from_ts = datetime.fromtimestamp(
            time.time() - hours_back * 3600, tz=timezone.utc
        ).strftime("%Y-%m-%dT%H:%M:%SZ")

        try:
            for order in self.allegro.get_new_orders(from_timestamp=from_ts):
                order_id = order.get("id")
                if not order_id:
                    continue

                # Sprawdź czy już przetwarzaliśmy
                is_new = db.save_order(
                    marketplace=MARKETPLACE,
                    external_order_id=order_id,
                    raw_json=json.dumps(order, ensure_ascii=False),
                )
                if not is_new:
                    continue

                logger.info("Nowe zamówienie Allegro: %s", order_id)

                try:
                    # Pobierz pełne szczegóły zamówienia
                    full_order = self.allegro.get_order_details(order_id)

                    # Konwertuj na format Shoper
                    shoper_order = self.allegro.order_to_shoper(full_order, self.shoper)

                    # Uzupełnij product_id przez mapowanie
                    self._resolve_products_in_order(shoper_order)

                    # Wyślij do Shopera
                    result = self.shoper.create_order(shoper_order)
                    shoper_order_id = str(result.get("order_id", ""))

                    # Zapisz wynik
                    pending = db.get_pending_orders(MARKETPLACE)
                    for po in pending:
                        if po["external_order_id"] == order_id:
                            db.mark_order_imported(po["id"], shoper_order_id)
                            break

                    logger.info("✓ Zamówienie Allegro %s → Shoper %s",
                                order_id, shoper_order_id)
                    ok += 1

                except Exception as e:
                    logger.error("✗ Zamówienie %s: %s", order_id, str(e))
                    pending = db.get_pending_orders(MARKETPLACE)
                    for po in pending:
                        if po["external_order_id"] == order_id:
                            db.mark_order_error(po["id"], str(e))
                            break
                    err += 1

                time.sleep(0.5)

        except Exception as e:
            logger.exception("Krytyczny błąd sync_orders: %s", e)
            db.log_sync_finish(log_id, "error", ok, err, str(e))
            return

        status = "ok" if err == 0 else ("partial" if ok > 0 else "error")
        db.log_sync_finish(log_id, status, ok, err)
        logger.info("✓ sync_orders: %d OK, %d błędów", ok, err)

    def _resolve_products_in_order(self, shoper_order: dict):
        """
        Uzupełnia product_id w zamówieniu na podstawie mapowania offer_id → shoper_id.
        """
        mappings = db.get_all_mappings(MARKETPLACE)
        offer_to_shoper = {m["external_id"]: m["shoper_id"] for m in mappings}

        for item in shoper_order.get("products", []):
            allegro_offer_id = item.pop("allegro_offer_id", None)
            if allegro_offer_id and allegro_offer_id in offer_to_shoper:
                item["product_id"] = offer_to_shoper[allegro_offer_id]
            else:
                logger.warning(
                    "Brak mapowania dla oferty Allegro %s", allegro_offer_id
                )

    # ── CENY ──────────────────────────────────────────────────────────────────

    def sync_prices(self):
        """
        Synchronizuje ceny: Shoper → Allegro.
        """
        log_id = db.log_sync_start("prices", MARKETPLACE)
        ok = err = 0

        logger.info("▶ Synchronizacja cen: Shoper → Allegro")
        mappings = db.get_all_mappings(MARKETPLACE)

        for mapping in mappings:
            shoper_id = mapping["shoper_id"]
            offer_id  = mapping["external_id"]

            try:
                product = self.shoper.get_product(shoper_id)
                price = float(product.get("price", 0))

                self.allegro.update_offer_price(offer_id, price)
                logger.debug("Cena: shoper#%s → allegro#%s = %.2f PLN",
                             shoper_id, offer_id, price)
                ok += 1

            except Exception as e:
                logger.error("✗ Cena shoper#%s: %s", shoper_id, str(e))
                err += 1

            time.sleep(0.3)

        status = "ok" if err == 0 else ("partial" if ok > 0 else "error")
        db.log_sync_finish(log_id, status, ok, err)
        logger.info("✓ sync_prices: %d OK, %d błędów", ok, err)
