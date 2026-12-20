"""
journal.py — diário de TUDO o que o organizador faz (SQLite local, só neste computador).

A INTENÇÃO é gravada antes de mover; se o programa morrer no meio, `reconcile_pending` confere o
disco ao subir e fecha o registro. O diário é o que torna o "desfazer" possível.
"""

from __future__ import annotations

import os
import sqlite3
import threading
import uuid
from datetime import datetime
from pathlib import Path


class Journal:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        with self._tx() as c:
            c.executescript("""
                CREATE TABLE IF NOT EXISTS batches (id TEXT PRIMARY KEY, started_at TEXT NOT NULL,
                    mode TEXT NOT NULL, base TEXT NOT NULL DEFAULT '');
                CREATE TABLE IF NOT EXISTS moves (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, batch_id TEXT NOT NULL, src TEXT NOT NULL,
                    dest TEXT NOT NULL, rule TEXT NOT NULL, size INTEGER NOT NULL, kind TEXT NOT NULL,
                    status TEXT NOT NULL, ts TEXT NOT NULL, note TEXT NOT NULL DEFAULT '');
                CREATE INDEX IF NOT EXISTS idx_moves_batch ON moves(batch_id);
            """)

    def _tx(self):
        journal = self

        class _Ctx:
            def __enter__(s):
                journal._lock.acquire()
                s.conn = sqlite3.connect(journal.path, timeout=30)
                s.conn.row_factory = sqlite3.Row
                return s.conn

            def __exit__(s, exc_type, exc, tb):
                try:
                    s.conn.commit() if exc_type is None else s.conn.rollback()
                finally:
                    s.conn.close()
                    journal._lock.release()
                return False

        return _Ctx()

    def start_batch(self, mode: str = "apply", base: str = "") -> str:
        batch_id = f"{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:4]}"
        with self._tx() as c:
            c.execute("INSERT INTO batches(id, started_at, mode, base) VALUES (?,?,?,?)",
                      (batch_id, datetime.now().isoformat(), mode, base))
        return batch_id

    def batch_base(self, batch: str) -> str:
        """Pasta de destino que ESTE lote usou (o desfazer não depende da configuração de hoje)."""
        with self._tx() as c:
            row = c.execute("SELECT base FROM batches WHERE id=?", (batch,)).fetchone()
        return row["base"] if row else ""

    def begin(self, batch: str, src: Path, dest: Path, rule: str, size: int, kind: str) -> int:
        with self._tx() as c:
            cur = c.execute(
                "INSERT INTO moves(batch_id,src,dest,rule,size,kind,status,ts) VALUES (?,?,?,?,?,?,?,?)",
                (batch, str(src), str(dest), rule, size, kind, "pending", datetime.now().isoformat()))
            return cur.lastrowid

    def finish(self, row_id: int, status: str, note: str = "") -> None:
        with self._tx() as c:
            c.execute("UPDATE moves SET status=?, note=? WHERE id=?", (status, note, row_id))

    def moves(self, batch: str, status: str = "done") -> list[sqlite3.Row]:
        with self._tx() as c:
            return c.execute("SELECT * FROM moves WHERE batch_id=? AND status=? ORDER BY id DESC",
                             (batch, status)).fetchall()

    def last_batch_with_moves(self) -> str | None:
        with self._tx() as c:
            row = c.execute("SELECT b.id FROM batches b WHERE EXISTS (SELECT 1 FROM moves m WHERE "
                            "m.batch_id=b.id AND m.status='done') ORDER BY b.started_at DESC, b.id DESC "
                            "LIMIT 1").fetchone()
        return row["id"] if row else None

    def recent_batches(self, limit: int = 15) -> list[dict]:
        with self._tx() as c:
            rows = c.execute("""
                SELECT b.id, b.started_at,
                  SUM(m.status='done') AS done, SUM(m.status='undone') AS undone,
                  SUM(m.status IN ('failed','undo_failed')) AS failed
                FROM batches b LEFT JOIN moves m ON m.batch_id=b.id
                GROUP BY b.id ORDER BY b.started_at DESC, b.id DESC LIMIT ?""", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def reconcile_pending(self) -> int:
        """Movimentos 'pending' vêm de um processo que morreu no meio: confere o disco e fecha cada um."""
        fixed = 0
        with self._tx() as c:
            for r in c.execute("SELECT id, src, dest FROM moves WHERE status='pending'").fetchall():
                done = os.path.lexists(r["dest"]) and not os.path.lexists(r["src"])
                c.execute("UPDATE moves SET status=?, note=? WHERE id=?",
                          ("done" if done else "failed", "reconciliado após interrupção", r["id"]))
                fixed += 1
        return fixed
