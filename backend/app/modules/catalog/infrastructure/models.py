import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Numeric,
    SmallInteger,
    String,
    UniqueConstraint,
    func,
    literal_column,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.models import Base, IdMixin, TimestampMixin
from app.modules.catalog.domain.enums import ImageStatus, Unit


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


class Image(IdMixin, TimestampMixin, Base):
    """Model of recipe image and of its processing job"""

    __tablename__ = "images"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"),
    )
    status: Mapped[ImageStatus] = mapped_column(
        Enum(ImageStatus, name="image_status", values_callable=lambda e: [m.value for m in e]),
        default=ImageStatus.AWAITING_UPLOAD,
        server_default=ImageStatus.AWAITING_UPLOAD.value,
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    declared_bytes: Mapped[int]
    stored_bytes: Mapped[int | None]
    width: Mapped[int | None]
    height: Mapped[int | None]
    attempts: Mapped[int] = mapped_column(default=0, server_default=text("0"))
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None]

    __table_args__ = (
        Index("images_workspace_id_status_idx", "workspace_id", "status"),
        Index(
            "images_available_at_pending_idx",
            "available_at",
            postgresql_where=text("status = 'pending'"),
        ),
    )


class Recipe(IdMixin, TimestampMixin, Base):
    """Model of recipe"""

    __tablename__ = "recipes"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"),
    )
    title: Mapped[str] = mapped_column(String(collation="ru-x-icu"))
    search_title: Mapped[str] = mapped_column(String(collation="C"))
    instructions: Mapped[str]
    active_time_minutes: Mapped[int | None] = mapped_column(SmallInteger)
    image_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("images.id"), index=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )

    __table_args__ = (
        Index("recipes_workspace_id_created_at_id_idx", "workspace_id", "created_at", "id"),
        Index("recipes_workspace_id_title_id_idx", "workspace_id", "title", "id"),
    )


RECIPE_TIME_UNKNOWN = 32767
RECIPE_TIME_KEY = func.coalesce(
    Recipe.active_time_minutes, literal_column(str(RECIPE_TIME_UNKNOWN))
)
Index("recipes_workspace_id_time_key_id_idx", Recipe.workspace_id, RECIPE_TIME_KEY, Recipe.id)


class RecipeIngredient(Base):
    """Join table model for recipes and ingredients models"""

    __tablename__ = "recipe_ingredients"

    recipe_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("recipes.id", ondelete="CASCADE"),
        primary_key=True,
    )
    ingredient_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("ingredients.id", deferrable=True, initially="DEFERRED"),
        index=True,
    )
    position: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    amount: Mapped[Decimal | None] = mapped_column(Numeric(10, 3))
    unit: Mapped[Unit] = mapped_column(
        Enum(Unit, name="unit", values_callable=lambda e: [m.value for m in e]),
    )
    note: Mapped[str | None]


class Tag(IdMixin, TimestampMixin, Base):
    """Model of recipe's tag"""

    __tablename__ = "tags"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"),
    )
    name: Mapped[str]
    search_name: Mapped[str] = mapped_column(String(collation="C"))
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )

    __table_args__ = (
        UniqueConstraint("workspace_id", "search_name", name="tags_workspace_id_search_name_key"),
    )


class RecipeTag(Base):
    """Join table model for recipes and tags models"""

    __tablename__ = "recipe_tags"

    recipe_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("recipes.id", ondelete="CASCADE"),
        primary_key=True,
    )
    tag_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tags.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )
