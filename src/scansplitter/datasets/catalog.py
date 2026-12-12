"""SQLite catalog of dataset items, with split rules and an append-only event log.

Layout under the data root (``SCANSPLITTER_DATA_DIR`` or ``~/.scansplitter``)::

    datasets/catalog.db       SQLite, WAL, schema version in ``meta``
    datasets/items/<sha>.<ext> copies (hardlinks when possible) of non-pool imports
    datasets/pool/<source>/    public-pool images, written by the collector (read-only here)
    datasets/thumbs|previews/  derived image caches
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

SCHEMA_VERSION = 1
TIERS = ("unassigned", "dev", "gate", "sealed")
LOCKABLE_TIERS = ("gate", "sealed")
LABEL_STATUSES = ("unlabeled", "prelabeled", "silver", "gold", "rejected")
NEGATIVE_KINDS = ("ghost", "border", "empty_sleeve", "other")
PRIVACY = ("private", "public")

# Program section 3 targets: (scans, distinct groups), counted on gold items.
TARGETS = {"dev": (120, 6), "gate": (40, 4), "sealed": (40, 4)}
# Program section 3 coverage gaps, checked per tier as "no gold <tag> in <tier>".
COVERAGE_TAGS = (
    "color_print", "polaroid", "loose_open_lid", "loose_closed_lid", "dark_page", "glassine",
    "empty_sleeve", "light_sky", "scalloped", "borderless", "packed", "phone",
)

_ITEM_COLUMNS = (
    "id", "file", "width", "height", "source", "privacy", "license", "license_url",
    "attribution", "page_url", "image_url", "title", "grp", "tier", "label_status", "tags",
    "gt_rects", "negatives", "prelabels", "disagreement", "consensus", "reviewed_at", "notes",
    "case_id", "annotation_status", "imported_at", "meta",
)
_JSON_COLUMNS = {"tags", "gt_rects", "negatives", "prelabels", "consensus", "meta"}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS items (
    id TEXT PRIMARY KEY,
    file TEXT NOT NULL,
    width INTEGER, height INTEGER,
    source TEXT NOT NULL,
    privacy TEXT NOT NULL CHECK (privacy IN ('private','public')),
    license TEXT, license_url TEXT, attribution TEXT, page_url TEXT, image_url TEXT, title TEXT,
    grp TEXT NOT NULL DEFAULT '',
    tier TEXT NOT NULL DEFAULT 'unassigned'
        CHECK (tier IN ('unassigned','dev','gate','sealed')),
    label_status TEXT NOT NULL DEFAULT 'unlabeled'
        CHECK (label_status IN ('unlabeled','prelabeled','silver','gold','rejected')),
    tags TEXT NOT NULL DEFAULT '[]',
    gt_rects TEXT NOT NULL DEFAULT '[]',
    negatives TEXT NOT NULL DEFAULT '[]',
    prelabels TEXT NOT NULL DEFAULT '{}',
    disagreement REAL,
    consensus TEXT NOT NULL DEFAULT '[]',
    reviewed_at TEXT, notes TEXT NOT NULL DEFAULT '',
    case_id TEXT, annotation_status TEXT,
    imported_at TEXT NOT NULL,
    meta TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS items_source ON items(source);
CREATE INDEX IF NOT EXISTS items_group ON items(grp);
CREATE INDEX IF NOT EXISTS items_tier ON items(tier, label_status);
CREATE INDEX IF NOT EXISTS items_disagreement ON items(disagreement);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    kind TEXT NOT NULL,
    item_id TEXT,
    payload TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS events_item ON events(item_id);
CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
BEGIN SELECT RAISE(ABORT, 'events is append-only'); END;
CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
BEGIN SELECT RAISE(ABORT, 'events is append-only'); END;
"""


class CatalogError(Exception):
    """Invalid request against the catalog (maps to HTTP 400)."""


class NotFoundError(CatalogError):
    """Unknown item (maps to HTTP 404)."""


class LockedError(CatalogError):
    """The tier is locked (maps to HTTP 423)."""


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def datasets_root() -> Path:
    override = os.environ.get("SCANSPLITTER_DATA_DIR")
    base = Path(override).expanduser() if override else Path.home() / ".scansplitter"
    return base / "datasets"


def validate_rect(rect: Any) -> list[float]:
    """A rectangle is [cx, cy, w, h, angle_degrees] of finite numbers with w, h > 0."""
    try:
        values = [float(v) for v in rect]
    except (TypeError, ValueError):
        raise CatalogError("rectangle must be five numbers") from None
    if len(values) != 5 or any(v != v or v in (float("inf"), float("-inf")) for v in values):
        raise CatalogError("rectangle must be five finite numbers [cx, cy, w, h, angle]")
    if values[2] <= 0 or values[3] <= 0:
        raise CatalogError("rectangle width and height must be positive")
    return values


def validate_negatives(negatives: Any) -> list[dict[str, Any]]:
    result = []
    for neg in negatives or []:
        kind = neg.get("kind") if isinstance(neg, dict) else None
        if kind not in NEGATIVE_KINDS:
            raise CatalogError(f"negative kind must be one of {NEGATIVE_KINDS}")
        result.append({"kind": kind, "rect": validate_rect(neg.get("rect"))})
    return result


def _clean_tags(tags: Any) -> list[str]:
    cleaned = []
    for tag in tags or []:
        text = "".join(c if c.isalnum() or c in "_-" else "_" for c in str(tag).strip().lower())
        if text and text not in cleaned:
            cleaned.append(text[:40])
    return cleaned


class Catalog:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.db_path = root / "catalog.db"
        self._write_lock = threading.RLock()
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            existing = conn.execute(
                "SELECT name FROM sqlite_master WHERE name='meta'"
            ).fetchone()
            current = None
            if existing:
                row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
                current = int(row[0]) if row else None
            if current is not None and current > SCHEMA_VERSION:
                raise CatalogError(
                    f"catalog schema {current} is newer than this build ({SCHEMA_VERSION})"
                )
            conn.executescript(_SCHEMA)
            conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES('schema_version', ?)",
                (str(SCHEMA_VERSION),),
            )
            conn.commit()

    # --- plumbing ---------------------------------------------------------

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._write_lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
            finally:
                conn.close()

    @contextmanager
    def _read(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    @staticmethod
    def _log(conn: sqlite3.Connection, kind: str, item_id: str | None, payload: dict) -> None:
        conn.execute(
            "INSERT INTO events(ts, kind, item_id, payload) VALUES(?,?,?,?)",
            (now_iso(), kind, item_id, json.dumps(payload, separators=(",", ":"))),
        )

    @staticmethod
    def _row_to_item(row: sqlite3.Row) -> dict[str, Any]:
        item = {key: row[key] for key in _ITEM_COLUMNS}
        for key in _JSON_COLUMNS:
            item[key] = json.loads(item[key])
        item["group"] = item.pop("grp")
        return item

    def schema_version(self) -> int:
        with self._read() as conn:
            return int(conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0])

    def journal_mode(self) -> str:
        with self._read() as conn:
            return conn.execute("PRAGMA journal_mode").fetchone()[0]

    # --- locks ------------------------------------------------------------

    def get_locks(self) -> dict[str, bool]:
        with self._read() as conn:
            rows = dict(conn.execute("SELECT key, value FROM meta WHERE key LIKE 'lock:%'").fetchall())
        return {tier: rows.get(f"lock:{tier}") == "1" for tier in LOCKABLE_TIERS}

    def set_lock(self, tier: str, locked: bool, confirm: bool = False, reason: str = "") -> bool:
        if tier not in LOCKABLE_TIERS:
            raise CatalogError(f"only {LOCKABLE_TIERS} can be locked")
        if not locked and not confirm:
            raise CatalogError(f"unlocking {tier} needs explicit confirmation (confirm=true)")
        with self._tx() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)",
                (f"lock:{tier}", "1" if locked else "0"),
            )
            self._log(conn, "lock" if locked else "unlock", None,
                      {"tier": tier, "reason": reason.strip()[:500]})
        return locked

    def _locked_tiers(self, conn: sqlite3.Connection) -> set[str]:
        rows = dict(conn.execute("SELECT key, value FROM meta WHERE key LIKE 'lock:%'").fetchall())
        return {t for t in LOCKABLE_TIERS if rows.get(f"lock:{t}") == "1"}

    def _require_unlocked(self, conn: sqlite3.Connection, tier: str, what: str) -> None:
        if tier in self._locked_tiers(conn):
            raise LockedError(f"{tier} is locked; unlock it (with confirmation) to {what}")

    # --- items: read ------------------------------------------------------

    def has_item(self, item_id: str) -> bool:
        with self._read() as conn:
            return conn.execute("SELECT 1 FROM items WHERE id=?", (item_id,)).fetchone() is not None

    def get_item(self, item_id: str) -> dict[str, Any]:
        with self._read() as conn:
            row = conn.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"unknown item {item_id!r}")
        return self._row_to_item(row)

    @staticmethod
    def _where(filters: dict[str, Any]) -> tuple[str, list[Any]]:
        clauses, params = [], []

        def multi(key: str, column: str) -> None:
            value = filters.get(key)
            if value in (None, "", []):
                return
            values = value if isinstance(value, (list, tuple)) else str(value).split(",")
            values = [v for v in values if v != ""]
            if values:
                clauses.append(f"{column} IN ({','.join('?' * len(values))})")
                params.extend(values)

        multi("privacy", "privacy")
        multi("tier", "tier")
        multi("status", "label_status")
        source = filters.get("source")
        if source:
            clauses.append("(source = ? OR source LIKE ?)")
            params.extend([source, f"{source}:%"])
        if filters.get("group") not in (None, ""):
            clauses.append("grp = ?")
            params.append(filters["group"])
        if filters.get("tag"):
            tags = filters["tag"] if isinstance(filters["tag"], (list, tuple)) else [filters["tag"]]
            for tag in tags:
                clauses.append("EXISTS (SELECT 1 FROM json_each(items.tags) WHERE value = ?)")
                params.append(tag)
        if filters.get("dmin") is not None:
            clauses.append("disagreement >= ?")
            params.append(float(filters["dmin"]))
        if filters.get("dmax") is not None:
            clauses.append("disagreement <= ?")
            params.append(float(filters["dmax"]))
        if filters.get("q"):
            clauses.append("(title LIKE ? OR id LIKE ? OR file LIKE ?)")
            pattern = f"%{filters['q']}%"
            params.extend([pattern, pattern, pattern])
        return (" WHERE " + " AND ".join(clauses)) if clauses else "", params

    _ORDER = {
        "disagreement": "disagreement IS NULL, disagreement DESC, id",
        "disagreement_asc": "disagreement IS NULL, disagreement ASC, id",
        "imported": "imported_at DESC, id",
        "group": "grp, id",
        "id": "id",
    }

    def list_items(
        self, filters: dict[str, Any] | None = None, sort: str = "disagreement",
        offset: int = 0, limit: int = 100,
    ) -> dict[str, Any]:
        where, params = self._where(filters or {})
        order = self._ORDER.get(sort, self._ORDER["disagreement"])
        with self._read() as conn:
            total = conn.execute(f"SELECT COUNT(*) FROM items{where}", params).fetchone()[0]
            rows = conn.execute(
                f"SELECT * FROM items{where} ORDER BY {order} LIMIT ? OFFSET ?",
                [*params, max(1, min(limit, 1000)), max(0, offset)],
            ).fetchall()
        return {"total": total, "items": [self.summary(self._row_to_item(r)) for r in rows]}

    def item_ids(self, filters: dict[str, Any] | None = None, sort: str = "disagreement",
                 limit: int = 20000) -> list[str]:
        where, params = self._where(filters or {})
        order = self._ORDER.get(sort, self._ORDER["disagreement"])
        with self._read() as conn:
            return [r[0] for r in conn.execute(
                f"SELECT id FROM items{where} ORDER BY {order} LIMIT ?", [*params, limit]
            ).fetchall()]

    @staticmethod
    def summary(item: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": item["id"], "source": item["source"], "privacy": item["privacy"],
            "group": item["group"], "tier": item["tier"], "label_status": item["label_status"],
            "tags": item["tags"], "n_rects": len(item["gt_rects"]),
            "n_negatives": len(item["negatives"]), "disagreement": item["disagreement"],
            "width": item["width"], "height": item["height"], "title": item["title"],
            "license": item["license"], "detectors": sorted(item["prelabels"]),
        }

    # --- items: write -----------------------------------------------------

    def add_item(self, item: dict[str, Any]) -> bool:
        """Insert a new item. Returns False (and changes nothing) when the sha is known."""
        with self._tx() as conn:
            if conn.execute("SELECT 1 FROM items WHERE id=?", (item["id"],)).fetchone():
                return False
            record = {
                "tier": "unassigned", "label_status": "unlabeled", "tags": [], "gt_rects": [],
                "negatives": [], "prelabels": {}, "consensus": [], "notes": "", "meta": {},
                "grp": item.pop("group", ""), **item, "imported_at": now_iso(),
            }
            record.setdefault("grp", "")
            if record["tier"] not in TIERS or record["label_status"] not in LABEL_STATUSES:
                raise CatalogError("invalid tier or label_status")
            self._require_unlocked(conn, record["tier"], "import items into it")
            if record["tier"] != "unassigned" and not record["grp"]:
                raise CatalogError("an item in a tier needs a group")
            row = {c: record.get(c) for c in _ITEM_COLUMNS}
            for key in _JSON_COLUMNS:
                row[key] = json.dumps(row[key] if row[key] is not None else
                                      ({} if key in ("prelabels", "meta") else []))
            for key in ("notes",):
                row[key] = row[key] or ""
            conn.execute(
                f"INSERT INTO items({','.join(_ITEM_COLUMNS)}) "
                f"VALUES({','.join('?' * len(_ITEM_COLUMNS))})",
                [row[c] for c in _ITEM_COLUMNS],
            )
            self._log(conn, "import", item["id"], {
                "source": record["source"], "label_status": record["label_status"],
                "tier": record["tier"], "group": record["grp"],
            })
        return True

    def _group_tier(self, conn: sqlite3.Connection, group: str, exclude: set[str] | None = None
                    ) -> str | None:
        """Tier of an existing group (None when the group has no items yet)."""
        rows = conn.execute("SELECT id, tier FROM items WHERE grp=?", (group,)).fetchall()
        tiers = {r["tier"] for r in rows if not exclude or r["id"] not in exclude}
        if len(tiers) > 1:
            raise CatalogError(f"group {group!r} is already split across tiers {sorted(tiers)}")
        return next(iter(tiers)) if tiers else None

    def update_labels(
        self, item_id: str, *, gt_rects: list | None = None, negatives: list | None = None,
        tags: list | None = None, notes: str | None = None, label_status: str | None = None,
        allow_empty: bool = False, actor: str = "human",
    ) -> dict[str, Any]:
        """Human label edit. ``label_status`` may be gold, rejected, unlabeled or prelabeled."""
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"unknown item {item_id!r}")
            item = self._row_to_item(row)
            self._require_unlocked(conn, item["tier"], "edit its labels")
            if label_status is not None and label_status not in (
                "gold", "rejected", "unlabeled", "prelabeled", "silver"
            ):
                raise CatalogError("invalid label_status")
            new = dict(item)
            if gt_rects is not None:
                new["gt_rects"] = [validate_rect(r) for r in gt_rects]
            if negatives is not None:
                new["negatives"] = validate_negatives(negatives)
            if tags is not None:
                new["tags"] = _clean_tags(tags)
            if notes is not None:
                new["notes"] = notes[:5000]
            if label_status is not None:
                new["label_status"] = label_status
            if new["label_status"] == "gold" and not new["gt_rects"] and not allow_empty:
                raise CatalogError(
                    "gold needs at least one rectangle (pass allow_empty for a scan with no photos)"
                )
            if label_status == "gold" or (gt_rects is not None and item["label_status"] == "gold"):
                new["reviewed_at"] = now_iso()
                new["annotation_status"] = "inner_photo_verified"
            if label_status in ("rejected", "unlabeled", "prelabeled"):
                new["reviewed_at"] = now_iso() if label_status == "rejected" else None
            conn.execute(
                "UPDATE items SET gt_rects=?, negatives=?, tags=?, notes=?, label_status=?, "
                "reviewed_at=?, annotation_status=? WHERE id=?",
                (json.dumps(new["gt_rects"]), json.dumps(new["negatives"]), json.dumps(new["tags"]),
                 new["notes"], new["label_status"], new["reviewed_at"], new["annotation_status"],
                 item_id),
            )
            changed = [k for k in ("gt_rects", "negatives", "tags", "notes", "label_status")
                       if new[k] != item[k]]
            self._log(conn, "label", item_id, {
                "actor": actor, "changed": changed,
                "status": [item["label_status"], new["label_status"]],
                "rects": [len(item["gt_rects"]), len(new["gt_rects"])],
                "negatives": [len(item["negatives"]), len(new["negatives"])],
            })
            return new

    def bulk_update(self, ids: list[str], action: str, value: Any = None) -> int:
        """Bulk tag/reject/group operations. All-or-nothing; locked tiers refuse."""
        if not ids:
            return 0
        if action not in ("add_tags", "remove_tags", "reject", "unreject", "set_group"):
            raise CatalogError(f"unknown bulk action {action!r}")
        with self._tx() as conn:
            rows = []
            for item_id in dict.fromkeys(ids):
                row = conn.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
                if row is None:
                    raise NotFoundError(f"unknown item {item_id!r}")
                rows.append(self._row_to_item(row))
            for item in rows:
                self._require_unlocked(conn, item["tier"], f"change {item['id'][:8]}")
            if action == "set_group":
                self._set_group(conn, rows, str(value or "").strip())
            for item in rows:
                if action in ("add_tags", "remove_tags"):
                    wanted = _clean_tags(value)
                    tags = (list(dict.fromkeys(item["tags"] + wanted)) if action == "add_tags"
                            else [t for t in item["tags"] if t not in wanted])
                    conn.execute("UPDATE items SET tags=? WHERE id=?",
                                 (json.dumps(tags), item["id"]))
                    self._log(conn, "tags", item["id"], {"action": action, "tags": wanted})
                elif action == "reject":
                    conn.execute("UPDATE items SET label_status='rejected', reviewed_at=? "
                                 "WHERE id=?", (now_iso(), item["id"]))
                    self._log(conn, "label", item["id"], {
                        "actor": "bulk", "changed": ["label_status"],
                        "status": [item["label_status"], "rejected"]})
                elif action == "unreject" and item["label_status"] == "rejected":
                    status = "prelabeled" if item["prelabels"] else "unlabeled"
                    conn.execute("UPDATE items SET label_status=? WHERE id=?",
                                 (status, item["id"]))
                    self._log(conn, "label", item["id"], {
                        "actor": "bulk", "changed": ["label_status"],
                        "status": ["rejected", status]})
        return len(rows)

    def _set_group(self, conn: sqlite3.Connection, items: list[dict], group: str) -> None:
        ids = {i["id"] for i in items}
        if group:
            target_tier = self._group_tier(conn, group, exclude=ids) or "unassigned"
            self._require_unlocked(conn, target_tier, f"add items to group {group!r}")
        else:
            target_tier = "unassigned"
        for item in items:
            conn.execute("UPDATE items SET grp=?, tier=? WHERE id=?",
                         (group, target_tier, item["id"]))
            self._log(conn, "group", item["id"], {
                "from": item["group"], "to": group, "tier": [item["tier"], target_tier]})

    def set_group_tier(self, group: str, tier: str) -> int:
        """Move a whole group to a tier. Tier exclusivity is per group, so this is the only
        way an item's tier changes."""
        if tier not in TIERS:
            raise CatalogError(f"tier must be one of {TIERS}")
        if not group:
            raise CatalogError("a group name is required")
        with self._tx() as conn:
            rows = conn.execute("SELECT id, tier FROM items WHERE grp=?", (group,)).fetchall()
            if not rows:
                raise NotFoundError(f"unknown group {group!r}")
            current = {r["tier"] for r in rows}
            for tier_name in current | {tier}:
                self._require_unlocked(conn, tier_name, f"move group {group!r}")
            conn.execute("UPDATE items SET tier=? WHERE grp=?", (tier, group))
            self._log(conn, "tier", None, {
                "group": group, "from": sorted(current), "to": tier, "items": len(rows)})
        return len(rows)

    def apply_prelabels(
        self, item_id: str, prelabels: dict[str, Any], disagreement: float | None,
        consensus: list, silver_rects: list | None, clear_silver: bool,
    ) -> dict[str, Any]:
        """Store detector output and derived fields; never touches gold or a human decision."""
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
            if row is None:
                raise NotFoundError(f"unknown item {item_id!r}")
            item = self._row_to_item(row)
            status, rects = item["label_status"], item["gt_rects"]
            if status in ("unlabeled", "prelabeled", "silver"):
                if silver_rects is not None:
                    status, rects = "silver", silver_rects
                elif status == "silver" and clear_silver:
                    status, rects = "prelabeled", []
                elif status == "unlabeled" and prelabels:
                    status = "prelabeled"
            merged = {**item["prelabels"], **prelabels}
            conn.execute(
                "UPDATE items SET prelabels=?, disagreement=?, consensus=?, label_status=?, "
                "gt_rects=? WHERE id=?",
                (json.dumps(merged), disagreement, json.dumps(consensus), status,
                 json.dumps(rects), item_id),
            )
            self._log(conn, "prelabel", item_id, {
                "detectors": sorted(prelabels), "disagreement": disagreement,
                "status": [item["label_status"], status]})
            item.update(prelabels=merged, disagreement=disagreement, consensus=consensus,
                        label_status=status, gt_rects=rects)
            return item

    def log_event(self, kind: str, item_id: str | None, payload: dict) -> None:
        with self._tx() as conn:
            self._log(conn, kind, item_id, payload)

    def events(self, limit: int = 200, item_id: str | None = None) -> list[dict[str, Any]]:
        with self._read() as conn:
            if item_id:
                rows = conn.execute(
                    "SELECT * FROM events WHERE item_id=? ORDER BY id DESC LIMIT ?",
                    (item_id, limit)).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [{**dict(r), "payload": json.loads(r["payload"])} for r in rows]

    # --- aggregates -------------------------------------------------------

    def groups(self) -> list[dict[str, Any]]:
        with self._read() as conn:
            rows = conn.execute(
                "SELECT grp, tier, label_status, tags, source FROM items WHERE grp != ''"
            ).fetchall()
        groups: dict[str, dict[str, Any]] = {}
        for row in rows:
            g = groups.setdefault(row["grp"], {
                "group": row["grp"], "tiers": set(), "count": 0, "gold": 0, "tags": {},
                "sources": set()})
            g["tiers"].add(row["tier"])
            g["count"] += 1
            g["gold"] += row["label_status"] == "gold"
            g["sources"].add(row["source"])
            for tag in json.loads(row["tags"]):
                g["tags"][tag] = g["tags"].get(tag, 0) + 1
        result = []
        for g in groups.values():
            tiers = sorted(g.pop("tiers"))
            g["tier"] = tiers[0] if len(tiers) == 1 else "mixed"
            g["sources"] = sorted(g["sources"])
            result.append(g)
        return sorted(result, key=lambda g: (-g["count"], g["group"]))

    def check_integrity(self) -> list[str]:
        """Return rule violations (empty when the catalog is consistent)."""
        problems = []
        for g in self.groups():
            if g["tier"] == "mixed":
                problems.append(f"group {g['group']!r} spans several tiers")
        with self._read() as conn:
            n = conn.execute("SELECT COUNT(*) FROM items WHERE tier != 'unassigned' AND grp=''"
                             ).fetchone()[0]
        if n:
            problems.append(f"{n} items are in a tier without a group")
        return problems

    def stats(self) -> dict[str, Any]:
        with self._read() as conn:
            def counts(sql: str) -> list[sqlite3.Row]:
                return conn.execute(sql).fetchall()
            total = conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]
            tier_status: dict[str, dict[str, int]] = {t: {s: 0 for s in LABEL_STATUSES}
                                                      for t in TIERS}
            for r in counts("SELECT tier, label_status, COUNT(*) n FROM items "
                            "GROUP BY tier, label_status"):
                tier_status[r["tier"]][r["label_status"]] = r["n"]
            by_source = {r["source"]: r["n"] for r in counts(
                "SELECT source, COUNT(*) n FROM items GROUP BY source ORDER BY n DESC")}
            by_privacy = {r["privacy"]: r["n"] for r in counts(
                "SELECT privacy, COUNT(*) n FROM items GROUP BY privacy")}
            by_tag = {r["tag"]: r["n"] for r in counts(
                "SELECT value tag, COUNT(*) n FROM items, json_each(items.tags) "
                "GROUP BY value ORDER BY n DESC")}
            gold_tag_tier: dict[str, dict[str, int]] = {}
            for r in counts("SELECT tier, value tag, COUNT(*) n FROM items, json_each(items.tags) "
                            "WHERE label_status='gold' GROUP BY tier, value"):
                gold_tag_tier.setdefault(r["tier"], {})[r["tag"]] = r["n"]
            gold_groups = {r["tier"]: r["n"] for r in counts(
                "SELECT tier, COUNT(DISTINCT grp) n FROM items WHERE label_status='gold' "
                "AND grp != '' GROUP BY tier")}
        groups = self.groups()
        targets = {}
        for tier, (scans, ngroups) in TARGETS.items():
            gold = tier_status[tier]["gold"]
            targets[tier] = {
                "scans_target": scans, "groups_target": ngroups, "gold": gold,
                "groups": gold_groups.get(tier, 0),
                "scans_ok": gold >= scans, "groups_ok": gold_groups.get(tier, 0) >= ngroups,
            }
        gaps = []
        for tier, t in targets.items():
            if not t["scans_ok"]:
                gaps.append(f"{tier}: {t['gold']}/{t['scans_target']} gold scans")
            if not t["groups_ok"]:
                gaps.append(f"{tier}: {t['groups']}/{t['groups_target']} gold groups")
            for tag in COVERAGE_TAGS:
                if gold_tag_tier.get(tier, {}).get(tag, 0) == 0:
                    gaps.append(f"no gold {tag.replace('_', ' ')} in {tier}")
        return {
            "total": total, "tier_status": tier_status, "by_source": by_source,
            "by_privacy": by_privacy, "by_tag": by_tag, "groups": groups,
            "targets": targets, "gaps": gaps, "locks": self.get_locks(),
            "coverage_tags": list(COVERAGE_TAGS), "schema_version": self.schema_version(),
        }

    # --- files ------------------------------------------------------------

    def item_path(self, item: dict[str, Any]) -> Path:
        """Absolute path of an item's image. The stored value is relative to the datasets
        root; containment is checked lexically so a symlinked pool directory still works."""
        rel = Path(item["file"])
        if rel.is_absolute() or ".." in rel.parts:
            raise CatalogError("item file path escapes the datasets directory")
        path = Path(os.path.normpath(self.root / rel))
        if not path.is_relative_to(self.root):
            raise CatalogError("item file path escapes the datasets directory")
        return path


_catalogs: dict[str, Catalog] = {}
_catalogs_guard = threading.Lock()


def get_catalog() -> Catalog:
    root = datasets_root()
    key = str(root)
    with _catalogs_guard:
        catalog = _catalogs.get(key)
        if catalog is None:
            catalog = _catalogs[key] = Catalog(root)
        return catalog
