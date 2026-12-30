from enum import IntEnum, StrEnum


class Unit(StrEnum):
    G = "g"
    KG = "kg"
    ML = "ml"
    L = "l"
    TSP = "tsp"
    TBSP = "tbsp"
    PIECE = "piece"
    PINCH = "pinch"
    TO_TASTE = "to_taste"


class Dimension(StrEnum):
    MASS = "mass"
    VOLUME = "volume"
    COUNT = "count"
    UNMEASURED = "unmeasured"


class RecipeSort(StrEnum):
    NEWEST = "newest"
    TITLE = "title"
    ACTIVE_TIME = "active_time"


class MatchRank(IntEnum):
    EXACT = 0
    NAME_START = 1
    ALIAS_START = 2
    WORD_START = 3


class ImageStatus(StrEnum):
    AWAITING_UPLOAD = "awaiting_upload"
    PENDING = "pending"
    READY = "ready"
    FAILED = "failed"
    DELETING = "deleting"


class ImageSize(StrEnum):
    SMALL = "400"
    LARGE = "1280"
