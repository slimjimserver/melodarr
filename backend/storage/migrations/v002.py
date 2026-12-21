"""Keep display preferences separate from recommendation inputs and revisions."""


def upgrade(connection):
    connection.execute("""
        CREATE TABLE IF NOT EXISTS discover_layouts (
            user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
            layout_json TEXT NOT NULL
        )
    """)
