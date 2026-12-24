"""recipe_search_title

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-24 18:30:00.000000

"""
import re
import unicodedata
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0016'
down_revision: Union[str, Sequence[str], None] = '0015'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

BATCH_SIZE = 1000


def _title_key(title: str) -> str:
    folded = unicodedata.normalize('NFKC', title).casefold().replace('ё', 'е')
    return ''.join(f' {word}' for word in re.findall(r'\w+', folded))


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('recipes', sa.Column('search_title', sa.String(collation='C'), nullable=True))
    bind = op.get_bind()
    recipes = bind.execute(sa.text('SELECT id, title FROM recipes')).all()
    fill = sa.text('UPDATE recipes SET search_title = :key WHERE id = :id').bindparams(
        sa.bindparam('id', type_=sa.Uuid())
    )
    for start in range(0, len(recipes), BATCH_SIZE):
        bind.execute(
            fill,
            [
                {'id': recipe.id, 'key': _title_key(recipe.title)}
                for recipe in recipes[start:start + BATCH_SIZE]
            ],
        )
    op.alter_column(
        'recipes', 'search_title', existing_type=sa.String(collation='C'), nullable=False
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('recipes', 'search_title')
