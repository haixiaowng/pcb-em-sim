"""Runtime environment helpers: optional solver back-ends and their availability.

DOLFINx JIT-compiles its forms with the C compiler of the conda environment, so the environment's
``bin`` folder must be on ``PATH`` *before* dolfinx is imported. :func:`import_dolfinx` arranges that,
so neither the user nor the tests have to activate the environment.
"""
from __future__ import annotations

import importlib
import importlib.metadata as md
import os
import platform
import subprocess
import sys
from pathlib import Path
from typing import Any

from .errors import FeatureUnavailable


def ensure_env_path() -> None:
    """Prepend ``sys.prefix/bin`` (the conda environment's tools: cc, mpicc, gmsh) to ``PATH``."""
    b = str(Path(sys.prefix) / "bin")
    parts = os.environ.get("PATH", "").split(os.pathsep)
    if not parts or parts[0] != b:
        os.environ["PATH"] = os.pathsep.join([b] + [p for p in parts if p != b])


def import_dolfinx():
    """Import DOLFINx for tier-2 runs, or raise :class:`FeatureUnavailable` with install advice."""
    ensure_env_path()
    try:
        import dolfinx  # noqa: F401
        import dolfinx.fem.petsc  # noqa: F401
        return dolfinx
    except ImportError as e:
        raise FeatureUnavailable(
            "tier 2 (local 3D FEM) needs FEniCSx/DOLFINx, which is not installed in this environment "
            f"({e}). DOLFINx is not on pip: create the conda environment from environment.yml "
            "(see README) to enable --refine; tier 0 and tier 1 work without it.") from None


def tier2_available() -> bool:
    try:
        import_dolfinx()
        return True
    except FeatureUnavailable:
        return False


def package_version(name: str) -> str | None:
    try:
        return md.version(name)
    except md.PackageNotFoundError:
        mod = {"fenics-dolfinx": "dolfinx", "scikit-fem": "skfem", "python-gmsh": "gmsh"}.get(name, name)
        try:
            return str(getattr(importlib.import_module(mod), "__version__", None))
        except Exception:  # noqa: BLE001
            return None


def machine_info() -> dict[str, Any]:
    """CPU, cores, RAM and OS of this machine (for timing records and run manifests)."""
    cpu = platform.processor() or platform.machine()
    ram_gb = None
    try:
        if platform.system() == "Darwin":
            cpu = subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True, text=True,
                                 timeout=5).stdout.strip() or cpu
            ram_gb = int(subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True,
                                        timeout=5).stdout.strip()) / 2**30
        else:
            for line in Path("/proc/cpuinfo").read_text().splitlines():
                if line.lower().startswith("model name"):
                    cpu = line.split(":", 1)[1].strip()
                    break
            for line in Path("/proc/meminfo").read_text().splitlines():
                if line.startswith("MemTotal"):
                    ram_gb = int(line.split()[1]) / 2**20
                    break
    except Exception:  # noqa: BLE001
        pass
    return {"cpu": cpu, "cores": os.cpu_count(), "ram_gb": round(ram_gb, 1) if ram_gb else None,
            "os": f"{platform.system()} {platform.release()} ({platform.machine()})",
            "python": platform.python_version()}


CORE_PACKAGES = ["numpy", "scipy", "matplotlib", "shapely", "pyyaml", "lxml", "gerbonara", "pdfplumber",
                 "pdfminer.six", "scikit-fem", "gmsh"]
UI_PACKAGES = ["fastapi", "starlette", "uvicorn", "python-multipart", "jinja2"]
TIER2_PACKAGES = ["fenics-dolfinx", "petsc4py", "mpi4py"]
OPTIONAL_PACKAGES = ["pypeec", "playwright", "anthropic"]


def environment_report() -> dict[str, Any]:
    """Versions of every dependency and which tiers can run (``pcb-em-sim doctor``)."""
    groups = {"core": CORE_PACKAGES, "ui": UI_PACKAGES, "tier2": TIER2_PACKAGES, "optional": OPTIONAL_PACKAGES}
    out: dict[str, Any] = {"python": sys.version.split()[0], "prefix": sys.prefix, "groups": {}}
    for g, names in groups.items():
        out["groups"][g] = {n: package_version(n) for n in names}
    out["tier2_available"] = tier2_available()
    out["machine"] = machine_info()
    return out
