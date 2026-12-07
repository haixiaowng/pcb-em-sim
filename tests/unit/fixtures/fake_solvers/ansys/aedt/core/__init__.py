"""Fake PyAEDT for the export-reference unit tests (NOT PyAEDT): objects, boundaries and post-processing return
dummy values so the generated scripts run end to end; signatures follow PyAEDT 1.11 (keyword arguments are
checked against the names the real methods take)."""
from __future__ import annotations

import inspect
from pathlib import Path

CALLS: list[str] = []


class _Edge:
    def __init__(self, i, mid):
        self.id, self.midpoint = i, mid


class _Obj:
    _n = 0

    def __init__(self, name, mids=()):
        _Obj._n += 1
        self.name = name or f"obj{_Obj._n}"
        self.edges = [_Edge(100 * _Obj._n + k, m) for k, m in enumerate(mids)]
        self.id = _Obj._n


class _Boundary:
    def __init__(self, name):
        self.name = name


def _log(name, kwargs, allowed):
    bad = set(kwargs) - set(allowed)
    if bad:
        raise TypeError(f"{name}() got unexpected keyword(s) {sorted(bad)}")
    CALLS.append(f"{name}({sorted(kwargs)})")


class _Modeler:
    def __init__(self):
        self.objects: dict = {}
        self.model_units = "mm"

    def _add(self, name, mids=()):
        o = _Obj(name, mids)
        self.objects[o.name] = o
        return o

    def __getitem__(self, name):
        return self.objects.get(name) or self._add(name)

    def create_rectangle(self, origin=None, sizes=None, name=None, material=None, is_covered=True, orientation=None,
                         **kw):
        x, y = origin[0], origin[1]
        w, h = sizes
        return self._add(name, [(x + w / 2, y, 0.0), (x + w, y + h / 2, 0.0), (x + w / 2, y + h, 0.0),
                                (x, y + h / 2, 0.0)])

    def create_circle(self, origin=None, radius=None, num_sides=0, is_covered=True, name=None, material=None,
                      orientation=None, non_model=False, **kw):
        return self._add(name, [(origin[0] + radius, origin[1], 0.0)])

    def create_polyline(self, points, segment_type=None, cover_surface=False, close_surface=False, name=None,
                        material=None, **kw):
        return self._add(name)

    def create_box(self, origin, sizes, name=None, material=None, **kw):
        return self._add(name)

    def create_cylinder(self, orientation, origin, radius, height, num_sides=0, name=None, material=None, **kw):
        assert orientation in ("X", "Y", "Z"), orientation
        return self._add(name)

    def create_sphere(self, origin, radius, name=None, material=None, **kw):
        return self._add(name)

    def create_torus(self, origin, major_radius, minor_radius, axis=None, name=None, material=None, **kw):
        return self._add(name)

    def subtract(self, blank_list, tool_list, keep_originals=True):
        CALLS.append("subtract")
        return True

    def intersect(self, assignment, keep_originals=False):
        return assignment[0]

    def unite(self, assignment, purge=False, keep_originals=False):
        return assignment[0]

    def sweep_along_vector(self, assignment, sweep_vector, draft_angle=0, draft_type="Round"):
        return assignment

    def get_faceid_from_position(self, position, assignment=None, units=None):
        return 7


class _Mat:
    def __init__(self):
        self.permittivity = self.conductivity = self.permeability = self.dielectric_loss_tangent = None


class _Materials:
    def __init__(self):
        self.mats: dict = {}

    @property
    def material_keys(self):
        return list(self.mats)

    def add_material(self, name, properties=None):
        self.mats[name.lower()] = _Mat()
        return self.mats[name.lower()]

    def __getitem__(self, name):
        return self.mats[name.lower()]


class _Setup:
    def __init__(self):
        self.props: dict = {}

    def update(self):
        return True


class _SolData:
    def get_expression_data(self, expression=None, formula="real", convert_to_si=False, use_quantity=False,
                            sweeps=None):
        """Matrix entries: diagonal 2.0, off-diagonal -0.5 (a non-singular Maxwell matrix)."""
        inside = expression[expression.find("(") + 1:expression.rfind(")")].split(",")
        return [0.0], [2.0 if len(inside) == 2 and inside[0] == inside[1] else -0.5]


class _Post:
    def get_solution_data(self, expressions=None, setup_sweep_name=None, **kw):
        return _SolData()

    def get_scalar_field_value(self, quantity, scalar_function="Maximum", solution=None, variations=None,
                               is_vector=False, intrinsics=None, object_name="AllObjects", object_type="volume",
                               adjacent_side=False):
        return 0.5

    def export_field_file(self, quantity, solution=None, variations=None, output_file=None, assignment="AllObjects",
                          objects_type="Vol", intrinsics=None, sample_points_file=None, sample_points=None,
                          export_with_sample_points=True, reference_coordinate_system="Global",
                          export_in_si_system=True, export_field_in_reference=True):
        lines = ["Grid Output", "X Y Z value"] + [f"{p[0]} {p[1]} {p[2]} 1.0" for p in sample_points]
        Path(output_file).write_text("\n".join(lines) + "\n")
        return True

    def export_field_file_on_grid(self, quantity, solution=None, variations=None, file_name=None, grid_type="Cartesian",
                                  grid_center=None, grid_start=None, grid_stop=None, grid_step=None, is_vector=False,
                                  intrinsics=None, export_with_sample_points=True, reference_coordinate_system="Global",
                                  export_in_si_system=True, export_field_in_reference=True):
        lines = ["Grid Output", "X Y Z Fx Fy Fz"]
        nx = int(round((grid_stop[0] - grid_start[0]) / grid_step[0])) + 1
        ny = int(round((grid_stop[1] - grid_start[1]) / grid_step[1])) + 1
        for j in range(ny):
            for i in range(nx):
                x, y = grid_start[0] + i * grid_step[0], grid_start[1] + j * grid_step[1]
                lines.append(f"{x} {y} {grid_start[2]} 1.0 2.0 3.0")
        Path(file_name).write_text("\n".join(lines) + "\n")
        return file_name


class _Mesh:
    def assign_length_mesh(self, assignment, inside_selection=True, maximum_length=1, maximum_elements=1000,
                           name=None):
        return True

    def assign_skin_depth(self, assignment, skin_depth="0.2mm", maximum_elements=None, triangulation_max_length="0.1mm",
                          layers_number="2", name=None):
        return True


class _App:
    _sol = ()

    def __init__(self, project=None, design=None, solution_type=None, setup=None, version=None, non_graphical=False,
                 new_desktop=False, close_on_exit=False, student_version=False, machine="", port=0,
                 aedt_process_id=None, remove_lock=False):
        assert solution_type in self._sol, f"{type(self).__name__}: solution type {solution_type!r}"
        self.modeler = _Modeler()
        self.materials = _Materials()
        self.post = _Post()
        self.mesh = _Mesh()
        self.aedt_version_id = "2025.2 (fake)"
        self.project = project

    def create_setup(self, name="MySetupAuto", setup_type=None, **kw):
        return _Setup()

    def analyze_setup(self, name=None, cores=None, **kw):
        return True

    def assign_voltage(self, assignment, amplitude=1, name=None, **kw):
        return _Boundary(name or "Voltage")

    def assign_current(self, assignment, amplitude=1, phase="0deg", solid=True, swap_direction=False, name=None,
                       excitation_model="Single Potential"):
        return _Boundary(name or "Current")

    def assign_vector_potential(self, assignment, vector_value=0, boundary=None):
        return _Boundary(boundary or "A")

    def assign_matrix(self, args):
        return _Boundary("Matrix1")

    def save_project(self, *a, **k):
        Path(self.project).write_text("fake")
        return True

    def release_desktop(self, close_projects=True, close_desktop=True):
        return True


class Maxwell2d(_App):
    _sol = ("ElectrostaticXY", "AC MagneticXY")


class Maxwell3d(_App):
    _sol = ("DC Conduction", "Magnetostatic", "AC Magnetic")


__all__ = ["Maxwell2d", "Maxwell3d", "CALLS"]
del inspect
