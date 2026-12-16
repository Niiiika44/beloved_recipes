"""ingredients seed

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-16 15:45:00.000000

"""
import json
from pathlib import Path
from typing import Any, Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '0012'
down_revision: Union[str, Sequence[str], None] = '0011'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SNAPSHOT = Path(__file__).parent / "data" / "0012_ingredients.json"

categories = sa.table(
    "ingredient_categories",
    sa.column("id", sa.Uuid(as_uuid=False)),
    sa.column("parent_id", sa.Uuid(as_uuid=False)),
    sa.column("name", sa.String()),
    sa.column("position", sa.Integer()),
)
ingredients = sa.table(
    "ingredients",
    sa.column("id", sa.Uuid(as_uuid=False)),
    sa.column("category_id", sa.Uuid(as_uuid=False)),
    sa.column("name", sa.String()),
    sa.column("search_name", sa.String()),
    sa.column(
        "default_unit",
        postgresql.ENUM(
            "g", "kg", "ml", "l", "tsp", "tbsp", "piece", "pinch", "to_taste",
            name="unit",
            create_type=False,
        ),
    ),
    sa.column("updated_at", sa.DateTime(timezone=True)),
)
aliases = sa.table(
    "ingredient_aliases",
    sa.column("ingredient_id", sa.Uuid(as_uuid=False)),
    sa.column("alias", sa.String()),
    sa.column("search_alias", sa.String()),
)


def _snapshot() -> dict[str, list[dict[str, Any]]]:
    return json.loads(SNAPSHOT.read_text(encoding="utf-8"))


def _upsert(
    table: sa.TableClause, rows: list[dict[str, Any]], key: list[str], **extra: Any
) -> None:
    statement = postgresql.insert(table).values(rows)
    changes = {name: statement.excluded[name] for name in rows[0] if name not in key}
    op.execute(statement.on_conflict_do_update(index_elements=key, set_=changes | extra))


def upgrade() -> None:
    """Upgrade schema."""
    seed = _snapshot()
    _upsert(categories, [row for row in seed["categories"] if row["parent_id"] is None], ["id"])
    _upsert(categories, [row for row in seed["categories"] if row["parent_id"] is not None], ["id"])
    _upsert(ingredients, seed["ingredients"], ["id"], updated_at=sa.func.now())
    _upsert(aliases, seed["aliases"], ["ingredient_id", "search_alias"])


def downgrade() -> None:
    """Downgrade schema."""
    bind = op.get_bind()
    local_ingredients = bind.scalar(
        sa.text("SELECT count(*) FROM ingredients WHERE workspace_id IS NOT NULL")
    )
    if local_ingredients:
        raise RuntimeError(f"Cannot downgrade: {local_ingredients} local ingredients still exist")

    seed = _snapshot()
    parents = [row["id"] for row in seed["categories"] if row["parent_id"] is None]
    children = [row["id"] for row in seed["categories"] if row["parent_id"] is not None]
    op.execute(sa.delete(ingredients).where(ingredients.c.id.in_([row["id"] for row in seed["ingredients"]])))
    op.execute(sa.delete(categories).where(categories.c.id.in_(children)))
    op.execute(sa.delete(categories).where(categories.c.id.in_(parents)))
