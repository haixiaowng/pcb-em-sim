"""Fake (see ansys.aedt.core): the PyAEDT 1.11 matrix-argument dataclasses, same field names."""
from dataclasses import dataclass, field


@dataclass
class MatrixElectric:
    signal_sources: list
    ground_sources: list = field(default_factory=list)
    matrix_name: str | None = None


@dataclass
class SourceMagnetostatic:
    name: str
    return_path: str = "infinite"
    turns_number: int = 1


@dataclass
class MatrixMagnetostatic:
    signal_sources: list
    group_sources: list
    matrix_name: str | None = None


@dataclass
class SourceACMagnetic:
    name: str
    return_path: str = "infinite"


@dataclass
class MatrixACMagnetic:
    signal_sources: list
    matrix_name: str | None = None
