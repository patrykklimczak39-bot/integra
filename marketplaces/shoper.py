"""
Klient Shoper REST API v2
Dokumentacja: https://developers.shoper.pl/developers/api/getting-started

Obsługuje:
  - autoryzację (OAuth2 client_credentials)
  - automatyczne odświeżanie tokena
  - pobieranie produktów, wariantów, stanów
  - tworzenie zamówień
  - paginację (limit/offset)
"""

import time
import logging
import requests
from typing import Generator
from config.settings import SHOPER
from core.database import save_token, load_token

logger = logging.getLogger(__name__)

MARKETPLACE = "shoper"


class ShoperClient:
    def __init__(self):
        self.base_url = SHOPER["shop_url"].rstrip("/") + "/webapi/rest/v2"
        self.client_id = SHOPER["client_id"]
        self.client_secret = SHOPER["client_secret"]
        self._access_token: str | None = None
        self._token_expires_at: int = 0

    # ── Autoryzacja ───────────────────────────────────────────────────────────

    def _authenticate(self):
        """Pobiera nowy token metodą Basic Auth (client_credentials)."""
        url = f"{self.base_url}/auth"
        resp = requests.post(
            url,
            auth=(self.client_id, self.client_secret),
            json={"grant_type": "client_credentials"},
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
        token = data["access_token"]
        expires_in = data.get("expires_in", 3600)
        expires_at = int(time.time()) + expires_in - 60  # 60s zapasu

        save_token(MARKETPLACE, token, expires_at=expires_at)
        self._access_token = token
        self._token_expires_at = expires_at
        logger.debug("Shoper: nowy token (wygasa za %ds)", expires_in)

    def _ensure_token(self):
        if self._access_token and time.time() < self._token_expires_at:
            return

        cached = load_token(MARKETPLACE)
        if cached and cached["expires_at"] and time.time() < cached["expires_at"]:
            self._access_token = cached["access_token"]
            self._token_expires_at = cached["expires_at"]
            return

        self._authenticate()

    def _headers(self) -> dict:
        self._ensure_token()
        return {
            "Authorization": f"Bearer {self._access_token}",
            "Content-Type": "application/json",
        }

    # ── Pomocnicze ────────────────────────────────────────────────────────────

    def _get(self, endpoint: str, params: dict = None) -> dict:
        url = f"{self.base_url}/{endpoint.lstrip('/')}"
        resp = requests.get(url, headers=self._headers(), params=params, timeout=20)
        if resp.status_code == 401:
            self._authenticate()
            resp = requests.get(url, headers=self._headers(), params=params, timeout=20)
        resp.raise_for_status()
        return resp.json()

    def _post(self, endpoint: str, data: dict) -> dict:
        url = f"{self.base_url}/{endpoint.lstrip('/')}"
        resp = requests.post(url, headers=self._headers(), json=data, timeout=20)
        if resp.status_code == 401:
            self._authenticate()
            resp = requests.post(url, headers=self._headers(), json=data, timeout=20)
        resp.raise_for_status()
        return resp.json()

    def _put(self, endpoint: str, data: dict) -> dict:
        url = f"{self.base_url}/{endpoint.lstrip('/')}"
        resp = requests.put(url, headers=self._headers(), json=data, timeout=20)
        if resp.status_code == 401:
            self._authenticate()
            resp = requests.put(url, headers=self._headers(), json=data, timeout=20)
        resp.raise_for_status()
        return resp.json()

    def _paginate(self, endpoint: str, params: dict = None) -> Generator[dict, None, None]:
        """Generator – iteruje po wszystkich stronach wyników."""
        params = params or {}
        params.setdefault("limit", 50)
        params["page"] = 1
        while True:
            data = self._get(endpoint, params)
            items = data.get("list", [])
            if not items:
                break
            yield from items
            pages = data.get("pages", 1)
            if params["page"] >= pages:
                break
            params["page"] += 1

    # ── Produkty ──────────────────────────────────────────────────────────────

    def get_products(self, active_only: bool = True) -> Generator[dict, None, None]:
        """Zwraca wszystkie produkty ze sklepu (z paginacją)."""
        params = {}
        if active_only:
            params["filters"] = '{"active":{"$eq":1}}'
        yield from self._paginate("products", params)

    def get_product(self, product_id: str) -> dict:
        return self._get(f"products/{product_id}")

    def get_product_stocks(self, product_id: str) -> list[dict]:
        """Zwraca stany magazynowe dla wszystkich wariantów produktu."""
        data = self._get(f"product-stocks", {"filters": f'{{"product.id":{{"$eq":{product_id}}}}}'})
        return data.get("list", [])

    def update_stock(self, stock_id: str, quantity: int) -> dict:
        """Aktualizuje stan magazynowy konkretnego wariantu."""
        return self._put(f"product-stocks/{stock_id}", {"stock": quantity})

    def get_categories(self) -> list[dict]:
        return list(self._paginate("categories"))

    # ── Zamówienia ────────────────────────────────────────────────────────────

    def create_order(self, order_data: dict) -> dict:
        """
        Tworzy zamówienie w Shoperze na podstawie danych z marketplace'u.
        order_data powinien zawierać:
          - customer: {email, firstname, lastname, phone}
          - delivery_address: {firstname, lastname, street, city, postcode, country}
          - products: [{product_id, quantity, price}]
          - payment_method_id, delivery_method_id
          - status_id
        """
        return self._post("orders", order_data)

    def get_order_statuses(self) -> list[dict]:
        return list(self._paginate("order-statuses"))

    def get_delivery_methods(self) -> list[dict]:
        return list(self._paginate("delivery-methods"))

    def get_payment_methods(self) -> list[dict]:
        return list(self._paginate("payment-methods"))

    # ── Produkty → format Allegro ─────────────────────────────────────────────

    def product_to_allegro_offer(self, product: dict) -> dict:
        """
        Konwertuje produkt Shoper na strukturę oferty Allegro.
        To jest punkt wejścia do mapowania – rozszerz wg potrzeb.
        """
        translation = {}
        if product.get("translations"):
            # Shoper trzyma tłumaczenia jako dict {lang_id: {...}}
            first_lang = next(iter(product["translations"].values()), {})
            translation = first_lang

        name = translation.get("name", f"Produkt {product['product_id']}")
        description = translation.get("description", "")
        price = float(product.get("price", 0))

        # Podstawowa struktura oferty Allegro
        offer = {
            "name": name[:75],          # Allegro limit: 75 znaków
            "category": {"id": None},   # ← uzupełnij mapowanie kategorii
            "parameters": [],
            "description": {
                "sections": [{
                    "items": [{
                        "type": "TEXT",
                        "content": description or name
                    }]
                }]
            },
            "sellingMode": {
                "format": "BUY_NOW",
                "price": {
                    "amount": f"{price:.2f}",
                    "currency": "PLN"
                }
            },
            "stock": {
                "available": int(product.get("stock", {}).get("stock", 0))
            },
            "publication": {
                "status": "ACTIVE"
            },
            # Pola dodatkowe do uzupełnienia:
            # "images": [{"url": "..."}],
            # "deliveryInfo": {...},
            # "payments": {...},
        }

        # EAN jeśli dostępny
        ean = product.get("ean") or product.get("code")
        if ean:
            offer["parameters"].append({
                "id": "11323",    # parametr GTIN/EAN w Allegro
                "values": [ean]
            })

        return offer
