"""Store each account's Plex listening-day threshold."""


def upgrade(connection):
    columns = {row["name"] for row in connection.execute("PRAGMA table_info(users)")}
    if "plex_auto_follow_days" not in columns:
        connection.execute("""
            ALTER TABLE users ADD COLUMN plex_auto_follow_days INTEGER NOT NULL DEFAULT 5
            CHECK (typeof(plex_auto_follow_days) = 'integer' AND plex_auto_follow_days BETWEEN 1 AND 30)
        """)
