"""Local SQLite analytics & compliance tracker (tracker.db).

Tracks honest progress: uploaded -> approved / rejected (with reason) -> downloads / revenue per niche.
Includes a strict 5-line executive review + 1 concrete strategy recommendation.
"""
from __future__ import annotations

import argparse
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from pipeline.config_loader import load_settings, resolve_path

SCHEMA = """
CREATE TABLE IF NOT EXISTS assets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    filename TEXT NOT NULL UNIQUE,
    niche_key TEXT NOT NULL,
    batch_id TEXT NOT NULL,
    series_slug TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    prompt TEXT NOT NULL,
    seed INTEGER,
    title TEXT,
    keywords TEXT,
    adobe_category INTEGER,
    local_status TEXT NOT NULL DEFAULT 'generated',
    local_reject_reason TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS submissions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    filename TEXT NOT NULL,
    platform TEXT NOT NULL CHECK(platform IN ('adobe', 'freepik')),
    status TEXT NOT NULL DEFAULT 'queued' CHECK(status IN ('queued', 'uploaded', 'approved', 'rejected')),
    reject_reason TEXT,
    downloads INTEGER NOT NULL DEFAULT 0,
    revenue_usd REAL NOT NULL DEFAULT 0.0,
    uploaded_at TEXT,
    reviewed_at TEXT,
    updated_at TEXT NOT NULL,
    UNIQUE(filename, platform),
    FOREIGN KEY(filename) REFERENCES assets(filename)
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Tracker:
    def __init__(self, db_path: Optional[Path] = None) -> None:
        if db_path is None:
            settings = load_settings()
            db_path = resolve_path(settings["paths"]["tracker_db"])
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(SCHEMA)

    def upsert_asset(
        self,
        *,
        filename: str,
        niche_key: str,
        batch_id: str,
        series_slug: str,
        provider: str,
        model: str,
        prompt: str,
        seed: Optional[int] = None,
        title: str = "",
        keywords: str = "",
        adobe_category: Optional[int] = None,
        local_status: str = "generated",
        local_reject_reason: Optional[str] = None,
    ) -> None:
        now = _now()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO assets (
                    filename, niche_key, batch_id, series_slug, provider, model, prompt,
                    seed, title, keywords, adobe_category, local_status, local_reject_reason,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(filename) DO UPDATE SET
                    title=excluded.title,
                    keywords=excluded.keywords,
                    adobe_category=excluded.adobe_category,
                    local_status=excluded.local_status,
                    local_reject_reason=excluded.local_reject_reason,
                    updated_at=excluded.updated_at
                """,
                (
                    filename, niche_key, batch_id, series_slug, provider, model, prompt,
                    seed, title, keywords, adobe_category, local_status, local_reject_reason,
                    now, now,
                ),
            )

    def set_local_status(self, filename: str, status: str, reason: Optional[str] = None) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE assets SET local_status=?, local_reject_reason=?, updated_at=? WHERE filename=?",
                (status, reason, _now(), filename),
            )

    def record_submission(
        self,
        filename: str,
        platform: str,
        status: str,
        reject_reason: Optional[str] = None,
        downloads: Optional[int] = None,
        revenue_usd: Optional[float] = None,
    ) -> None:
        now = _now()
        uploaded_at = now if status == "uploaded" else None
        reviewed_at = now if status in ("approved", "rejected") else None
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT downloads, revenue_usd, uploaded_at, reviewed_at FROM submissions WHERE filename=? AND platform=?",
                (filename, platform),
            ).fetchone()
            if existing:
                dl = existing["downloads"] if downloads is None else downloads
                rev = existing["revenue_usd"] if revenue_usd is None else revenue_usd
                up_at = existing["uploaded_at"] or uploaded_at
                rev_at = reviewed_at or existing["reviewed_at"]
                conn.execute(
                    """
                    UPDATE submissions
                    SET status=?, reject_reason=?, downloads=?, revenue_usd=?,
                        uploaded_at=?, reviewed_at=?, updated_at=?
                    WHERE filename=? AND platform=?
                    """,
                    (status, reject_reason, dl, rev, up_at, rev_at, now, filename, platform),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO submissions (
                        filename, platform, status, reject_reason, downloads, revenue_usd,
                        uploaded_at, reviewed_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        filename, platform, status, reject_reason,
                        downloads or 0, revenue_usd or 0.0,
                        uploaded_at, reviewed_at, now,
                    ),
                )

    def niche_metrics(self) -> List[Dict[str, Any]]:
        query = """
        SELECT
            a.niche_key,
            COUNT(DISTINCT a.filename) AS generated_cnt,
            SUM(CASE WHEN s.status IN ('uploaded','approved','rejected') THEN 1 ELSE 0 END) AS uploaded_cnt,
            SUM(CASE WHEN s.status = 'approved' THEN 1 ELSE 0 END) AS approved_cnt,
            SUM(CASE WHEN s.status = 'rejected' THEN 1 ELSE 0 END) AS rejected_cnt,
            COALESCE(SUM(s.downloads), 0) AS downloads,
            COALESCE(SUM(s.revenue_usd), 0.0) AS revenue_usd
        FROM assets a
        LEFT JOIN submissions s ON a.filename = s.filename
        GROUP BY a.niche_key
        ORDER BY revenue_usd DESC, approved_cnt DESC, a.niche_key ASC
        """
        with self._connect() as conn:
            rows = [dict(r) for r in conn.execute(query).fetchall()]
        for r in rows:
            reviewed = (r["approved_cnt"] or 0) + (r["rejected_cnt"] or 0)
            r["acceptance_rate"] = round((r["approved_cnt"] / reviewed) * 100.0, 1) if reviewed else None
        return rows

    def top_reject_reason(self) -> Optional[str]:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT reject_reason, COUNT(*) AS c
                FROM submissions
                WHERE status='rejected' AND reject_reason IS NOT NULL AND reject_reason != ''
                GROUP BY reject_reason
                ORDER BY c DESC
                LIMIT 1
                """
            ).fetchone()
        return f"{row['reject_reason']} ({row['c']}x)" if row else None

    def five_line_review(self) -> str:
        metrics = self.niche_metrics()
        tot_up = sum(m["uploaded_cnt"] or 0 for m in metrics)
        tot_app = sum(m["approved_cnt"] or 0 for m in metrics)
        tot_rej = sum(m["rejected_cnt"] or 0 for m in metrics)
        tot_dl = sum(m["downloads"] or 0 for m in metrics)
        tot_rev = sum(m["revenue_usd"] or 0.0 for m in metrics)
        reviewed = tot_app + tot_rej
        acc = f"{(tot_app / reviewed * 100):.1f}%" if reviewed else "n/a (ожидает модерации)"

        by_niche = ", ".join(
            f"{m['niche_key']}: up={m['uploaded_cnt'] or 0}/ok={m['approved_cnt'] or 0}/rej={m['rejected_cnt'] or 0}/dl={m['downloads']}"
            for m in metrics
        ) or "нет записей"

        top_rej = self.top_reject_reason() or "нет отказов"

        # 1 concrete strategy change
        if tot_up == 0:
            action = "Заверши визуальный отбор и загрузи тестовый батч (10–15 файлов/нишу) на Adobe Stock по SFTP."
        elif reviewed == 0:
            action = "Дождись первых вердиктов модерации Adobe Stock; новые батчи до результатов не масштабируй."
        elif tot_rej > tot_app:
            action = f"Останови заливку в слабые ниши и устрани главную причину отказов: {top_rej}."
        else:
            best = max(metrics, key=lambda x: ((x["downloads"] or 0), (x["approved_cnt"] or 0)))
            action = f"Масштабируй нишу-лидера `{best['niche_key']}` новой серией из 10 ракурсов и подготовь её победителей для Freepik."

        lines = [
            f"1. Загружено/Принято/Отклонено: {tot_up} / {tot_app} / {tot_rej} (Acceptance: {acc})",
            f"2. Скачивания и доход: {tot_dl} downloads | ${tot_rev:.2f}",
            f"3. Разбивка по нишам: {by_niche}",
            f"4. Главная причина отказов: {top_rej}",
            f"5. Изменение стратегии (1 шаг): {action}",
        ]
        return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Photostok SQLite Analytics Tracker")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("review", help="Print 5-line honest review and 1 strategy change")

    p_upd = sub.add_parser("update", help="Update moderation/sales status for an asset")
    p_upd.add_argument("--file", required=True, help="Exact filename (e.g. cyb_01_obsid_cyl.jpg)")
    p_upd.add_argument("--platform", required=True, choices=["adobe", "freepik"])
    p_upd.add_argument("--status", required=True, choices=["queued", "uploaded", "approved", "rejected"])
    p_upd.add_argument("--reason", default=None)
    p_upd.add_argument("--downloads", type=int, default=None)
    p_upd.add_argument("--revenue", type=float, default=None)

    args = parser.parse_args()
    tracker = Tracker()
    if args.cmd == "review":
        print(tracker.five_line_review())
    elif args.cmd == "update":
        tracker.record_submission(
            filename=args.file,
            platform=args.platform,
            status=args.status,
            reject_reason=args.reason,
            downloads=args.downloads,
            revenue_usd=args.revenue,
        )
        print(f"Updated {args.file} [{args.platform}] -> {args.status}")


if __name__ == "__main__":
    main()
