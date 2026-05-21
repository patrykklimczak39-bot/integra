"""
Warstwa bazy danych – SQLite
Przechowuje:
  - tokeny OAuth (Shoper, Allegro, kolejne marketplace'y)
  - mapowanie produktów (shoper_id ↔ allegro_offer_id)
  - logi synchronizacji
  - kolejkę zdarzeń
"""

import sqlite3
import logging
from pathlib import Path
from config.settings import DATABASE_PATH

logger = logging.getLogger(__name__)


def get_connection() -> sqlite3.Connection:
    Path(DATABASE_PATH).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DATABASE_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db():
    """Tworzy tabele jeśli nie istnieją."""
    conn = get_connection()
    with conn:
        conn.executescript("""
        -- Tokeny OAuth per marketplace
        CREATE TABLE IF NOT EXISTS oauth_tokens (
            marketplace     TEXT PRIMARY KEY,
            access_token    TEXT NOT NULL,
            refresh_token   TEXT,
            expires_at      INTEGER,          -- UNIX timestamp
            updated_at      INTEGER DEFAULT (strftime('%s','now'))
        );

        -- Mapowanie produktów: shoper_id ↔ offer_id na danym marketplace
        CREATE TABLE IF NOT EXISTS product_mapping (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            shoper_id       TEXT NOT NULL,
            marketplace     TEXT NOT NULL,
            external_id     TEXT NOT NULL,    -- np. offer_id na Allegro
            external_sku    TEXT,
            status          TEXT DEFAULT 'active',  -- active / inactive / error
            last_synced_at  INTEGER,
            created_at      INTEGER DEFAULT (strftime('%s','now')),
            UNIQUE(shoper_id, marketplace)
        );

        -- Historia synchronizacji
        CREATE TABLE IF NOT EXISTS sync_log (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            sync_type       TEXT NOT NULL,    -- products / stock / orders / prices
            marketplace     TEXT NOT NULL,
            status          TEXT NOT NULL,    -- ok / error / partial
            items_ok        INTEGER DEFAULT 0,
            items_err       INTEGER DEFAULT 0,
            message         TEXT,
            started_at      INTEGER DEFAULT (strftime('%s','now')),
            finished_at     INTEGER
        );

        -- Zamówienia pobrane z marketplace'ów
        CREATE TABLE IF NOT EXISTS orders (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            marketplace     TEXT NOT NULL,
            external_order_id TEXT NOT NULL,
            shoper_order_id TEXT,
            status          TEXT DEFAULT 'new',   -- new / imported / error
            raw_json        TEXT,
            created_at      INTEGER DEFAULT (strftime('%s','now')),
            imported_at     INTEGER,
            UNIQUE(marketplace, external_order_id)
        );

        -- Indeksy
        CREATE INDEX IF NOT EXISTS idx_mapping_shoper  ON product_mapping(shoper_id);
        CREATE INDEX IF NOT EXISTS idx_mapping_ext     ON product_mapping(marketplace, external_id);
        CREATE INDEX IF NOT EXISTS idx_orders_status   ON orders(status);
        CREATE INDEX IF NOT EXISTS idx_sync_log_type   ON sync_log(sync_type, marketplace);
        """)
    conn.close()
    logger.info("Baza danych zainicjalizowana: %s", DATABASE_PATH)


# ── Tokeny ────────────────────────────────────────────────────────────────────

def save_token(marketplace: str, access_token: str, refresh_token: str = None,
               expires_at: int = None):
    conn = get_connection()
    with conn:
        conn.execute("""
            INSERT INTO oauth_tokens (marketplace, access_token, refresh_token, expires_at, updated_at)
            VALUES (?, ?, ?, ?, strftime('%s','now'))
            ON CONFLICT(marketplace) DO UPDATE SET
                access_token  = excluded.access_token,
                refresh_token = excluded.refresh_token,
                expires_at    = excluded.expires_at,
                updated_at    = strftime('%s','now')
        """, (marketplace, access_token, refresh_token, expires_at))
    conn.close()


def load_token(marketplace: str) -> dict | None:
    conn = get_connection()
    row = conn.execute(
        "SELECT * FROM oauth_tokens WHERE marketplace = ?", (marketplace,)
    ).fetchone()
    conn.close()
    return dict(row) if row else None


# ── Mapowanie produktów ───────────────────────────────────────────────────────

def upsert_mapping(shoper_id: str, marketplace: str, external_id: str,
                   external_sku: str = None, status: str = "active"):
    conn = get_connection()
    with conn:
        conn.execute("""
            INSERT INTO product_mapping (shoper_id, marketplace, external_id, external_sku, status, last_synced_at)
            VALUES (?, ?, ?, ?, ?, strftime('%s','now'))
            ON CONFLICT(shoper_id, marketplace) DO UPDATE SET
                external_id    = excluded.external_id,
                external_sku   = excluded.external_sku,
                status         = excluded.status,
                last_synced_at = strftime('%s','now')
        """, (shoper_id, marketplace, external_id, external_sku, status))
    conn.close()


def get_mapping(shoper_id: str, marketplace: str) -> dict | None:
    conn = get_connection()
    row = conn.execute(
        "SELECT * FROM product_mapping WHERE shoper_id=? AND marketplace=?",
        (shoper_id, marketplace)
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def get_all_mappings(marketplace: str) -> list[dict]:
    conn = get_connection()
    rows = conn.execute(
        "SELECT * FROM product_mapping WHERE marketplace=? AND status='active'",
        (marketplace,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


# ── Zamówienia ────────────────────────────────────────────────────────────────

def save_order(marketplace: str, external_order_id: str, raw_json: str) -> bool:
    """Zwraca True jeśli zamówienie było nowe."""
    conn = get_connection()
    try:
        with conn:
            conn.execute("""
                INSERT INTO orders (marketplace, external_order_id, raw_json)
                VALUES (?, ?, ?)
            """, (marketplace, external_order_id, raw_json))
        return True
    except sqlite3.IntegrityError:
        return False
    finally:
        conn.close()


def get_pending_orders(marketplace: str) -> list[dict]:
    conn = get_connection()
    rows = conn.execute(
        "SELECT * FROM orders WHERE marketplace=? AND status='new'",
        (marketplace,)
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def mark_order_imported(order_id: int, shoper_order_id: str):
    conn = get_connection()
    with conn:
        conn.execute("""
            UPDATE orders SET status='imported', shoper_order_id=?, imported_at=strftime('%s','now')
            WHERE id=?
        """, (shoper_order_id, order_id))
    conn.close()


def mark_order_error(order_id: int, message: str):
    conn = get_connection()
    with conn:
        conn.execute(
            "UPDATE orders SET status='error' WHERE id=?", (order_id,)
        )
    conn.close()


# ── Logi synchronizacji ───────────────────────────────────────────────────────

def log_sync_start(sync_type: str, marketplace: str) -> int:
    conn = get_connection()
    with conn:
        cur = conn.execute("""
            INSERT INTO sync_log (sync_type, marketplace, status)
            VALUES (?, ?, 'running')
        """, (sync_type, marketplace))
        row_id = cur.lastrowid
    conn.close()
    return row_id


def log_sync_finish(log_id: int, status: str, items_ok: int = 0,
                    items_err: int = 0, message: str = None):
    conn = get_connection()
    with conn:
        conn.execute("""
            UPDATE sync_log SET status=?, items_ok=?, items_err=?, message=?,
                finished_at=strftime('%s','now')
            WHERE id=?
        """, (status, items_ok, items_err, message, log_id))
    conn.close()
