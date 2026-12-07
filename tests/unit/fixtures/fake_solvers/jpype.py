"""Fake JPype for the export-reference unit tests (NOT JPype): Java arrays become Python lists."""


def JArray(kind, ndim=1):
    return lambda items: list(items)


def JDouble(x):
    return float(x)


def JInt(x):
    return int(x)


def JString(x):
    return str(x)


def JBoolean(x):
    return bool(x)
