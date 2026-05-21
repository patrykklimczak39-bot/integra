"""
Klient Allegro REST API
Dokumentacja: https://developer.allegro.pl

Obsługuje:
  - autoryzację OAuth2 (Device Flow – bez przeglądarki)
  - automatyczne odświeżanie tokena
  - listowanie/tworzenie/aktualizowanie ofert
  - pobieranie zamówień
  - aktualizację stanów magazynowych
"""

import time
import json
import logging
import requests
from typing import Generator
from config.settings import ALLEGRO
from core.database import save_token, load_token

logger = logging.getLogger(__name__)

MARKETPLACE = "allegro"
BASE_URL_PROD    = "https://api.allegro.pl"
BASE_URL_SANDBOX = "https://api.allegro.pl.allegrosandbox.pl"
AUTH_URL_PROD    = "https://allegro.pl/auth/oauth"
AUTH_URL_SANDBOX = "https://allegro.pl.allegrosandbox.pl/auth/oauth"


class AllegroClient:
    def __init__(self):
        sandbox = ALLEGRO.get("sandbox", False)
        self.base_url = BASE_URL_SANDBOX if sandbox else BASE_URL_PROD
        self.auth_url = AUTH_URL_SANDBOX if sandbox else AUTH_URL_PROD
        self.client_id = ALLEGRO["client_id"]
        self.client_secret = ALLEGRO["client_secret"]
        self._access_token: str | None = None
        self._token_expires_at: int = 0

    # ── Autoryzacja (Device Flow) ─────────────────────────────────────────────
    # Device Flow = nie wymaga przeglądarki na serwerze;
    # użytkownik otwiera URL i autoryzuje raz, potem token jest odświeżany.

    def authorize_device_flow(self):
        """
        Pierwsze uruchomienie – autoryzacja przez Device Flow.
        Wywołaj raz: python main.py --auth
        """
        resp = requests.post(
            f"{self.auth_url}/device",
            auth=(self.client_id, self.client_secret),
            data={"client_id": self.client_id},
        )
        resp.raise_for_status()
        data = resp.json()

        print("\n" + "="*60)
        print("AUTORYZACJA ALLEGRO")
        print("="*60)
        print(f"Otwórz w przeglądarce: {data['verification_uri_complete']}")
        print(f"Kod:                   {data['user_code']}")
        print(f"Masz {data['expires_in']} sekund na autoryzację...")
        print("="*60 + "\n")

        device_code = data["device_code"]
        interval = data.get("interval", 5)

        while True:
            time.sleep(interval)
            token_resp = requests.post(
                f"{self.auth_url}/token",
                auth=(self.client_id, self.client_secret),
                data={
                    "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                    "device_code": device_code,
                },
            )
            if token_resp.status_code == 200:
                self._save_token_response(token_resp.json())
                print("✓ Autoryzacja zakończona sukcesem!")
                return
            err = token_resp.json().get("error", "")
            if err == "authorization_pending":
                print("  Czekam na autoryzację...")
                continue
            elif err == "slow_down":
                interval += 5
                continue
            else:
                raise RuntimeError(f"Błąd autoryzacji Allegro: {token_resp.text}")

    def _save_token_response(self, data: dict):
        expires_in = data.get("expires_in", 43200)
        expires_at = int(time.time()) + expires_in - 60
        self._access_token = data["access_token"]
        self._token_expires_at = expires_at
        save_token(
            MARKETPLACE,
            data["access_token"],
            data.get("refresh_token"),
            expires_at,
        )
        logger.debug("Allegro: token zapisany (wygasa za %ds)", expires_in)

    def _refresh_token(self, refresh_token: str):
        resp = requests.post(
            f"{self.auth_url}/token",
            auth=(self.client_id, self.client_secret),
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "redirect_uri": ALLEGRO["redirect_uri"],
            },
        )
        resp.raise_for_status()
        self._save_token_response(resp.json())

    def _ensure_token(self):
        if self._access_token and time.time() < self._token_expires_at:
            return

        cached = load_token(MARKETPLACE)
        if not cached:
            raise RuntimeError(
                "Brak tokena Allegro. Uruchom: python main.py --auth"
            )

        if cached["expires_at"] and time.time() < cached["expires_at"]:
            self._access_token = cached["access_token"]
            self._token_expires_at = cached["expires_at"]
            return

        if cached.get("refresh_token"):
            logger.info("Allegro: odświeżanie tokena...")
            self._refresh_token(cached["refresh_token"])
        else:
            raise RuntimeError(
                "Token Allegro wygasł i brak refresh_token. Uruchom: python main.py --auth"
            )

    def _headers(self, accept_version: str = "application/vnd.allegro.public.v1+json") -> dict:
        self._ensure_token()
        return {
            "Authorization": f"Bearer {self._access_token}",
            "Accept": accept_version,
            "Content-Type": "application/vnd.allegro.public.v1+json",
        }

    # ── Pomocnicze ────────────────────────────────────────────────────────────

    def _get(self, endpoint: str, params: dict = None) -> dict:
        url = f"{self.base_url}/{endpoint.lstrip('/')}"
        resp = requests.get(url, headers=self._headers(), params=params, timeout=20)
        if resp.status_code == 401:
            self._refresh_token(load_token(MARKETPLACE)["refresh_token"])
            resp = requests.get(url, headers=self._headers(), params=params, timeout=20)
        resp.raise_for_status()
        return resp.json()

    def _post(self, endpoint: str, data: dict) -> dict:
        url = f"{self.base_url}/{endpoint.lstrip('/')}"
        resp = requests.post(url, headers=self._headers(), json=data, timeout=30)
        if resp.status_code == 401:
            self._refresh_token(load_token(MARKETPLACE)["refresh_token"])
            resp = requests.post(url, headers=self._headers(), json=data, timeout=30)
        resp.raise_for_status()
        return resp.json()

    def _put(self, endpoint: str, data: dict) -> dict:
        url = f"{self.base_url}/{endpoint.lstrip('/')}"
        resp = requests.put(url, headers=self._headers(), json=data, timeout=30)
        if resp.status_code == 401:
            self._refresh_token(load_token(MARKETPLACE)["refresh_token"])
            resp = requests.put(url, headers=self._headers(), json=data, timeout=30)
        resp.raise_for_status()
        return resp.json()

    def _patch(self, endpoint: str, data: dict) -> dict:
        url = f"{self.base_url}/{endpoint.lstrip('/')}"
        resp = requests.patch(url, headers=self._headers(), json=data, timeout=30)
        resp.raise_for_status()
        return resp.json() if resp.content else {}

    def _paginate(self, endpoint: str, list_key: str,
                  params: dict = None, limit: int = 50) -> Generator[dict, None, None]:
        params = params or {}
        params["limit"] = limit
        params["offset"] = 0
        while True:
            data = self._get(endpoint, params)
            items = data.get(list_key, [])
            if not items:
                break
            yield from items
            total = data.get("totalCount", len(items))
            params["offset"] += limit
            if params["offset"] >= total:
                break

    # ── Oferty ────────────────────────────────────────────────────────────────

    def create_offer(self, offer_data: dict) -> dict:
        """Tworzy nową ofertę na Allegro (draft)."""
        return self._post("sale/product-offers", offer_data)

    def update_offer(self, offer_id: str, offer_data: dict) -> dict:
        """Aktualizuje istniejącą ofertę."""
        return self._put(f"sale/product-offers/{offer_id}", offer_data)

    def update_offer_stock(self, offer_id: str, stock: int) -> dict:
        """Szybka aktualizacja stanu magazynowego oferty."""
        return self._patch(f"sale/offers/{offer_id}", {
            "stock": {"available": stock, "unit": "UNIT"}
        })

    def update_offer_price(self, offer_id: str, price: float, currency: str = "PLN") -> dict:
        """Aktualizuje cenę oferty."""
        return self._patch(f"sale/offers/{offer_id}", {
            "sellingMode": {
                "price": {"amount": f"{price:.2f}", "currency": currency}
            }
        })

    def get_offer(self, offer_id: str) -> dict:
        return self._get(f"sale/product-offers/{offer_id}")

    def get_my_offers(self, publication_status: str = "ACTIVE") -> Generator[dict, None, None]:
        """Pobiera wszystkie oferty sprzedawcy."""
        yield from self._paginate(
            "sale/offers",
            "offers",
            params={"publication.status": publication_status}
        )

    def publish_offer(self, offer_id: str):
        """Publikuje ofertę (zmienia status z DRAFT na ACTIVE)."""
        return self._patch(f"sale/offers/{offer_id}", {
            "publication": {"status": "ACTIVE"}
        })

    # ── Zamówienia ────────────────────────────────────────────────────────────

    def get_new_orders(self, from_timestamp: str = None) -> Generator[dict, None, None]:
        """
        Pobiera nowe zamówienia z Allegro.
        from_timestamp: ISO 8601, np. "2024-01-01T00:00:00Z"
        """
        params = {"status": "READY_FOR_PROCESSING"}
        if from_timestamp:
            params["updatedAt.gte"] = from_timestamp
        yield from self._paginate(
            "order/checkout-forms",
            "checkoutForms",
            params=params
        )

    def get_order_details(self, order_id: str) -> dict:
        return self._get(f"order/checkout-forms/{order_id}")

    def get_order_shipments(self, order_id: str) -> dict:
        return self._get(f"order/checkout-forms/{order_id}/shipments")

    def add_tracking(self, order_id: str, carrier_id: str, tracking_number: str) -> dict:
        """Dodaje numer śledzenia do zamówienia."""
        return self._post(f"order/checkout-forms/{order_id}/shipments", {
            "carrierId": carrier_id,
            "waybill": tracking_number
        })

    # ── Kategorie ─────────────────────────────────────────────────────────────

    def get_categories(self, parent_id: str = None) -> list[dict]:
        params = {}
        if parent_id:
            params["parent.id"] = parent_id
        return self._get("sale/categories", params).get("categories", [])

    def get_category_parameters(self, category_id: str) -> list[dict]:
        return self._get(f"sale/categories/{category_id}/parameters").get("parameters", [])

    # ── Konwersja zamówienia Allegro → Shoper ─────────────────────────────────

    def order_to_shoper(self, allegro_order: dict, shoper_client) -> dict:
        """
        Konwertuje zamówienie Allegro na format Shoper.
        Wymaga dostępu do shoper_client by pobrać ID metod dostawy/płatności.
        """
        buyer = allegro_order.get("buyer", {})
        delivery = allegro_order.get("delivery", {})
        address = delivery.get("address", {})
        payment = allegro_order.get("payment", {})

        # Mapowanie metod dostawy Allegro → Shoper (rozszerz wg potrzeb)
        DELIVERY_MAP = {
            "COURIER": 1,
            "PARCEL_LOCKER": 2,
            "LETTER": 3,
        }
        delivery_method = delivery.get("method", {}).get("id", "COURIER")
        delivery_id = DELIVERY_MAP.get(delivery_method, 1)

        # Produkty
        products = []
        for item in allegro_order.get("lineItems", []):
            offer = item.get("offer", {})
            products.append({
                "product_id": None,  # ← uzupełniany przez sync przez mapowanie
                "allegro_offer_id": offer.get("id"),
                "quantity": item.get("quantity", 1),
                "price": float(item.get("price", {}).get("amount", 0)),
                "name": offer.get("name", ""),
            })

        return {
            "customer": {
                "email": buyer.get("email", ""),
                "firstname": buyer.get("firstName", ""),
                "lastname": buyer.get("lastName", ""),
                "phone": buyer.get("phoneNumber", ""),
            },
            "delivery_address": {
                "firstname": address.get("firstName", buyer.get("firstName", "")),
                "lastname": address.get("lastName", buyer.get("lastName", "")),
                "street": address.get("street", ""),
                "city": address.get("city", ""),
                "postcode": address.get("zipCode", ""),
                "country": address.get("countryCode", "PL"),
            },
            "products": products,
            "payment_method_id": 1,    # ← dopasuj do swojego Shopera
            "delivery_method_id": delivery_id,
            "status_id": 1,            # ← nowe zamówienie
            "allegro_order_id": allegro_order.get("id"),
            "total_price": float(payment.get("paidAmount", {}).get("amount", 0)),
            "note": f"Zamówienie Allegro #{allegro_order.get('id', '')}",
        }
