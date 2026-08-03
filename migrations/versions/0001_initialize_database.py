"""Initialize the Phase 1 database.

Revision ID: 0001
Revises:
Create Date: 2026-07-30
"""

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Phase 1 intentionally has no business tables."""


def downgrade() -> None:
    """Phase 1 intentionally has no business tables."""

