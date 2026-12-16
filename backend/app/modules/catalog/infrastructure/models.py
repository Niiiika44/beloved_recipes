import uuid

from sqlalchemy import (
    Enum,
    ForeignKey,
    Index,
    String,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.models import Base, IdMixin, TimestampMixin
from app.modules.catalog.domain.enums import Unit


class IngredientCategory(IdMixin, Base):
    """Model of ingredient food category"""

    __tablename__ = "ingredient_categories"

    name: Mapped[str]
    position: Mapped[int] = mapped_column(default=0, server_default=text("0"))
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ingredient_categories.id", ondelete="RESTRICT"), index=True
    )


class Ingredient(IdMixin, TimestampMixin, Base):
    """Model of meal ingredient"""

    __tablename__ = "ingredients"

    name: Mapped[str]
    search_name: Mapped[str] = mapped_column(String(collation="C"))
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"),
    )
    category_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ingredient_categories.id", ondelete="RESTRICT")
    )
    default_unit: Mapped[Unit | None] = mapped_column(
        Enum(Unit, name="unit", values_callable=lambda e: [m.value for m in e]),
        default=None,
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )

    __table_args__ = (
        Index(
            "ingredients_global_search_name_key",
            "search_name",
            unique=True,
            postgresql_where=text("workspace_id IS NULL"),
        ),
        Index(
            "ingredients_local_search_name_key",
            "workspace_id",
            "search_name",
            unique=True,
            postgresql_where=text("workspace_id IS NOT NULL"),
        ),
    )


class IngredientAlias(Base):
    """Model of alias of the ingredient"""

    __tablename__ = "ingredient_aliases"

    ingredient_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("ingredients.id", ondelete="CASCADE"),
        primary_key=True,
    )
    alias: Mapped[str]
    search_alias: Mapped[str] = mapped_column(String(collation="C"), primary_key=True, unique=True)
