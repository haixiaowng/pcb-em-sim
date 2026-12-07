"""PyAEDT 1.11 back end of ``export-reference`` (Ansys Maxwell 2D / 3D).

The script starts with the model as Python literals (``GEOMETRY``, ``MATERIALS``, ``EXCITATIONS``, ``PROBES``:
every number of the model JSON, SI) and then builds the design from them with the documented PyAEDT calls
(``modeler.create_rectangle / create_circle / create_polyline / create_box / create_cylinder / create_sphere /
create_torus``, ``modeler.subtract``, ``materials.add_material``, ``assign_voltage / assign_current /
assign_vector_potential``, ``assign_matrix``, ``create_setup``, ``post.get_solution_data``,
``post.get_scalar_field_value``, ``post.export_field_file`` / ``export_field_file_on_grid``) and writes
``refs/<id>.csv`` plus map CSVs in the ``pcb-em-sim verify`` format.

Solvers per model kind: 2D electrostatics -> Maxwell 2D ``ElectrostaticXY`` (capacitance matrix; C0 by setting the
dielectric's permittivity to 1 and re-solving); 2D eddy currents -> Maxwell 2D ``AC MagneticXY`` (ohmic loss);
2.5D/3D DC conduction -> Maxwell 3D ``DC Conduction``; loop inductance -> Maxwell 3D ``Magnetostatic`` and
``AC Magnetic`` (current on a cross-section sheet of the closed loop, L matrix); filament fields -> Maxwell 3D
``Magnetostatic`` with a thin round wire (outside a round wire the field equals the centre-line filament's).
"""
from __future__ import annotations

import pprint

from ..model import ReferenceModel
from .common import CSV_HEADER, outputs_of
from .emit import q


def _lit(obj) -> str:
    return pprint.pformat(obj, width=118, sort_dicts=False)


def _kind(m: ReferenceModel) -> str:
    if m.physics == "electrostatics":
        return "es2d"
    if m.physics == "dc_conduction":
        return "dc3d"
    if m.physics == "magnetoquasistatic":
        return "mqs2d" if m.dimension == "2d" else "mqs3d"
    if m.physics == "magnetostatics":
        return "filament"
    raise ValueError(f"{m.id}: physics {m.physics} not supported by the PyAEDT back end")


HELPERS = r'''
ROWS = []


def add(quantity, unit, value, x=None, y=None, z=None):
    """One row of refs/<id>.csv."""
    ROWS.append([BENCHMARK_ID, quantity, unit, repr(float(value)),
                 "" if x is None else repr(float(x)), "" if y is None else repr(float(y)),
                 "" if z is None else repr(float(z))])


def write_csv(app, mesh_info):
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / (BENCHMARK_ID + ".csv")
    version = str(getattr(app, "aedt_version_id", "") or "")
    with open(path, "w", newline="") as f:
        f.write(CSV_HEADER + "\n")
        w = csv.writer(f)
        for r in ROWS:
            w.writerow(r + ["Ansys Maxwell via PyAEDT (export-reference)", "Ansys Maxwell", version, mesh_info])
    print("written", path)


def material(app, name):
    """A design material with the model's sigma, er, mur (vacuum stays the AEDT built-in)."""
    m = MAT[name]
    if name == "air":
        return "vacuum"
    tag = "pcbem_" + name
    if tag.lower() not in [k.lower() for k in app.materials.material_keys]:
        mat = app.materials.add_material(tag)
        mat.permittivity = m["er"]
        mat.conductivity = m["sigma"]
        mat.permeability = m["mur"]
        if m.get("loss_tangent"):
            mat.dielectric_loss_tangent = m["loss_tangent"]
    return tag


def read_fld(path, ncols):
    """Rows of numbers from an AEDT .fld export (header lines skipped)."""
    rows = []
    for line in Path(path).read_text().splitlines():
        tok = line.replace(",", " ").split()
        try:
            v = [float(t) for t in tok]
        except ValueError:
            continue
        if len(v) >= ncols:
            rows.append(v[:ncols])
    return rows


def sample(app, quantity, points, setup="Setup1 : LastAdaptive", tag="probe"):
    """Field values at the given points (field calculator export with sample points)."""
    out = OUT / (BENCHMARK_ID + "_" + tag + ".fld")
    app.post.export_field_file(quantity=quantity, solution=setup, output_file=str(out), sample_points=points,
                               export_with_sample_points=True)
    return read_fld(out, 4)


def grid_map(app, field, probe, setup="Setup1 : LastAdaptive", sign=1.0):
    """Vector field on the probe's nx x ny grid -> refs/<id>_<field>.csv (x,y,z,Fx,Fy,Fz)."""
    dx = (probe["x1"] - probe["x0"]) / (probe["nx"] - 1)
    dy = (probe["y1"] - probe["y0"]) / (probe["ny"] - 1)
    fld = OUT / (BENCHMARK_ID + "_" + field + ".fld")
    app.post.export_field_file_on_grid(quantity=field, solution=setup, file_name=str(fld), grid_type="Cartesian",
                                       grid_start=[probe["x0"], probe["y0"], probe["z"]],
                                       grid_stop=[probe["x1"], probe["y1"], probe["z"]],
                                       grid_step=[dx, dy, 1.0], is_vector=True, export_in_si_system=True)
    rows = read_fld(fld, 6)
    with open(OUT / (BENCHMARK_ID + "_" + field + ".csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["x", "y", "z", field + "x", field + "y", field + "z"])
        for r in rows:
            w.writerow([repr(r[0]), repr(r[1]), repr(r[2])] + [repr(sign * c) for c in r[3:6]])
    return rows


def matrix_value(app, expression, setup="Setup1 : LastAdaptive"):
    data = app.post.get_solution_data(expressions=[expression], setup_sweep_name=setup)
    return float(data.get_expression_data(expression=expression, formula="real", convert_to_si=True)[1][0])


def setup_adaptive(app, frequency=None, passes=15, error=0.1):
    setup = app.create_setup(name="Setup1")
    setup.props["MaximumPasses"] = passes
    setup.props["PercentError"] = error
    setup.props["MinimumConvergedPasses"] = 2
    if frequency:
        setup.props["Frequency"] = repr(float(frequency)) + "Hz"
    setup.update()
    return setup


def outer_edges(obj, prim):
    """Edges of the domain object on the domain primitive's outer contour (rectangle sides / circle)."""
    ids = []
    for e in obj.edges:
        x, y = e.midpoint[0], e.midpoint[1]
        if prim["type"] == "circle":
            on = abs(math.hypot(x - prim["x"], y - prim["y"]) - prim["radius"]) < 1e-6 * prim["radius"]
        else:
            tol = 1e-6 * max(prim["width"], prim["height"])
            on = (abs(x - prim["x"]) < tol or abs(x - prim["x"] - prim["width"]) < tol
                  or abs(y - prim["y"]) < tol or abs(y - prim["y"] - prim["height"]) < tol)
        if on:
            ids.append(e.id)
    return ids


def create_2d(app, g):
    """One 2D primitive of the model (stadium rectangles as rectangle + two circles, united)."""
    mat = material(app, g["material"]) if g.get("material") else None
    if g["type"] == "rectangle" and g.get("corner_radius"):
        r = g["corner_radius"]
        body = app.modeler.create_rectangle(origin=[g["x"] + r, g["y"], 0.0], sizes=[g["width"] - 2 * r, g["height"]],
                                            name=g["name"], material=mat)
        c1 = app.modeler.create_circle(origin=[g["x"] + r, g["y"] + r, 0.0], radius=r, name=g["name"] + "_e1")
        c2 = app.modeler.create_circle(origin=[g["x"] + g["width"] - r, g["y"] + r, 0.0], radius=r,
                                       name=g["name"] + "_e2")
        app.modeler.unite([body.name, c1.name, c2.name])
        return app.modeler[g["name"]]
    if g["type"] == "rectangle":
        return app.modeler.create_rectangle(origin=[g["x"], g["y"], 0.0], sizes=[g["width"], g["height"]],
                                            name=g["name"], material=mat)
    if g["type"] == "circle":
        return app.modeler.create_circle(origin=[g["x"], g["y"], 0.0], radius=g["radius"], name=g["name"],
                                         material=mat)
    if g["type"] == "segment":
        return app.modeler.create_polyline(points=[[g["x0"], g["y0"], 0.0], [g["x1"], g["y1"], 0.0]], name=g["name"])
    raise ValueError(g["type"])


def make_disjoint(app, objs):
    """Maxwell needs non-overlapping solids: every domain/dielectric minus the later area objects; a dielectric
    reaching outside the domain is clipped to it."""
    domain = next(g for g in GEOMETRY if g.get("role") == "domain")
    areas = [g for g in GEOMETRY if g["type"] != "segment"]
    for i, a in enumerate(areas):
        if a.get("role") not in ("domain", "dielectric"):
            continue
        tools = [objs[b["name"]].name for b in areas[i + 1:]]
        if tools:
            app.modeler.subtract(objs[a["name"]].name, tools, keep_originals=True)
        if a.get("role") == "dielectric":
            clip = create_2d(app, dict(domain, name=domain["name"] + "_clip", material=None))
            app.modeler.intersect([objs[a["name"]].name, clip.name], keep_originals=False)
            objs[a["name"]] = app.modeler[a["name"]]
'''

RUN = {}

RUN["es2d"] = r'''
def run(version, non_graphical):
    from ansys.aedt.core import Maxwell2d
    from ansys.aedt.core.modules.boundary.maxwell_boundary import MatrixElectric

    app = Maxwell2d(project=str(OUT / (BENCHMARK_ID + ".aedt")), design=BENCHMARK_ID,
                    solution_type="ElectrostaticXY", version=version, non_graphical=non_graphical, new_desktop=True)
    app.modeler.model_units = "meter"
    objs = {g["name"]: create_2d(app, g) for g in GEOMETRY}
    make_disjoint(app, objs)
    domain = next(g for g in GEOMETRY if g.get("role") == "domain")
    sources, grounds = [], []
    for x in EXCITATIONS:
        if x["type"] == "open_boundary":
            b = app.assign_voltage(outer_edges(objs[x["target"]], domain), amplitude=x["value"], name="outer")
            grounds.append(b.name)
        elif x["type"] == "ground":
            grounds.append(app.assign_voltage([objs[x["target"]].name], amplitude=0.0, name="gnd_" + x["target"]).name)
        elif x["type"] in ("voltage", "terminal"):
            sources.append(app.assign_voltage([objs[x["target"]].name], amplitude=x["value"], name=x["target"]).name)
    peak = next((p for p in PROBES if p["type"] == "boundary_max"), None)
    if peak is None:
        app.assign_matrix(MatrixElectric(signal_sources=sources, ground_sources=grounds, matrix_name="Matrix1"))
    for g in GEOMETRY:
        if g.get("role") == "conductor" and g["type"] != "segment":
            app.mesh.assign_length_mesh([objs[g["name"]].name], inside_selection=False,
                                        maximum_length=min(g.get("height", 2 * g.get("radius", 1.0)),
                                                           g.get("width", 2 * g.get("radius", 1.0))) / 10,
                                        maximum_elements=None)
    setup_adaptive(app, passes=20, error=0.05)
    dielectrics = [g["material"] for g in GEOMETRY if g.get("role") == "dielectric"]

    def capacitance():
        app.analyze_setup("Setup1")
        return [[matrix_value(app, "Matrix1.C(%s,%s)" % (a, b)) for b in sources] for a in sources]

    if peak is not None:
        app.analyze_setup("Setup1")
        g = next(g for g in GEOMETRY if g["name"] == peak["target"])
        pts = surface_points(g, 720)
        vals = sample(app, "Mag_E", pts, tag="Epeak")
        best = max(vals, key=lambda r: r[3])
        add("E_peak", "V/m", best[3], best[0], best[1], 0.0)
    else:
        C = capacitance()
        for name in dielectrics:                   # C0: every dielectric at er = 1
            app.materials[material(app, name)].permittivity = 1.0
        C0 = capacitance() if ("eeff" in QUANTITIES or "Z0_even" in QUANTITIES) else None
        if len(sources) == 1 and C0 is not None:
            add("Z0", "ohm", 1 / (C_LIGHT * math.sqrt(C[0][0] * C0[0][0])))
            add("eeff", "1", C[0][0] / C0[0][0])
        elif len(sources) == 1:
            er = MAT[dielectrics[0]]["er"] if dielectrics else MAT[domain["material"]]["er"]
            add("Z0", "ohm", math.sqrt(er) / (C_LIGHT * C[0][0]))
        else:
            det0 = C0[0][0] * C0[1][1] - C0[0][1] * C0[1][0]
            L11, L12 = MU0 * EPS0 * C0[1][1] / det0, -MU0 * EPS0 * C0[0][1] / det0
            add("Z0_even", "ohm", 1 / (C_LIGHT * math.sqrt((C[0][0] + C[0][1]) * (C0[0][0] + C0[0][1]))))
            add("Z0_odd", "ohm", 1 / (C_LIGHT * math.sqrt((C[0][0] - C[0][1]) * (C0[0][0] - C0[0][1]))))
            add("C11", "F/m", C[0][0])
            add("C12", "F/m", C[0][1])
            add("L11", "H/m", L11)
            add("L12", "H/m", L12)
            add("NEXT", "1", (L12 / L11 - C[0][1] / C[0][0]) / 4)
            add("FEXT", "1", -(L12 / L11 + C[0][1] / C[0][0]) / 2)
    write_csv(app, "Maxwell 2D adaptive mesh, 0.05 % energy error")
    app.save_project()
    app.release_desktop(close_projects=False, close_desktop=True)


def surface_points(g, n):
    """Points 0.1 % of the edge radius outside the conductor surface (circle or stadium)."""
    pts = []
    if g["type"] == "circle":
        r = g["radius"] * 1.001
        for k in range(n):
            a = 2 * math.pi * k / n
            pts.append([g["x"] + r * math.cos(a), g["y"] + r * math.sin(a), 0.0])
        return pts
    r = g["corner_radius"]
    for xc, a0 in ((g["x"] + r, math.pi / 2), (g["x"] + g["width"] - r, -math.pi / 2)):
        for k in range(n // 2):
            a = a0 + math.pi * k / (n // 2 - 1)
            pts.append([xc + 1.001 * r * math.cos(a), g["y"] + r + 1.001 * r * math.sin(a), 0.0])
    return pts
'''

RUN["dc3d"] = r'''
def run(version, non_graphical):
    from ansys.aedt.core import Maxwell3d

    app = Maxwell3d(project=str(OUT / (BENCHMARK_ID + ".aedt")), design=BENCHMARK_ID,
                    solution_type="DC Conduction", version=version, non_graphical=non_graphical, new_desktop=True)
    app.modeler.model_units = "meter"
    sheet = next(g for g in GEOMETRY if g.get("thickness"))
    z, t = sheet["z"], sheet["thickness"]
    cu = material(app, sheet["material"])
    if sheet["type"] == "circle":
        plate = app.modeler.create_cylinder(orientation="Z", origin=[sheet["x"], sheet["y"], z - t / 2],
                                            radius=sheet["radius"], height=t, name=sheet["name"], material=cu)
    else:
        plate = app.modeler.create_box(origin=[sheet["x"], sheet["y"], z - t / 2],
                                       sizes=[sheet["width"], sheet["height"], t], name=sheet["name"], material=cu)
    holes = [g for g in GEOMETRY if g.get("role") == "hole"]
    tools = [app.modeler.create_cylinder(orientation="Z", origin=[h["x"], h["y"], z - 1.5 * t], radius=h["radius"],
                                         height=3 * t, name=h["name"]).name for h in holes]
    app.modeler.subtract(plate.name, tools, keep_originals=False)

    def wall(name):
        """Face id of a hole wall (or of the sheet rim for '<sheet>_rim')."""
        if name.endswith("_rim"):
            return app.modeler.get_faceid_from_position([sheet["x"] + sheet["radius"], sheet["y"], z],
                                                        assignment=plate.name)
        h = next(h for h in holes if h["name"] == name)
        return app.modeler.get_faceid_from_position([h["x"] + h["radius"], h["y"], z], assignment=plate.name)

    for x in EXCITATIONS:
        if x["type"] == "current":
            app.assign_current([wall(x["target"])], amplitude=x["value"], name="I_" + x["target"])
        elif x["type"] == "ground":
            app.assign_voltage([wall(x["target"])], amplitude=0.0, name="gnd_" + x["target"])
    app.mesh.assign_length_mesh([plate.name], maximum_length=min(h["radius"] for h in holes) * 2,
                                maximum_elements=None)
    setup_adaptive(app, passes=15, error=0.1)
    app.analyze_setup("Setup1")
    src = next(x for x in EXCITATIONS if x["type"] == "current")
    if "R_dc" in QUANTITIES:
        h = next(h for h in holes if h["name"] == src["target"])
        v = sample(app, "Voltage", [[h["x"] + 1.0001 * h["radius"], h["y"], z]], tag="Vvia")[0][3]
        add("R_dc", "ohm", v / src["value"])
    pts = [p for p in PROBES if p["type"] == "point"]
    if pts:
        vals = sample(app, "Voltage", [[p["x"], p["y"], p["z"]] for p in pts], tag="Vprobes")
        for p, v in zip(pts, vals):
            add(p["name"], "V", v[3], p["x"], p["y"], p["z"])
    for g in PROBES:
        if g["type"] == "grid":
            grid_map(app, "J", g)
    write_csv(app, "Maxwell 3D DC conduction, adaptive, 0.1 % energy error")
    app.save_project()
    app.release_desktop(close_projects=False, close_desktop=True)
'''

RUN["mqs2d"] = r'''
def run(version, non_graphical):
    from ansys.aedt.core import Maxwell2d
    from ansys.aedt.core.generic.constants import SolutionsMaxwell2D

    app = Maxwell2d(project=str(OUT / (BENCHMARK_ID + ".aedt")), design=BENCHMARK_ID,
                    solution_type=SolutionsMaxwell2D.EddyCurrentXY, version=version, non_graphical=non_graphical,
                    new_desktop=True)
    app.modeler.model_units = "meter"
    objs = {g["name"]: create_2d(app, g) for g in GEOMETRY}
    make_disjoint(app, objs)
    domain = next(g for g in GEOMETRY if g.get("role") == "domain")
    cur = [x for x in EXCITATIONS if x["type"] == "current"]
    for x in EXCITATIONS:
        if x["type"] == "current":
            app.assign_current([objs[x["target"]].name], amplitude=x["value"], solid=True, name="I_" + x["target"])
        elif x["type"] == "open_boundary":
            app.assign_vector_potential(outer_edges(objs[x["target"]], domain), vector_value=x["value"],
                                        boundary="A_outer")
    sigma = MAT["copper"]["sigma"]
    delta = math.sqrt(2 / (2 * math.pi * FREQUENCY_HZ * MU0 * sigma))
    app.mesh.assign_length_mesh([objs[x["target"]].name for x in cur], maximum_length=delta / 3,
                                maximum_elements=None)
    setup_adaptive(app, frequency=FREQUENCY_HZ, passes=15, error=0.05)
    app.analyze_setup("Setup1")
    loss_targets = cur[:1] if OUTPUT_HOW.startswith("trace loss") else cur
    P = sum(app.post.get_scalar_field_value("Ohmic_Loss", scalar_function="Integrate",
                                            solution="Setup1 : LastAdaptive", object_name=objs[x["target"]].name,
                                            object_type="surface") for x in loss_targets)
    I = abs(cur[0]["value"])

    def area(g):
        return math.pi * g["radius"] ** 2 if g["type"] == "circle" else g["width"] * g["height"]

    R_dc = sum(1 / (sigma * area(next(g for g in GEOMETRY if g["name"] == x["target"]))) for x in loss_targets)
    add("Rac_Rdc", "1", (2 * P / I ** 2) / R_dc)
    write_csv(app, "Maxwell 2D eddy current, length mesh delta/3 on the conductors, 0.05 % energy error")
    app.save_project()
    app.release_desktop(close_projects=False, close_desktop=True)
'''

RUN["mqs3d"] = r'''
def build_loop(app):
    """Copper loop (wires with corner spheres, or boxes + via + port column) in the air box, and the
    cross-section sheet that carries the loop current."""
    cu = material(app, "copper")
    parts, sheet = [], None
    for g in GEOMETRY:
        if g["type"] == "wire":
            d = [g["x1"] - g["x0"], g["y1"] - g["y0"], g["z1"] - g["z0"]]
            ax = max(range(3), key=lambda i: abs(d[i]))
            start = [min(g[k + "0"], g[k + "1"]) if i == ax else g[k + "0"] for i, k in enumerate("xyz")]
            parts.append(app.modeler.create_cylinder(orientation="XYZ"[ax], origin=start, radius=g["radius"],
                                                     height=abs(d[ax]), name=g["name"], material=cu).name)
            for e in ("0", "1"):
                parts.append(app.modeler.create_sphere(origin=[g["x" + e], g["y" + e], g["z" + e]],
                                                       radius=g["radius"], name=g["name"] + "_c" + e,
                                                       material=cu).name)
            if sheet is None:
                mid = [(g[k + "0"] + g[k + "1"]) / 2 for k in "xyz"]
                sheet = app.modeler.create_circle(orientation=["YZ", "ZX", "XY"][ax], origin=mid,
                                                  radius=g["radius"], name="current_sheet")
        elif g["type"] == "box" and g.get("role") in ("conductor", "port"):
            parts.append(app.modeler.create_box(origin=[g["x"], g["y"], g["z"]],
                                                sizes=[g["width"], g["height"], g["depth"]], name=g["name"],
                                                material=cu).name)
            if g.get("role") == "port":
                sheet = app.modeler.create_rectangle(orientation="XY", origin=[g["x"], g["y"], g["z"] + g["depth"] / 2],
                                                     sizes=[g["width"], g["height"]], name="current_sheet")
        elif g["type"] == "cylinder":
            parts.append(app.modeler.create_cylinder(orientation="Z", origin=[g["x"], g["y"], g["z"]],
                                                     radius=g["radius"], height=g["height"], name=g["name"],
                                                     material=cu).name)
    loop = app.modeler.unite(parts)
    air = next(g for g in GEOMETRY if g.get("role") == "domain")
    box = app.modeler.create_box(origin=[air["x"], air["y"], air["z"]], sizes=[air["width"], air["height"], air["depth"]],
                                 name="air", material="vacuum")
    app.modeler.subtract(box.name, [loop], keep_originals=True)
    return loop, sheet


def run(version, non_graphical):
    from ansys.aedt.core import Maxwell3d
    from ansys.aedt.core.modules.boundary.maxwell_boundary import (MatrixACMagnetic, MatrixMagnetostatic,
                                                                   SourceACMagnetic, SourceMagnetostatic)

    project = str(OUT / (BENCHMARK_ID + ".aedt"))
    I = next(x for x in EXCITATIONS if x["type"] == "current")["value"]
    values = {}
    for kind, sol in (("dc", "Magnetostatic"), ("ac", "AC Magnetic")):
        app = Maxwell3d(project=project, design=BENCHMARK_ID + "_" + kind, solution_type=sol, version=version,
                        non_graphical=non_graphical, new_desktop=(kind == "dc"))
        app.modeler.model_units = "meter"
        loop, sheet = build_loop(app)
        src = app.assign_current([sheet.name], amplitude=I, solid=True, name="I_loop")
        if kind == "dc":
            app.assign_matrix(MatrixMagnetostatic(signal_sources=[SourceMagnetostatic(name=src.name)],
                                                  group_sources=[], matrix_name="Matrix1"))
        else:
            app.assign_matrix(MatrixACMagnetic(signal_sources=[SourceACMagnetic(name=src.name)], matrix_name="Matrix1"))
            delta = math.sqrt(2 / (2 * math.pi * FREQUENCY_HZ * MU0 * MAT["copper"]["sigma"]))
            app.mesh.assign_skin_depth([loop], skin_depth=repr(delta) + "meter", layers_number="4",
                                       triangulation_max_length=repr(4 * delta) + "meter")
        setup_adaptive(app, frequency=FREQUENCY_HZ if kind == "ac" else None, passes=15, error=0.1)
        app.analyze_setup("Setup1")
        values[kind] = matrix_value(app, "Matrix1.L(I_loop,I_loop)")
    add("L_dc", "H", values["dc"])
    add("L_1MHz", "H", values["ac"])
    write_csv(app, "Maxwell 3D adaptive, 0.1 % energy error; AC with skin-depth mesh")
    app.save_project()
    app.release_desktop(close_projects=False, close_desktop=True)
'''

RUN["filament"] = r'''
#: radius of the round wire that stands in for the filament (outside a round wire the field equals the
#: centre-line filament's); the probes are >= 5 mm away
WIRE_RADIUS_M = 0.0001


def run(version, non_graphical):
    from ansys.aedt.core import Maxwell3d

    app = Maxwell3d(project=str(OUT / (BENCHMARK_ID + ".aedt")), design=BENCHMARK_ID, solution_type="Magnetostatic",
                    version=version, non_graphical=non_graphical, new_desktop=True)
    app.modeler.model_units = "meter"
    cu = material(app, "copper")
    parts, sheet, size = [], None, 0.0
    for g in GEOMETRY:
        if g["type"] == "circle_filament":
            parts.append(app.modeler.create_torus(origin=[g["x"], g["y"], g["z"]], major_radius=g["radius"],
                                                  minor_radius=WIRE_RADIUS_M, axis="Z", name=g["name"],
                                                  material=cu).name)
            sheet = app.modeler.create_circle(orientation="ZX", origin=[g["x"] + g["radius"], g["y"], g["z"]],
                                              radius=WIRE_RADIUS_M, name="current_sheet")
            size = max(size, g["radius"])
        elif g["type"] == "segment":
            d = [g["x1"] - g["x0"], g["y1"] - g["y0"], g["z1"] - g["z0"]]
            ax = max(range(3), key=lambda i: abs(d[i]))
            start = [min(g[k + "0"], g[k + "1"]) if i == ax else g[k + "0"] for i, k in enumerate("xyz")]
            parts.append(app.modeler.create_cylinder(orientation="XYZ"[ax], origin=start, radius=WIRE_RADIUS_M,
                                                     height=abs(d[ax]), name=g["name"], material=cu).name)
            parts.append(app.modeler.create_sphere(origin=[g["x0"], g["y0"], g["z0"]], radius=WIRE_RADIUS_M,
                                                   name=g["name"] + "_corner", material=cu).name)
            if sheet is None:
                mid = [(g[k + "0"] + g[k + "1"]) / 2 for k in "xyz"]
                sheet = app.modeler.create_circle(orientation=["YZ", "ZX", "XY"][ax], origin=mid, radius=WIRE_RADIUS_M,
                                                  name="current_sheet")
            size = max(size, abs(g["x0"]), abs(g["y0"]))
    loop = app.modeler.unite(parts) if len(parts) > 1 else parts[0]
    R = 20 * size
    air = app.modeler.create_sphere(origin=[0.0, 0.0, 0.0], radius=R, name="air", material="vacuum")
    app.modeler.subtract(air.name, [loop], keep_originals=True)
    I = next(x for x in EXCITATIONS if x["type"] == "current")["value"]
    app.assign_current([sheet.name], amplitude=I, solid=True, name="I_loop")
    setup_adaptive(app, passes=15, error=0.05)
    app.analyze_setup("Setup1")
    # orientation: a counter-clockwise loop seen from +z has Hz > 0 at its centre
    centre = sample(app, "H", [[0.0, 0.0, PROBES[0]["z"]]], tag="sign")
    pts = [p for p in PROBES if p["type"] == "point"]
    vals = sample(app, "Mag_H", [[p["x"], p["y"], p["z"]] for p in pts], tag="H")
    for p, v in zip(pts, vals):
        add(p["name"], "A/m", v[3], p["x"], p["y"], p["z"])
    for g in PROBES:
        if g["type"] == "grid":
            rows = grid_map(app, "H", g)
            sign = 1.0
            centre_row = min(rows, key=lambda r: r[0] ** 2 + r[1] ** 2)
            if centre_row[5] < 0:
                sign = -1.0
                rows = grid_map(app, "H", g, sign=sign)
            if "H_peak" in QUANTITIES:
                best = max(rows, key=lambda r: r[3] ** 2 + r[4] ** 2 + r[5] ** 2)
                add("H_peak", "A/m", math.sqrt(best[3] ** 2 + best[4] ** 2 + best[5] ** 2), best[0], best[1], best[2])
    write_csv(app, "Maxwell 3D magnetostatic, adaptive, 0.05 % energy error; wire radius 0.1 mm for the filament")
    app.save_project()
    app.release_desktop(close_projects=False, close_desktop=True)
'''


def render_pyaedt(m: ReferenceModel) -> str:
    """The PyAEDT script for ``m``."""
    if (m.reference or {}).get("kind") == "board_region":
        from .region import render_region_pyaedt
        return render_region_pyaedt(m)
    kind = _kind(m)
    how = " ".join(o.get("how", "") for o in m.outputs)
    solver = {"es2d": "Maxwell 2D (ElectrostaticXY)", "dc3d": "Maxwell 3D (DC Conduction)",
              "mqs2d": "Maxwell 2D (AC MagneticXY)", "mqs3d": "Maxwell 3D (Magnetostatic + AC Magnetic)",
              "filament": "Maxwell 3D (Magnetostatic)"}[kind]
    maps = [o for o in outputs_of(m) if o["kind"] == "map"]
    check = {"es2d": "the capacitance matrix converged (Setup1 convergence table, energy error < 0.05 %); the "
                     "outer 0 V boundary sits where the tool's open box is",
             "dc3d": "the adaptive passes converged; the current on the injection wall equals the sum on the "
                     "grounds (Excitations > current report)",
             "mqs2d": "the length mesh on the conductors resolves the skin depth (3 elements per delta)",
             "mqs3d": "the current sheet cuts the copper loop completely (Maxwell reports an error otherwise); "
                      "L converged over the adaptive passes; AC: skin-depth mesh layers on the copper",
             "filament": "the field at the probes changes < 1 % between the last two adaptive passes"}[kind]
    head = "\n".join([
        f'"""{m.id}: {m.description}',
        f"Generated by pcb-em-sim export-reference from {m.id}_model.json (schema pcbem.reference_model/1).",
        f"Solver: Ansys {solver} via PyAEDT 1.11 (MIT, Python >= 3.10). All values SI; model units metre.",
        "",
        "How to run (Windows or Linux with Ansys Electronics Desktop 2024 R2 or newer and a Maxwell licence):",
        "    pip install pyaedt==1.11.0",
        f"    python {m.id}_pyaedt.py [--version 2025.2] [--non-graphical]",
        "It writes (next to this file):",
        f"    refs/{m.id}.csv            scalars, header {CSV_HEADER}",
        *[f"    refs/{m.id}_{o['field']}.csv          map x,y,z,{o['field']}x,{o['field']}y,{o['field']}z" for o in maps],
        f"    refs/{m.id}.aedt           the solved project",
        "then compare with the tool:",
        "    pcb-em-sim verify --refs refs --results docs/verification/benchmarks_full.json",
        "",
        "What to check before trusting the numbers:",
        f"  - {check}",
        "  - mesh convergence: halve PercentError (setup_adaptive) and re-run; the quantities must change by less",
        "    than a third of their tolerance (3x reference-quality rule, report Tolerances)",
        "Tool notes:",
        *[f"  - {n}" for n in m.notes],
        '"""'])
    body = f'''import argparse
import csv
import math
import os
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = Path(os.environ.get("PCBEM_REFS_DIR") or HERE / "refs")   # run_all_* set it per solver
BENCHMARK_ID = {q(m.id)}
CSV_HEADER = "{CSV_HEADER}"
MU0 = 4e-7 * math.pi
EPS0 = 8.8541878128e-12
C_LIGHT = 299792458.0

# ---- the model (pcbem.reference_model/1), SI units --------------------------------------------------------
DIMENSION = {q(m.dimension)}
PHYSICS = {q(m.physics)}
FREQUENCY_HZ = {repr(m.frequency_hz)}
GEOMETRY = {_lit(m.geometry)}
MATERIALS = {_lit(m.materials)}
EXCITATIONS = {_lit(m.excitations)}
PROBES = {_lit(m.probes)}
QUANTITIES = {_lit([o["quantity"] for o in m.outputs])}
OUTPUT_HOW = {q(how)}
MAT = {{mt["name"]: mt for mt in MATERIALS}}
'''
    main = '''

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--version", default=None, help="AEDT version, e.g. 2025.2 (default: latest installed)")
    ap.add_argument("--non-graphical", action="store_true", help="run AEDT without its GUI")
    args = ap.parse_args(argv)
    OUT.mkdir(parents=True, exist_ok=True)
    run(args.version, args.non_graphical)


if __name__ == "__main__":
    main()
'''
    return head + "\n" + body + HELPERS + RUN[kind] + main
