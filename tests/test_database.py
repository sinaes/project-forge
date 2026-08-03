from sqlalchemy import text

from app.db.session import session_scope


def test_database_connection() -> None:
    with session_scope() as session:
        assert session.execute(text("SELECT 1")).scalar_one() == 1
