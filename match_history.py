"""Постоянное хранилище завершённых партий двух игроков."""

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path


class MatchHistory:
    def __init__(self, path: Path) -> None:
        self.path = path

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        connection.execute("""
            CREATE TABLE IF NOT EXISTS matches (
                id TEXT PRIMARY KEY, ended_at TEXT NOT NULL,
                black TEXT NOT NULL, red TEXT NOT NULL, winner TEXT NOT NULL,
                score_black INTEGER NOT NULL, score_red INTEGER NOT NULL,
                frames TEXT NOT NULL, mode TEXT NOT NULL DEFAULT 'network'
            )
        """)
        if "mode" not in {column["name"] for column in connection.execute("PRAGMA table_info(matches)")}:
            # Старые записи создавались только для сетевых игр.
            try:
                with connection:
                    connection.execute("BEGIN IMMEDIATE")
                    columns = {column["name"] for column in connection.execute("PRAGMA table_info(matches)")}
                    if "mode" not in columns:
                        connection.execute("ALTER TABLE matches ADD COLUMN mode TEXT NOT NULL DEFAULT 'network'")
            except sqlite3.Error:
                connection.close()
                raise
        return connection

    def save(self, match_id: str, mode: str, names: dict, frames: list[dict]) -> None:
        last = frames[-1]
        with closing(self.connect()) as connection, connection:
            connection.execute(
                "INSERT OR IGNORE INTO matches (id, ended_at, black, red, winner, score_black, score_red, frames, mode) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (match_id, datetime.now(timezone.utc).isoformat(timespec="seconds"),
                 names["B"], names["R"], last["winner"], last["scores"]["B"],
                 last["scores"]["R"], json.dumps(frames, ensure_ascii=False), mode),
            )

    def listing(self) -> dict:
        with closing(self.connect()) as connection:
            summary = "id, ended_at, black, red, winner, score_black, score_red, mode"
            matches = [dict(row) for row in connection.execute(
                f"SELECT {summary} FROM matches ORDER BY ended_at DESC, rowid DESC"
            )]
            ranking = {}
            for row in connection.execute("SELECT black, red, winner FROM matches WHERE mode = 'network'"):
                for color, name in (("B", row["black"]), ("R", row["red"])):
                    player = ranking.setdefault(name.casefold(), {
                        "name": name, "wins": 0, "draws": 0, "losses": 0, "points": 0,
                    })
                    if row["winner"] == color:
                        player["wins"] += 1
                        player["points"] += 3
                    elif row["winner"] == "draw":
                        player["draws"] += 1
                        player["points"] += 1
                    else:
                        player["losses"] += 1
        leaders = sorted(ranking.values(), key=lambda p: (-p["points"], -p["wins"], p["name"].casefold()))
        return {"matches": matches, "ranking": leaders[:100]}

    def replay(self, match_id: str) -> dict | None:
        with closing(self.connect()) as connection:
            row = connection.execute("SELECT * FROM matches WHERE id = ?", (match_id,)).fetchone()
        if row is None:
            return None
        return {**dict(row), "frames": json.loads(row["frames"])}
