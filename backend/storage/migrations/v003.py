"""Remember explicit unfollows independently of the shared release catalog."""


def upgrade(connection):
    connection.execute("""
        CREATE TABLE IF NOT EXISTS artist_auto_follow_exclusions (
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            artist_mbid TEXT NOT NULL,
            PRIMARY KEY (user_id, artist_mbid)
        )
    """)
