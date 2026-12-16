from collections.abc import Mapping
from types import MappingProxyType

from app.modules.catalog.domain.enums import Dimension, Unit

UNIT_DIMENSION: Mapping[Unit, Dimension] = MappingProxyType(
    {
        Unit.G: Dimension.MASS,
        Unit.KG: Dimension.MASS,
        Unit.L: Dimension.VOLUME,
        Unit.ML: Dimension.VOLUME,
        Unit.PIECE: Dimension.COUNT,
        Unit.PINCH: Dimension.UNMEASURED,
        Unit.TBSP: Dimension.VOLUME,
        Unit.TSP: Dimension.VOLUME,
        Unit.TO_TASTE: Dimension.UNMEASURED,
    }
)
