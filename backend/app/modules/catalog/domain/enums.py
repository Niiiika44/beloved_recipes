from enum import StrEnum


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
