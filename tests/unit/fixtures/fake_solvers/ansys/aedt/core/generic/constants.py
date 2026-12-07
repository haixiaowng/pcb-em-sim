"""Fake (see ansys.aedt.core): the PyAEDT 1.11 solution-type constants the scripts use."""


class SolutionsMaxwell2D:
    ElectroStaticXY = "ElectrostaticXY"
    EddyCurrentXY = "AC MagneticXY"


class SolutionsMaxwell3D:
    DCConduction = "DC Conduction"
    Magnetostatic = "Magnetostatic"
    EddyCurrent = "AC Magnetic"
