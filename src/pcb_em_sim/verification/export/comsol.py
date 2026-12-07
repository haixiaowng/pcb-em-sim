"""COMSOL back end of ``export-reference``: MPh 1.4 Python script and COMSOL Java file (comsolbatch).

Both files are rendered from the same call sequence (:class:`~.emit.Emit`): parameters (every model number as a
named COMSOL parameter with its SI unit), geometry primitives, box/adjacent selections, materials, the physics
interface (``es`` electrostatics, ``ec`` electric currents, ``mf`` magnetic fields with a single-conductor coil or
edge current), mesh, study, numerical evaluation and data export. Each script writes ``refs/<id>.csv`` (scalars)
and ``refs/<id>_<field>.csv`` (maps) in the format ``pcb-em-sim verify`` reads.

The physics set-up per model kind (``dimension`` / ``physics`` of the model JSON):

=================================  =====================================================================
2d electrostatics (V1, V2, V3, V7)  ``es``; area conductors subtracted from air/dielectric (equipotential
                                    holes), zero-thickness conductors as interior boundaries; Electric
                                    Potential / Ground; C from the field energy ``2 W / V^2`` with the
                                    dielectric and with er = 1 (parameter ``er_<dielectric>``); V3 from
                                    three excitations (C12 = W(1,1) - W(1,0) - W(0,1)); peak |E| with a
                                    Maximum operator on the conductor boundary (value and location)
2.5d dc_conduction (V4)            3D ``ec`` (Electric Currents) on the 35 um sheet, swept mesh; Terminal
                                    (current) on the injection via wall, Ground on the rim / extraction
                                    vias; R = average V of the via wall / I; V probes at cut points; |J|
                                    map by data export on the 41 x 41 grid at the mid-plane
2d magnetoquasistatic (V6)         2D ``mf``, a single-conductor Coil per conductor (current excitation),
                                    stationary (DC loss) + frequency-domain study; Rac/Rdc = 2 Q_ac / Q_dc
3d magnetoquasistatic (V5)         3D ``mf``, single-conductor Coil on all copper, Gap Feed on an interior
                                    cut (wire loop: mid-side; PCB loop: mid-height of the port column);
                                    L = 2 W / I^2 (DC) and 4 <W> / |I|^2 (1 MHz)
3d magnetostatics (V8, filament)   3D ``mf``, Edge Current on the loop edges in an air sphere; H at cut
                                    points; H map by data export
3d dc_conduction (board regions)   3D ``ec`` on extruded copper polygons, vias as cylinders, port and
                                    switch bodies as copper boxes; Terminal 1 A / Ground on the port pads
=================================  =====================================================================
"""
from __future__ import annotations

import math
import re

from ..model import ReferenceModel
from .emit import Emit, num, q
from .common import CSV_HEADER, LENGTH_KEYS, ident, model_quantities, outputs_of

COMP = 'model.component("comp1")'
GEOM = COMP + '.geom("geom1")'
SEL = COMP + ".selection()"
PHYS = COMP + ".physics()"
MESH = COMP + '.mesh("mesh1")'


def _unit(key: str) -> str:
    if key in LENGTH_KEYS:
        return "[m]"
    return {"sigma": "[S/m]", "value_V": "[V]", "value_A": "[A]", "frequency": "[Hz]"}.get(key, "")


class ComsolScript:
    """Renders one :class:`ReferenceModel` as ``lang`` = ``java`` or ``python`` (MPh)."""

    def __init__(self, m: ReferenceModel, lang: str):
        self.m = m
        self.lang = lang
        self.e = Emit(lang, "        " if lang == "java" else "")
        self.cls = ident(f"{m.id}_comsol")
        self.sel: dict[str, str] = {}           # primitive name -> selection tag
        self.edge_groups: list[str] = []        # magnetostatics: one selection per filament side / arc
        self.n_sel = 0
        self.eps = self._eps()
        self.dim3 = m.dimension in ("3d", "2.5d")
        self.outputs = outputs_of(m)

    # ------------------------------------------------------------------ helpers
    def _eps(self) -> float:
        vals = []
        for g in self.m.geometry:
            for k in ("width", "height", "depth", "radius", "thickness", "drill"):
                if isinstance(g.get(k), (int, float)) and g[k] > 0:
                    vals.append(g[k])
        return 1e-3 * min(vals) if vals else 1e-9

    def p(self, prim: dict, key: str) -> str:
        return ident(f"{prim['name']}_{key}")

    def mat_param(self, mat: dict, key: str) -> str:
        return ident(f"{mat['name']}_{key}")

    def box_sel(self, tag: str, entdim: int, bb: tuple, cond: str = "inside", label: str = "") -> str:
        e = self.e
        e.st(f'{SEL}.create({q(tag)}, "Box")')
        if label:
            e.st(f'{COMP}.selection({q(tag)}).label({q(label)})')
        e.st(f'{COMP}.selection({q(tag)}).set("entitydim", {entdim})')
        names = ("xmin", "ymin", "zmin", "xmax", "ymax", "zmax") if len(bb) == 6 else ("xmin", "ymin", "xmax", "ymax")
        for n, v in zip(names, bb):
            e.st(f'{COMP}.selection({q(tag)}).set({q(n)}, {num(float(v))})')
        e.st(f'{COMP}.selection({q(tag)}).set("condition", {q(cond)})')
        return tag

    def bbox(self, g: dict, pad: float | None = None) -> tuple:
        """Bounding box of a primitive (2D: x0, y0, x1, y1; 3D adds z), padded by eps."""
        d = self.eps if pad is None else pad
        t = g["type"]
        if t == "rectangle":
            x0, y0, x1, y1 = g["x"], g["y"], g["x"] + g["width"], g["y"] + g["height"]
        elif t in ("circle", "circle_filament"):
            x0, y0, x1, y1 = g["x"] - g["radius"], g["y"] - g["radius"], g["x"] + g["radius"], g["y"] + g["radius"]
        elif t in ("segment", "wire"):
            r = g.get("radius", 0.0)
            x0, x1 = sorted((g["x0"], g["x1"]))
            y0, y1 = sorted((g["y0"], g["y1"]))
            x0, y0, x1, y1 = x0 - r, y0 - r, x1 + r, y1 + r
        elif t == "box":
            x0, y0, x1, y1 = g["x"], g["y"], g["x"] + g["width"], g["y"] + g["height"]
        elif t in ("cylinder", "via"):
            r = g.get("radius", g.get("drill", 0.0) / 2)
            x0, y0, x1, y1 = g["x"] - r, g["y"] - r, g["x"] + r, g["y"] + r
        elif t == "polygon":
            xs = [p[0] for p in g["points"]]
            ys = [p[1] for p in g["points"]]
            x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
        else:
            raise ValueError(t)
        bb2 = (x0 - d, y0 - d, x1 + d, y1 + d)
        if not self.dim3:
            return bb2
        if t == "box":
            z0, z1 = g["z"], g["z"] + g["depth"]
        elif t == "cylinder":
            z0, z1 = g["z"], g["z"] + g["height"]
        elif t in ("segment", "wire"):
            r = g.get("radius", 0.0)
            z0, z1 = sorted((g["z0"], g["z1"]))
            z0, z1 = z0 - r, z1 + r
        elif t == "via":
            z0, z1 = g["z0"], g["z1"]
        else:
            z0 = g.get("z", 0.0) - g.get("thickness", 0.0) / 2
            z1 = g.get("z", 0.0) + g.get("thickness", 0.0) / 2
        return (bb2[0], bb2[1], z0 - d, bb2[2], bb2[3], z1 + d)

    # ------------------------------------------------------------------ sections
    def header(self) -> str:
        m = self.m
        kind = f"{m.dimension} {m.physics}"
        run_py = (f"    python {m.id}_mph.py            (MPh >= 1.4 with a local COMSOL >= 6.1 installation and\n"
                  f"                                    licence; `pip install mph`; optional --cores N)\n")
        run_java = (f"    comsolcompile {self.cls}.java\n"
                    f"    comsolbatch -inputfile {self.cls}.class -batchlog {m.id}_batch.log\n")
        what = self._what_to_check()
        lines = [f"{m.id}: {m.description}",
                 f"Generated by pcb-em-sim export-reference from {m.id}_model.json (schema pcbem.reference_model/1).",
                 f"Model kind: {kind}" + (f", f = {m.frequency_hz:g} Hz" if m.frequency_hz else "") +
                 "; all values SI (lengths in m).",
                 "",
                 "How to run:",
                 *(run_py if self.lang == "python" else run_java).rstrip().splitlines(),
                 "It writes (next to this file):",
                 f"    refs/{m.id}.csv                  scalars, header {CSV_HEADER}",
                 *[f"    refs/{m.id}_{o['field']}.csv              map x,y,z,{o['field']}x,{o['field']}y,{o['field']}z "
                   f"(+ refs/raw/{m.id}_{o['field']}.txt, the COMSOL data export)" for o in self.outputs if o["kind"] == "map"],
                 f"    refs/{m.id}.mph                  the solved model, to inspect in the GUI",
                 "then compare with the tool:",
                 f"    pcb-em-sim verify --refs refs --results docs/verification/benchmarks_full.json",
                 "",
                 "What to check before trusting the numbers:",
                 *[f"  - {w}" for w in what],
                 "  - API names follow COMSOL 6.2 (Java API); if a feature tag differs in your version, build the",
                 "    feature once in the GUI, File > Save As > Model File for Java, and compare the generated call.",
                 "Tool notes:",
                 *[f"  - {n}" for n in m.notes]]
        if self.lang == "java":
            return "/*\n" + "\n".join(" * " + l if l else " *" for l in lines) + "\n */"
        return '"""' + "\n".join(lines) + '\n"""'

    def _what_to_check(self) -> list[str]:
        m = self.m
        out = ["mesh convergence: re-run with the parameter mesh_scale = 0.5 (halves every element size); the "
               "quantities must change by less than a third of their tolerance (3x rule, report Tolerances)"]
        if m.physics == "electrostatics":
            out.append("the open boundary (Ground on the outer box) is far enough: it is the tool's own box size")
            if any(p.get("type") == "boundary_max" for p in m.probes):
                out.append("peak |E|: conductor edges are rounded (r = t/2), so the maximum converges; check that "
                           "the boundary mesh at the peak is < r/5")
        if m.physics == "magnetoquasistatic":
            out.append(f"skin depth at {m.frequency_hz:g} Hz is resolved by the boundary-layer mesh on the copper "
                       "(at least 3 elements per skin depth)")
        if m.physics == "dc_conduction":
            out.append("current balance: the terminal current equals the sum of the ground currents")
        if m.physics == "magnetostatics":
            out.append("the field is sampled >= 5 mm from the edge current, where the filament field is regular")
        return out

    def preamble_python(self) -> str:
        return f'''import argparse
import csv
import math
import os
from pathlib import Path

import mph
from jpype import JArray, JDouble, JInt, JString

HERE = Path(__file__).resolve().parent
OUT = Path(os.environ.get("PCBEM_REFS_DIR") or HERE / "refs")   # run_all_* set it per solver
BENCHMARK_ID = {q(self.m.id)}
CSV_HEADER = "{CSV_HEADER}"
PI = math.pi
MU0 = 4e-7 * math.pi
EPS0 = 8.8541878128e-12
C_LIGHT = 299792458.0


def sqrt(x):
    return math.sqrt(x)


def S(*items):
    """Java String[] (explicit, so that JPype picks the String[] overload of set())."""
    return JArray(JString)([str(i) for i in items])


def D(*items):
    """Java double[]."""
    return JArray(JDouble)([float(i) for i in items])


def I(*items):
    """Java int[]."""
    return JArray(JInt)([int(i) for i in items])


ROWS = []


def add(quantity, unit, value, x=None, y=None, z=None):
    """One row of refs/<id>.csv."""
    ROWS.append([BENCHMARK_ID, quantity, unit, repr(float(value)),
                 "" if x is None else repr(float(x)), "" if y is None else repr(float(y)),
                 "" if z is None else repr(float(z))])


def eval_global(model, tag, expr, unit, data):
    """Global evaluation of `expr` on dataset `data` (real part)."""
    num = model.result().numerical()
    if tag not in [str(t) for t in num.tags()]:
        num.create(tag, "EvalGlobal")
    model.result().numerical(tag).set("data", data)
    model.result().numerical(tag).set("expr", S(expr))
    model.result().numerical(tag).set("unit", S(unit))
    return float(model.result().numerical(tag).getReal()[0][0])


def add_coil_inductance(model, quantity, data, l_energy):
    """COMSOL's own coil inductance (mf.LCoil_<coil name>) as the row `<quantity>_LCoil`: verify compares it with
    the energy-based value (they agree within about 1 % on a converged mesh). The default coil name is "1"."""
    for expr in ("mf.LCoil_1", "mf.LCoil_coil1"):
        try:
            v = eval_global(model, "gev_" + quantity + "_LCoil", expr, "H", data)
        except Exception:                        # name differs in this COMSOL version: try the next one
            continue
        add(quantity + "_LCoil", "H", v)
        print(f"{{quantity}}: {{expr}} = {{v:.6g}} H, energy-based {{l_energy:.6g}} H (ratio {{v / l_energy:.4f}}, expect 1 +- 0.01)")
        return
    print(f"{{quantity}}: coil inductance variable not found (mf.LCoil_1 / mf.LCoil_coil1); energy-based value only")


def eval_point(model, tag, x, y, z, expr, unit, data):
    """Point evaluation of `expr` at (x, y[, z]) through a cut-point dataset."""
    ds = model.result().dataset()
    kind = "CutPoint3D" if z is not None else "CutPoint2D"
    if tag not in [str(t) for t in ds.tags()]:
        ds.create(tag, kind)
    model.result().dataset(tag).set("data", data)
    model.result().dataset(tag).set("pointx", repr(float(x)))
    model.result().dataset(tag).set("pointy", repr(float(y)))
    if z is not None:
        model.result().dataset(tag).set("pointz", repr(float(z)))
    num = model.result().numerical()
    ntag = "pev_" + tag
    if ntag not in [str(t) for t in num.tags()]:
        num.create(ntag, "EvalPoint")
    model.result().numerical(ntag).set("data", tag)
    model.result().numerical(ntag).set("expr", S(expr))
    model.result().numerical(ntag).set("unit", S(unit))
    return float(model.result().numerical(ntag).getReal()[0][0])


def export_grid(model, tag, data, exprs, units, xs, ys, zs, txt_file):
    """COMSOL data export on a grid (x, y[, z] are COMSOL range() expressions) to a plain-text file."""
    ex = model.result().export()
    if tag not in [str(t) for t in ex.tags()]:
        ex.create(tag, "Data")
    model.result().export(tag).set("data", data)
    model.result().export(tag).set("expr", S(*exprs))
    model.result().export(tag).set("unit", S(*units))
    model.result().export(tag).set("location", "grid")
    suffix = "3" if zs is not None else "2"
    model.result().export(tag).set("gridx" + suffix, xs)
    model.result().export(tag).set("gridy" + suffix, ys)
    if zs is not None:
        model.result().export(tag).set("gridz3", zs)
    model.result().export(tag).set("header", True)
    model.result().export(tag).set("fullprec", True)
    model.result().export(tag).set("filename", str(txt_file))
    model.result().export(tag).run()


def txt_to_csv(txt_file, csv_file, field, sign=1.0):
    """COMSOL data export (% header lines, whitespace columns x y [z] Fx Fy Fz) -> x,y,z,Fx,Fy,Fz CSV (SI)."""
    rows = []
    for line in Path(txt_file).read_text().splitlines():
        if not line.strip() or line.lstrip().startswith("%"):
            continue
        v = [float(t) for t in line.split()]
        if len(v) == 5:                       # 2D export: x y Fx Fy Fz
            v = [v[0], v[1], 0.0] + v[2:]
        rows.append(v[:3] + [sign * c for c in v[3:6]])
    with open(csv_file, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["x", "y", "z", field + "x", field + "y", field + "z"])
        for r in rows:
            w.writerow([repr(c) for c in r])
    return rows


def write_csv(version, mesh_info):
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / (BENCHMARK_ID + ".csv")
    with open(path, "w", newline="") as f:
        f.write(CSV_HEADER + "\\n")
        w = csv.writer(f)
        for r in ROWS:
            w.writerow(r + ["COMSOL via MPh (export-reference)", "COMSOL Multiphysics", version, mesh_info])
    print("written", path)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--cores", type=int, default=None, help="COMSOL cores (default: all)")
    ap.add_argument("--mesh-scale", type=float, default=1.0, help="element-size factor (0.5 = mesh check)")
    args = ap.parse_args(argv)
    OUT.mkdir(parents=True, exist_ok=True)
    client = mph.start(cores=args.cores)
    pymodel = client.create(BENCHMARK_ID)
    model = pymodel.java
    build(model, args.mesh_scale)
    solve_and_write(model)
    pymodel.save(str(OUT / (BENCHMARK_ID + ".mph")))
'''

    def preamble_java_top(self) -> str:
        return """import com.comsol.model.*;
import com.comsol.model.util.*;
import java.io.*;
import java.util.*;
"""

    def java_helpers(self) -> str:
        return f'''    static final String BENCHMARK_ID = {q(self.m.id)};
    static final String CSV_HEADER = "{CSV_HEADER}";
    static final double PI = Math.PI;
    static final double MU0 = 4e-7 * Math.PI;
    static final double EPS0 = 8.8541878128e-12;
    static final double C_LIGHT = 299792458.0;
    static final File OUT = new File(System.getenv("PCBEM_REFS_DIR") != null ? System.getenv("PCBEM_REFS_DIR") : "refs");
    static final List<String> ROWS = new ArrayList<String>();

    static double sqrt(double x) {{ return Math.sqrt(x); }}

    static String fmt(Double v) {{ return v == null ? "" : Double.toString(v); }}

    /** One row of refs/<id>.csv. */
    static void add(String quantity, String unit, double value, Double x, Double y, Double z) {{
        ROWS.add(BENCHMARK_ID + "," + quantity + "," + unit + "," + Double.toString(value) + ","
                 + fmt(x) + "," + fmt(y) + "," + fmt(z));
    }}

    static void add(String quantity, String unit, double value) {{ add(quantity, unit, value, null, null, null); }}

    static boolean has(String[] tags, String tag) {{ return Arrays.asList(tags).contains(tag); }}

    /** Global evaluation of expr on dataset data (real part). */
    static double evalGlobal(Model model, String tag, String expr, String unit, String data) {{
        if (!has(model.result().numerical().tags(), tag)) model.result().numerical().create(tag, "EvalGlobal");
        model.result().numerical(tag).set("data", data);
        model.result().numerical(tag).set("expr", new String[]{{expr}});
        model.result().numerical(tag).set("unit", new String[]{{unit}});
        return model.result().numerical(tag).getReal()[0][0];
    }}

    /** COMSOL's own coil inductance (mf.LCoil_<coil name>, default name "1") as the row quantity_LCoil:
     *  verify compares it with the energy-based value (agree within about 1 % on a converged mesh). */
    static void addCoilInductance(Model model, String quantity, String data, double lEnergy) {{
        for (String expr : new String[]{{"mf.LCoil_1", "mf.LCoil_coil1"}}) {{
            double v;
            try {{
                v = evalGlobal(model, "gev_" + quantity + "_LCoil", expr, "H", data);
            }} catch (Exception ex) {{
                continue;                                // name differs in this COMSOL version: try the next one
            }}
            add(quantity + "_LCoil", "H", v);
            System.out.println(quantity + ": " + expr + " = " + v + " H, energy-based " + lEnergy + " H (ratio "
                               + (v / lEnergy) + ", expect 1 +- 0.01)");
            return;
        }}
        System.out.println(quantity + ": coil inductance variable not found; energy-based value only");
    }}

    /** Point evaluation of expr at (x, y[, z]) through a cut-point dataset (z == null: 2D). */
    static double evalPoint(Model model, String tag, double x, double y, Double z, String expr, String unit,
                            String data) {{
        if (!has(model.result().dataset().tags(), tag))
            model.result().dataset().create(tag, z != null ? "CutPoint3D" : "CutPoint2D");
        model.result().dataset(tag).set("data", data);
        model.result().dataset(tag).set("pointx", Double.toString(x));
        model.result().dataset(tag).set("pointy", Double.toString(y));
        if (z != null) model.result().dataset(tag).set("pointz", Double.toString(z));
        String ntag = "pev_" + tag;
        if (!has(model.result().numerical().tags(), ntag)) model.result().numerical().create(ntag, "EvalPoint");
        model.result().numerical(ntag).set("data", tag);
        model.result().numerical(ntag).set("expr", new String[]{{expr}});
        model.result().numerical(ntag).set("unit", new String[]{{unit}});
        return model.result().numerical(ntag).getReal()[0][0];
    }}

    /** COMSOL data export on a grid (COMSOL range() expressions; zs == null: 2D) to a plain-text file. */
    static void exportGrid(Model model, String tag, String data, String[] exprs, String[] units, String xs,
                           String ys, String zs, String txtFile) {{
        if (!has(model.result().export().tags(), tag)) model.result().export().create(tag, "Data");
        model.result().export(tag).set("data", data);
        model.result().export(tag).set("expr", exprs);
        model.result().export(tag).set("unit", units);
        model.result().export(tag).set("location", "grid");
        String sfx = zs != null ? "3" : "2";
        model.result().export(tag).set("gridx" + sfx, xs);
        model.result().export(tag).set("gridy" + sfx, ys);
        if (zs != null) model.result().export(tag).set("gridz3", zs);
        model.result().export(tag).set("header", true);
        model.result().export(tag).set("fullprec", true);
        model.result().export(tag).set("filename", txtFile);
        model.result().export(tag).run();
    }}

    /** COMSOL data export -> x,y,z,Fx,Fy,Fz CSV (SI); returns the rows. */
    static List<double[]> txtToCsv(String txtFile, String csvFile, String field, double sign) throws IOException {{
        List<double[]> rows = new ArrayList<double[]>();
        BufferedReader in = new BufferedReader(new FileReader(txtFile));
        String line;
        while ((line = in.readLine()) != null) {{
            String t = line.trim();
            if (t.isEmpty() || t.startsWith("%")) continue;
            String[] tok = t.split("\\\\s+");
            double[] v = new double[tok.length];
            for (int i = 0; i < tok.length; i++) v[i] = Double.parseDouble(tok[i]);
            double[] r = new double[6];
            if (v.length == 5) {{ r[0] = v[0]; r[1] = v[1]; r[2] = 0.0; for (int i = 0; i < 3; i++) r[3 + i] = sign * v[2 + i]; }}
            else {{ for (int i = 0; i < 3; i++) r[i] = v[i]; for (int i = 0; i < 3; i++) r[3 + i] = sign * v[3 + i]; }}
            rows.add(r);
        }}
        in.close();
        PrintWriter out = new PrintWriter(new FileWriter(csvFile));
        out.println("x,y,z," + field + "x," + field + "y," + field + "z");
        for (double[] r : rows) {{
            StringBuilder sb = new StringBuilder();
            for (int i = 0; i < 6; i++) {{ if (i > 0) sb.append(","); sb.append(Double.toString(r[i])); }}
            out.println(sb.toString());
        }}
        out.close();
        return rows;
    }}

    static void writeCsv(String version, String meshInfo) throws IOException {{
        OUT.mkdirs();
        File f = new File(OUT, BENCHMARK_ID + ".csv");
        PrintWriter out = new PrintWriter(new FileWriter(f));
        out.println(CSV_HEADER);
        for (String r : ROWS) out.println(r + ",COMSOL batch (export-reference),COMSOL Multiphysics," + version + ","
                                          + meshInfo);
        out.close();
        System.out.println("written " + f.getPath());
    }}
'''

    # ------------------------------------------------------------------ build
    def params(self) -> None:
        e, m = self.e, self.m
        e.c("---- parameters: every number of the model JSON, SI units -------------------------------")
        e.st('model.param().set("mesh_scale", "1", "element-size factor; 0.5 for the mesh-convergence check")')
        for g in m.geometry:
            for k, v in g.items():
                if k in ("type", "name", "material", "role") or not isinstance(v, (int, float)) or isinstance(v, bool):
                    continue
                e.st(f'model.param().set({q(self.p(g, k))}, {q(num(v) + _unit(k))}, '
                     f'{q(g["name"] + " " + k)})')
        for mat in m.materials:
            for k in ("sigma", "er", "mur", "loss_tangent"):
                if k in mat:
                    e.st(f'model.param().set({q(self.mat_param(mat, k))}, {q(num(mat[k]) + _unit(k))}, '
                         f'{q(mat["name"] + " " + k)})')
        for i, x in enumerate(m.excitations):
            if "value" in x:
                u = "[A]" if x["type"] == "current" else ("[V]" if x["type"] in ("voltage", "terminal") else "")
                if x["type"] == "open_boundary":
                    u = ""
                e.st(f'model.param().set({q(self.exc_param(x))}, {q(num(x["value"]) + u)}, '
                     f'{q(x["type"] + " on " + x["target"])})')
        if m.frequency_hz:
            e.st(f'model.param().set("f0", {q(num(m.frequency_hz) + "[Hz]")}, "frequency")')
        e.blank()

    def exc_param(self, x: dict) -> str:
        pre = {"voltage": "V", "terminal": "V", "current": "I", "open_boundary": "Vbnd"}.get(x["type"], x["type"])
        return ident(f"{pre}_{x['target']}")

    def geometry(self) -> None:
        e, m = self.e, self.m
        e.c("---- geometry --------------------------------------------------------------------------")
        e.st(f'{COMP.replace(".component(\"comp1\")", ".component()")}.create("comp1", {e.b(True)})')
        e.st(f'{COMP}.geom().create("geom1", {3 if self.dim3 else 2})')
        e.st(f'{GEOM}.lengthUnit("m")')
        builders = {"2d": self._geom2d, "3d": self._geom3d, "2.5d": self._geom25d}
        builders[m.dimension]()
        e.st(f'{GEOM}.run()')
        e.blank()

    def _feat(self, tag: str, kind: str, label: str = "") -> str:
        self.e.st(f'{GEOM}.create({q(tag)}, {q(kind)})')
        if label:
            self.e.st(f'{GEOM}.feature({q(tag)}).label({q(label)})')
        return f'{GEOM}.feature({q(tag)})'

    def _geom2d(self) -> None:
        e = self.e
        area_cond, keep = [], []
        domain = next(g for g in self.m.geometry if g.get("role") == "domain")
        for g in self.m.geometry:
            t, tag, P = g["type"], ident(g["name"]), (lambda k, g=g: self.p(g, k))
            if t == "rectangle" and g.get("corner_radius"):
                r = P("corner_radius")
                f = self._feat(tag + "_body", "Rectangle", g["name"] + " (straight part)")
                e.st(f'{f}.set("pos", {e.S(P("x") + "+" + r, P("y"))})')
                e.st(f'{f}.set("size", {e.S(P("width") + "-2*" + r, P("height"))})')
                for k, xc in (("_end1", f"{P('x')}+{r}"), ("_end2", f"{P('x')}+{P('width')}-{r}")):
                    f = self._feat(tag + k, "Circle", g["name"] + " rounded edge")
                    e.st(f'{f}.set("pos", {e.S(xc, P("y") + "+" + r)})')
                    e.st(f'{f}.set("r", {q(r)})')
                f = self._feat(tag, "Union", g["name"] + f" (edges rounded, r = {g['corner_radius']:g} m)")
                e.st(f'{f}.selection("input").set({e.S(tag + "_body", tag + "_end1", tag + "_end2")})')
                e.st(f'{f}.set("intbnd", {e.b(False)})')
            elif t == "rectangle":
                f = self._feat(tag, "Rectangle", g["name"])
                e.st(f'{f}.set("pos", {e.S(P("x"), P("y"))})')
                e.st(f'{f}.set("size", {e.S(P("width"), P("height"))})')
            elif t == "circle":
                f = self._feat(tag, "Circle", g["name"])
                e.st(f'{f}.set("pos", {e.S(P("x"), P("y"))})')
                e.st(f'{f}.set("r", {q(P("radius"))})')
            elif t == "segment":
                f = self._feat(tag, "LineSegment", g["name"] + " (zero-thickness conductor)")
                e.st(f'{f}.set("specify1", "coord")')
                e.st(f'{f}.set("coord1", {e.S(P("x0"), P("y0"))})')
                e.st(f'{f}.set("specify2", "coord")')
                e.st(f'{f}.set("coord2", {e.S(P("x1"), P("y1"))})')
            else:
                raise ValueError(f"2D primitive {t}")
            if g.get("role") == "conductor" and t != "segment" and self.m.physics == "electrostatics":
                area_cond.append(tag)
            elif g.get("role") in ("domain", "dielectric"):
                keep.append(tag)
        # dielectrics reaching outside the domain are clipped to it
        for g in self.m.geometry:
            if g.get("role") == "dielectric" and not self._inside(g, domain):
                tag = ident(g["name"])
                f = self._feat(tag + "_clipdom", domain["type"].capitalize(), "copy of the domain for clipping")
                P = lambda k: self.p(domain, k)  # noqa: E731
                e.st(f'{f}.set("pos", {e.S(P("x"), P("y"))})')
                if domain["type"] == "circle":
                    e.st(f'{f}.set("r", {q(P("radius"))})')
                else:
                    e.st(f'{f}.set("size", {e.S(P("width"), P("height"))})')
                f = self._feat(tag + "_clip", "Intersection", g["name"] + " clipped to the domain")
                e.st(f'{f}.selection("input").set({e.S(tag, tag + "_clipdom")})')
                keep[keep.index(tag)] = tag + "_clip"
        if area_cond:
            e.c("conductors are equipotential: removed from the field domain, their boundaries carry the potential")
            f = self._feat("dif1", "Difference", "air and dielectric minus conductors")
            e.st(f'{f}.selection("input").set({e.S(*keep)})')
            e.st(f'{f}.selection("input2").set({e.S(*area_cond)})')
            e.st(f'{f}.set("intbnd", {e.b(True)})')

    @staticmethod
    def _inside(g: dict, dom: dict) -> bool:
        if g["type"] != "rectangle":
            return True
        pts = [(g["x"], g["y"]), (g["x"] + g["width"], g["y"]), (g["x"], g["y"] + g["height"]),
               (g["x"] + g["width"], g["y"] + g["height"])]
        if dom["type"] == "circle":
            return all(math.hypot(x - dom["x"], y - dom["y"]) <= dom["radius"] * (1 + 1e-12) for x, y in pts)
        return all(dom["x"] <= x <= dom["x"] + dom["width"] and dom["y"] <= y <= dom["y"] + dom["height"]
                   for x, y in pts)

    def _geom25d(self) -> None:
        """2.5D sheets: the conductor sheet as a 3D solid of its thickness, holes drilled through it."""
        e = self.e
        holes, sheets = [], []
        for g in self.m.geometry:
            t, tag, P = g["type"], ident(g["name"]), (lambda k, g=g: self.p(g, k))
            if g.get("role") == "hole":
                sheet = next(s for s in self.m.geometry if s.get("thickness"))
                f = self._feat(tag, "Cylinder", g["name"] + " (via hole, through the sheet)")
                e.st(f'{f}.set("r", {q(P("radius"))})')
                e.st(f'{f}.set("h", {q("3*" + self.p(sheet, "thickness"))})')
                zlo = self.p(sheet, "z") + "-1.5*" + self.p(sheet, "thickness")
                e.st(f'{f}.set("pos", {e.S(P("x"), P("y"), zlo)})')
                holes.append(tag)
            elif t == "circle":
                f = self._feat(tag, "Cylinder", g["name"] + " (sheet)")
                e.st(f'{f}.set("r", {q(P("radius"))})')
                e.st(f'{f}.set("h", {q(P("thickness"))})')
                e.st(f'{f}.set("pos", {e.S(P("x"), P("y"), P("z") + "-" + P("thickness") + "/2")})')
                sheets.append(tag)
            elif t == "rectangle":
                f = self._feat(tag, "Block", g["name"] + " (sheet)")
                e.st(f'{f}.set("size", {e.S(P("width"), P("height"), P("thickness"))})')
                e.st(f'{f}.set("pos", {e.S(P("x"), P("y"), P("z") + "-" + P("thickness") + "/2")})')
                sheets.append(tag)
            else:
                raise ValueError(f"2.5D primitive {t}")
        if holes:
            f = self._feat("dif1", "Difference", "sheet minus via holes")
            e.st(f'{f}.selection("input").set({e.S(*sheets)})')
            e.st(f'{f}.selection("input2").set({e.S(*holes)})')

    def _geom3d(self) -> None:
        e, m = self.e, self.m
        corners: dict = {}
        for g in m.geometry:
            t, tag, P = g["type"], ident(g["name"]), (lambda k, g=g: self.p(g, k))
            if t == "box":
                if g.get("role") == "port" and m.physics == "magnetoquasistatic":
                    # split at mid-height: the interior face carries the gap feed
                    for k, z in (("_lo", P("z")), ("_hi", f"{P('z')}+{P('depth')}/2")):
                        f = self._feat(tag + k, "Block", g["name"] + " (port column, half)")
                        e.st(f'{f}.set("size", {e.S(P("width"), P("height"), P("depth") + "/2")})')
                        e.st(f'{f}.set("pos", {e.S(P("x"), P("y"), z)})')
                    continue
                f = self._feat(tag, "Block", g["name"])
                e.st(f'{f}.set("size", {e.S(P("width"), P("height"), P("depth"))})')
                e.st(f'{f}.set("pos", {e.S(P("x"), P("y"), P("z"))})')
            elif t == "cylinder":
                f = self._feat(tag, "Cylinder", g["name"])
                e.st(f'{f}.set("r", {q(P("radius"))})')
                e.st(f'{f}.set("h", {q(P("height"))})')
                e.st(f'{f}.set("pos", {e.S(P("x"), P("y"), P("z"))})')
            elif t == "wire":
                ax = [f"{P(k + '1')}-({P(k + '0')})" for k in "xyz"]
                length = "sqrt(" + "+".join(f"({a})^2" for a in ax) + ")"
                split = g is m.geometry[0] and m.physics == "magnetoquasistatic"
                if split:
                    # first side in two halves: the interior face at its middle carries the gap feed
                    mid = [f"({P(k + '0')}+{P(k + '1')})/2" for k in "xyz"]
                    for k, pos in (("_a", [P("x0"), P("y0"), P("z0")]), ("_b", mid)):
                        f = self._feat(tag + k, "Cylinder", g["name"] + " (half)")
                        e.st(f'{f}.set("r", {q(P("radius"))})')
                        e.st(f'{f}.set("h", {q(length + "/2")})')
                        e.st(f'{f}.set("pos", {e.S(*pos)})')
                        e.st(f'{f}.set("axistype", "cartesian")')
                        e.st(f'{f}.set("ax3", {e.S(*ax)})')
                else:
                    f = self._feat(tag, "Cylinder", g["name"] + " (round wire)")
                    e.st(f'{f}.set("r", {q(P("radius"))})')
                    e.st(f'{f}.set("h", {q(length)})')
                    e.st(f'{f}.set("pos", {e.S(P("x0"), P("y0"), P("z0"))})')
                    e.st(f'{f}.set("axistype", "cartesian")')
                    e.st(f'{f}.set("ax3", {e.S(*ax)})')
                for end in ("0", "1"):
                    key = tuple(round(g[k + end], 12) for k in "xyz")
                    corners.setdefault(key, (g, end))
            elif t == "segment":
                pass                                       # edge-current filaments: one polygon below
            elif t == "circle_filament":
                f = self._feat("wp_" + tag, "WorkPlane", g["name"] + " plane")
                e.st(f'{f}.set("quickz", {q(P("z"))})')
                e.st(f'{f}.set("unite", {e.b(True)})')
                wp = f'{f}.geom()'
                e.st(f'{wp}.create("c1", "Circle")')
                e.st(f'{wp}.feature("c1").set("type", "curve")')
                e.st(f'{wp}.feature("c1").set("pos", {e.S(P("x"), P("y"))})')
                e.st(f'{wp}.feature("c1").set("r", {q(P("radius"))})')
            else:
                raise ValueError(f"3D primitive {t}")
        segs = [g for g in m.geometry if g["type"] == "segment"]
        if segs:
            f = self._feat("loop", "Polygon", "closed filament loop " + ", ".join(s["name"] for s in segs))
            e.st(f'{f}.set("type", "closed")')
            for k in "xyz":
                e.st(f'{f}.set({q(k)}, {q(" ".join(self.p(s, k + "0") for s in segs))})')
        if any(g["type"] == "wire" for g in m.geometry):
            e.c("spheres at the wire corners give a smooth elbow (no overlap gaps between the straight sides)")
            for i, (key, (g, end)) in enumerate(corners.items()):
                f = self._feat(f"corner{i + 1}", "Sphere", f"corner of {g['name']}")
                e.st(f'{f}.set("r", {q(self.p(g, "radius"))})')
                e.st(f'{f}.set("pos", {e.S(*(self.p(g, k + end) for k in "xyz"))})')
        if not any(g.get("role") == "domain" for g in m.geometry):
            e.c("computational domain added for the field solution (the model's filament is in open space): an air")
            e.c("sphere 20 x the loop size; truncation error at the probes < 1e-4 (dipole decay)")
            size = max(max(abs(v) for g in m.geometry for k, v in g.items()
                           if k in ("x0", "x1", "y0", "y1", "radius") and isinstance(v, (int, float))), 1e-3)
            f = self._feat("air_sphere", "Sphere", "air")
            e.st(f'{f}.set("r", {num(20 * size)})')

    # ------------------------------------------------------------------ selections
    def selections(self) -> None:
        e, m = self.e, self.m
        e.c("---- selections (by bounding box of each model primitive) --------------------------------")
        e.st(f'{SEL}.create("sel_all", "Explicit")')
        e.st(f'{COMP}.selection("sel_all").all()')
        e.st(f'{SEL}.create("sel_outer", "Adjacent")')
        e.st(f'{COMP}.selection("sel_outer").label("exterior boundaries")')
        e.st(f'{COMP}.selection("sel_outer").set("input", {e.S("sel_all")})')
        e.st(f'{COMP}.selection("sel_outer").set("exterior", {e.b(True)})')
        e.st(f'{COMP}.selection("sel_outer").set("interior", {e.b(False)})')
        bdim = 2 if self.dim3 else 1
        ddim = 3 if self.dim3 else 2
        for g in m.geometry:
            name = g["name"]
            role = g.get("role")
            if g["type"] in ("segment", "circle_filament") and m.physics == "magnetostatics":
                if g["type"] == "circle_filament":
                    # one selection per quadrant arc: COMSOL orients each edge on its own, so each arc gets its
                    # own edge current whose sign is set from the arc's tangent (see the physics section)
                    x0, y0, z0, r, d = g["x"], g["y"], g.get("z", 0.0), g["radius"], self.eps
                    quads = [(x0, y0, x0 + r, y0 + r), (x0 - r, y0, x0, y0 + r), (x0 - r, y0 - r, x0, y0),
                             (x0, y0 - r, x0 + r, y0)]
                    tags = [self.box_sel(f"sel_{ident(name)}_q{k}", 1, (a - d, b - d, z0 - d, c + d, f + d, z0 + d),
                                         label=f"{name} arc in quadrant {k} (edges)")
                            for k, (a, b, c, f) in enumerate(quads, 1)]
                    self.edge_groups += tags
                    self.sel[name] = tags[0]
                    continue
                bb = self.bbox(g, pad=self.eps)
                self.sel[name] = self.box_sel("sel_" + ident(name), 1, bb, label=name + " (edges)")
                self.edge_groups.append(self.sel[name])
                continue
            if role == "hole" or (role == "conductor" and m.physics == "electrostatics"):
                if m.dimension == "2.5d":
                    sheet = next(s for s in m.geometry if s.get("thickness"))
                    bb = self.bbox(g)
                    bb = (bb[0], bb[1], sheet["z"] - sheet["thickness"], bb[2], bb[3], sheet["z"] + sheet["thickness"])
                else:
                    bb = self.bbox(g)
                self.sel[name] = self.box_sel("sel_" + ident(name), bdim, bb, label=name + " (boundaries)")
            elif role in ("conductor", "dielectric", "port") or (role == "domain" and m.dimension != "2.5d"):
                if role == "domain":
                    continue                                       # the domain is everything (sel_all)
                bb = self.bbox(g)
                self.sel[name] = self.box_sel("sel_" + ident(name), ddim, bb, label=name + " (domain)")
        if m.dimension == "2.5d":
            sheet = next(s for s in m.geometry if s.get("thickness"))
            zt, zb = sheet["z"] + sheet["thickness"] / 2, sheet["z"] - sheet["thickness"] / 2
            big = 10 * max(abs(v) for s in m.geometry for k, v in s.items() if k in ("x", "y", "width", "height",
                                                                                    "radius")) + 1.0
            self.box_sel("sel_top", 2, (-big, -big, zt - self.eps, big, big, zt + self.eps), label="sheet top face")
            self.box_sel("sel_bottom", 2, (-big, -big, zb - self.eps, big, big, zb + self.eps), label="sheet bottom")
            rim = [x["target"] for x in m.excitations if x.get("target", "").endswith("_rim")]
            if rim:
                holes = [self.sel[g["name"]] for g in m.geometry if g.get("role") == "hole"]
                e.st(f'{SEL}.create("sel_rim", "Difference")')
                e.st(f'{COMP}.selection("sel_rim").label("outer rim of the sheet")')
                e.st(f'{COMP}.selection("sel_rim").set("entitydim", 2)')
                e.st(f'{COMP}.selection("sel_rim").set("add", {e.S("sel_outer")})')
                e.st(f'{COMP}.selection("sel_rim").set("subtract", {e.S("sel_top", "sel_bottom", *holes)})')
                self.sel[rim[0]] = "sel_rim"
        if m.physics == "magnetoquasistatic" and m.dimension == "3d":
            self._gap_selection()
        e.blank()

    def _gap_selection(self) -> None:
        m = self.m
        g0 = m.geometry[0]
        if g0["type"] == "wire":
            c = [(g0[k + "0"] + g0[k + "1"]) / 2 for k in "xyz"]
            ax = [g0[k + "1"] - g0[k + "0"] for k in "xyz"]
            r = g0["radius"] * 1.01
            d = self.eps
            bb = [c[i] - (d if abs(ax[i]) > 0 else r) for i in range(3)] + \
                 [c[i] + (d if abs(ax[i]) > 0 else r) for i in range(3)]
        else:
            port = next(g for g in m.geometry if g.get("role") == "port")
            zm = port["z"] + port["depth"] / 2
            bb = [port["x"] - self.eps, port["y"] - self.eps, zm - self.eps, port["x"] + port["width"] + self.eps,
                  port["y"] + port["height"] + self.eps, zm + self.eps]
        self.box_sel("sel_gap", 2, tuple(bb), label="gap-feed cut (interior face)")

    # ------------------------------------------------------------------ materials
    def materials(self) -> None:
        e, m = self.e, self.m
        e.c("---- materials -----------------------------------------------------------------------")
        used = {g.get("material") for g in m.geometry}
        # the port column of a 3D loop carries the coil current: it is copper in COMSOL (as in the tool and PyAEDT)
        port_cu = m.physics == "magnetoquasistatic" and self.dim3

        def prims_of(mat: dict) -> list[dict]:
            return [g for g in m.geometry if g.get("material") == mat["name"]
                    or (port_cu and mat["name"] == "copper" and g.get("role") == "port" and not g.get("material"))]

        def covers_all(mat: dict) -> bool:
            prims = prims_of(mat)
            return (mat["name"] == "air" or m.physics == "dc_conduction"
                    or (any(g.get("role") == "domain" for g in prims) and not self.sel.get(prims[0]["name"])))

        # COMSOL: a material lower in the Materials list overrides the ones above it on shared domains, so the
        # background material (all domains) is created first and the conductors / dielectrics after it
        ordered = sorted(m.materials, key=lambda mt: 0 if covers_all(mt) else 1)
        e.c("background material first: a material lower in the list overrides the ones above it")
        for mat in ordered:
            if mat["name"] not in used and not (mat["name"] == "air" and (self.dim3 or m.physics != "dc_conduction")):
                continue
            if m.physics == "electrostatics" and mat["name"] == "copper":
                continue                                           # conductors are holes (equipotential)
            if m.physics == "dc_conduction" and mat["name"] != "copper":
                continue
            if m.physics == "magnetostatics" and mat["name"] != "air":
                continue                                           # filaments are edges: no material domain
            tag = "mat_" + ident(mat["name"])
            M = f'{COMP}.material({q(tag)})'
            e.st(f'{COMP}.material().create({q(tag)}, "Common")')
            e.st(f'{M}.label({q(mat["name"])})')
            er = self.mat_param(mat, "er")
            if m.physics == "electrostatics" and mat["name"] != "air":
                er = "er_" + ident(mat["name"])                    # switched to 1 for C0
                e.st(f'model.param().set({q(er)}, {q(self.mat_param(mat, "er"))}, '
                     f'"relative permittivity in use (set to 1 for the C0 solve)")')
            e.st(f'{M}.propertyGroup("def").set("relpermittivity", {e.S(er)})')
            e.st(f'{M}.propertyGroup("def").set("electricconductivity", {e.S(self.mat_param(mat, "sigma"))})')
            e.st(f'{M}.propertyGroup("def").set("relpermeability", {e.S(self.mat_param(mat, "mur"))})')
            prims = prims_of(mat)
            if covers_all(mat):
                e.st(f'{M}.selection().all()')
            else:
                tags = [self.sel[g["name"]] for g in prims if g["name"] in self.sel]
                if len(tags) == 1:
                    e.st(f'{M}.selection().named({q(tags[0])})')
                else:
                    e.st(f'{SEL}.create({q("sel_" + tag)}, "Union")')
                    e.st(f'{COMP}.selection({q("sel_" + tag)}).set("entitydim", {3 if self.dim3 else 2})')
                    e.st(f'{COMP}.selection({q("sel_" + tag)}).set("input", {e.S(*tags)})')
                    e.st(f'{M}.selection().named({q("sel_" + tag)})')
        e.blank()

    # ------------------------------------------------------------------ physics
    def physics(self) -> None:
        e, m = self.e, self.m
        e.c("---- physics ---------------------------------------------------------------------------")
        getattr(self, "_phys_" + m.physics)()
        e.blank()

    def _target_sel(self, target: str) -> str:
        return self.sel.get(target) or "sel_" + ident(target)

    def _phys_electrostatics(self) -> None:
        e, m = self.e, self.m
        e.st(f'{PHYS}.create("es", "Electrostatics", "geom1")')
        ES = f'{COMP}.physics("es")'
        k = 0
        for x in m.excitations:
            k += 1
            if x["type"] == "open_boundary":
                e.c("open boundary: the outer boundary of the field domain at the tool's value (0 V)")
                e.st(f'{ES}.create("pot_outer", "ElectricPotential", 1)')
                e.st(f'{ES}.feature("pot_outer").selection().named("sel_outer")')
                e.st(f'{ES}.feature("pot_outer").set("V0", {q(self.exc_param(x))})')
        for x in m.excitations:
            if x["type"] == "ground":
                tag = "gnd_" + ident(x["target"])
                e.st(f'{ES}.create({q(tag)}, "Ground", 1)')
                e.st(f'{ES}.feature({q(tag)}).selection().named({q(self._target_sel(x["target"]))})')
            elif x["type"] in ("voltage", "terminal"):
                tag = "pot_" + ident(x["target"])
                e.st(f'{ES}.create({q(tag)}, "ElectricPotential", 1)')
                e.st(f'{ES}.feature({q(tag)}).label({q(x["target"] + " potential")})')
                e.st(f'{ES}.feature({q(tag)}).selection().named({q(self._target_sel(x["target"]))})')
                e.st(f'{ES}.feature({q(tag)}).set("V0", {q("Vset_" + ident(x["target"]))})')
                e.st(f'model.param().set({q("Vset_" + ident(x["target"]))}, {q(self.exc_param(x))}, '
                     f'"potential in use (switched per excitation)")')
        e.st(f'{COMP}.cpl().create("intop_all", "Integration")')
        e.st(f'{COMP}.cpl("intop_all").selection().all()')
        for pr in m.probes:
            if pr["type"] == "boundary_max":
                e.st(f'{COMP}.cpl().create("maxop_peak", "Maximum")')
                e.st(f'{COMP}.cpl("maxop_peak").selection().geom("geom1", 1)')
                e.st(f'{COMP}.cpl("maxop_peak").selection().named({q(self._target_sel(pr["target"]))})')

    def _phys_dc_conduction(self) -> None:
        e, m = self.e, self.m
        e.st(f'{PHYS}.create("ec", "ConductiveMedia", "geom1")')
        EC = f'{COMP}.physics("ec")'
        for x in m.excitations:
            sel = self._target_sel(x["target"])
            if x["type"] == "current":
                tag = "term_" + ident(x["target"])
                e.st(f'{EC}.create({q(tag)}, "Terminal", 2)')
                e.st(f'{EC}.feature({q(tag)}).label({q(x["target"] + ": current terminal")})')
                e.st(f'{EC}.feature({q(tag)}).selection().named({q(sel)})')
                e.st(f'{EC}.feature({q(tag)}).set("TerminalType", "Current")')
                e.st(f'{EC}.feature({q(tag)}).set("I0", {q(self.exc_param(x))})')
            elif x["type"] == "ground":
                tag = "gnd_" + ident(x["target"])
                e.st(f'{EC}.create({q(tag)}, "Ground", 2)')
                e.st(f'{EC}.feature({q(tag)}).selection().named({q(sel)})')
        for x in m.excitations:
            if x["type"] == "current":
                tag = "ave_" + ident(x["target"])
                e.st(f'{COMP}.cpl().create({q(tag)}, "Average")')
                e.st(f'{COMP}.cpl({q(tag)}).selection().geom("geom1", 2)')
                e.st(f'{COMP}.cpl({q(tag)}).selection().named({q(self._target_sel(x["target"]))})')

    def _phys_magnetoquasistatic(self) -> None:
        e, m = self.e, self.m
        e.st(f'{PHYS}.create("mf", "InductionCurrents", "geom1")')
        MF = f'{COMP}.physics("mf")'
        ddim = 3 if self.dim3 else 2
        if self.dim3:
            e.c("single-turn coil over all copper, excited by a gap feed on an interior cut: the current closes")
            e.c("through the loop, as in the tool's model")
            cu = [self.sel[g["name"]] for g in m.geometry if g.get("role") in ("conductor", "port") and g["name"] in self.sel]
            e.st(f'{SEL}.create("sel_copper", "Union")')
            e.st(f'{COMP}.selection("sel_copper").set("entitydim", 3)')
            e.st(f'{COMP}.selection("sel_copper").set("input", {e.S(*cu)})')
            x = next(x for x in m.excitations if x["type"] == "current")
            e.st(f'{MF}.create("coil1", "Coil", 3)')
            e.st(f'{MF}.feature("coil1").selection().named("sel_copper")')
            e.st(f'{MF}.feature("coil1").set("ConductorModel", "Single")')
            e.st(f'{MF}.feature("coil1").set("coilExcitation", "Current")')
            e.st(f'{MF}.feature("coil1").set("ICoil", {q(self.exc_param(x))})')
            e.st(f'{MF}.feature("coil1").create("gf1", "GapFeed", 2)')
            e.st(f'{MF}.feature("coil1").feature("gf1").selection().named("sel_gap")')
            e.st(f'{MF}.create("gfa1", "GaugeFixingA", 3)')
            e.st(f'{MF}.feature("gfa1").selection().all()')
        else:
            k = 0
            for x in m.excitations:
                if x["type"] != "current":
                    continue
                k += 1
                tag = f"coil{k}"
                e.st(f'{MF}.create({q(tag)}, "Coil", 2)')
                e.st(f'{MF}.feature({q(tag)}).label({q(x["target"] + ": solid conductor, total current")})')
                e.st(f'{MF}.feature({q(tag)}).selection().named({q(self._target_sel(x["target"]))})')
                e.st(f'{MF}.feature({q(tag)}).set("ConductorModel", "Single")')
                e.st(f'{MF}.feature({q(tag)}).set("coilExcitation", "Current")')
                e.st(f'{MF}.feature({q(tag)}).set("ICoil", {q(self.exc_param(x))})')
            loss = self._loss_targets()
            tags = [self._target_sel(t) for t in loss]
            e.st(f'{SEL}.create("sel_loss", "Union")')
            e.st(f'{COMP}.selection("sel_loss").label("conductors whose loss defines Rac/Rdc")')
            e.st(f'{COMP}.selection("sel_loss").set("entitydim", {ddim})')
            e.st(f'{COMP}.selection("sel_loss").set("input", {e.S(*tags)})')
            e.st(f'{COMP}.cpl().create("intop_loss", "Integration")')
            e.st(f'{COMP}.cpl("intop_loss").selection().named("sel_loss")')
        e.st(f'{COMP}.cpl().create("intop_all", "Integration")')
        e.st(f'{COMP}.cpl("intop_all").selection().all()')

    def _loss_targets(self) -> list[str]:
        how = " ".join(o.get("how", "") for o in self.m.outputs)
        cur = [x["target"] for x in self.m.excitations if x["type"] == "current"]
        if how.startswith("trace loss"):
            return cur[:1]
        return cur

    def _phys_magnetostatics(self) -> None:
        e, m = self.e, self.m
        e.st(f'{PHYS}.create("mf", "InductionCurrents", "geom1")')
        MF = f'{COMP}.physics("mf")'
        x = next(x for x in m.excitations if x["type"] == "current")
        Ip = self.exc_param(x)
        e.c("edge currents on the filament loop, one per side / quadrant arc: COMSOL runs an edge current along the")
        e.c("edge's own orientation (not the order the loop was drawn), so each edge group gets its own current")
        e.c("Ie_<edge> whose sign is set after a first solve from the integrated tangent (x-xc)*t1y-(y-yc)*t1x")
        e.c("(> 0: the edge runs counter-clockwise seen from +z) -- see solve_and_write")
        for k, tag in enumerate(self.edge_groups, 1):
            pn = "Ie_" + tag[4:]
            e.st(f'model.param().set({q(pn)}, {q(Ip)}, "edge current in use (sign from the edge orientation)")')
            e.st(f'{MF}.create("edc{k}", "EdgeCurrent", 1)')
            e.st(f'{MF}.feature("edc{k}").label({q(tag[4:] + " edge current")})')
            e.st(f'{MF}.feature("edc{k}").selection().named({q(tag)})')
            e.st(f'{MF}.feature("edc{k}").set("Ie", {q(pn)})')
            e.st(f'{COMP}.cpl().create("intop_e{k}", "Integration")')
            e.st(f'{COMP}.cpl("intop_e{k}").selection().geom("geom1", 1)')
            e.st(f'{COMP}.cpl("intop_e{k}").selection().named({q(tag)})')
        e.st(f'{SEL}.create("sel_filament", "Union")')
        e.st(f'{COMP}.selection("sel_filament").set("entitydim", 1)')
        e.st(f'{COMP}.selection("sel_filament").set("input", {e.S(*self.edge_groups)})')
        self.sel["_filament"] = "sel_filament"

    def _phys_dc_conduction_3d(self) -> None:          # board regions use the same as 2.5D
        self._phys_dc_conduction()

    # ------------------------------------------------------------------ mesh
    def mesh(self) -> None:
        e, m = self.e, self.m
        e.c("---- mesh (scaled by the parameter mesh_scale) --------------------------------------------")
        if m.physics == "magnetoquasistatic" and m.frequency_hz:
            cu = next(mt for mt in m.materials if mt["name"] == "copper")
            e.st(f'model.param().set("delta", "sqrt(2/(2*pi*f0*mu0_const*{self.mat_param(cu, "sigma")}))", '
                 f'"skin depth (mu0_const: COMSOL built-in constant)")')
        e.st(f'{COMP}.mesh().create("mesh1")')
        if m.dimension == "2.5d":
            sheet = next(s for s in m.geometry if s.get("thickness"))
            hole = next((g for g in m.geometry if g.get("role") == "hole"), None)
            e.st(f'{MESH}.create("ftri1", "FreeTri")')
            e.st(f'{MESH}.feature("ftri1").selection().named("sel_top")')
            e.st(f'{MESH}.feature("ftri1").create("size1", "Size")')
            e.st(f'{MESH}.feature("ftri1").feature("size1").set("custom", "on")')
            e.st(f'{MESH}.feature("ftri1").feature("size1").set("hmaxactive", {e.b(True)})')
            ext = max(sheet.get("width", 0), 2 * sheet.get("radius", 0))
            e.st(f'{MESH}.feature("ftri1").feature("size1").set("hmax", {q(f"{num(ext / 100)}*mesh_scale")})')
            if hole is not None:
                e.st(f'{MESH}.feature("ftri1").feature("size1").set("hminactive", {e.b(True)})')
                e.st(f'{MESH}.feature("ftri1").feature("size1").set("hmin", '
                     f'{q(self.p(hole, "radius") + "/8*mesh_scale")})')
                e.st(f'{MESH}.feature("ftri1").feature("size1").set("hgradactive", {e.b(True)})')
                e.st(f'{MESH}.feature("ftri1").feature("size1").set("hgrad", "1.15")')
            e.st(f'{MESH}.create("swe1", "Sweep")')
            e.st(f'{MESH}.feature("swe1").create("dis1", "Distribution")')
            e.st(f'{MESH}.feature("swe1").feature("dis1").set("numelem", 2)')
        else:
            kind = "FreeTet" if self.dim3 else "FreeTri"
            skin = self._skin_plan()
            if skin and skin["thin"] and self.dim3:
                e.c(f"skin depth {num(skin['delta'] * 1e6)} um >= half the {num(skin['tmin'] * 1e6)} um copper: no "
                    "boundary layers; the thin copper is swept with 3 elements through its thickness (the free")
                e.c("tetrahedral mesh of the air next to it gets pyramids on the quadrilateral faces)")
                e.st(f'{SEL}.create("sel_thin_cu", "Union")')
                e.st(f'{COMP}.selection("sel_thin_cu").label("thin copper (swept mesh)")')
                e.st(f'{COMP}.selection("sel_thin_cu").set("entitydim", 3)')
                e.st(f'{COMP}.selection("sel_thin_cu").set("input", {e.S(*skin["thin"])})')
                e.st(f'{MESH}.create("swe_cu", "Sweep")')
                e.st(f'{MESH}.feature("swe_cu").selection().geom("geom1", 3)')
                e.st(f'{MESH}.feature("swe_cu").selection().named("sel_thin_cu")')
                e.st(f'{MESH}.feature("swe_cu").create("size1", "Size")')
                e.st(f'{MESH}.feature("swe_cu").feature("size1").set("custom", "on")')
                e.st(f'{MESH}.feature("swe_cu").feature("size1").set("hmaxactive", {e.b(True)})')
                e.st(f'{MESH}.feature("swe_cu").feature("size1").set("hmax", {q(skin["inplane"] + "*mesh_scale")})')
                e.st(f'{MESH}.feature("swe_cu").create("dis1", "Distribution")')
                ne = ("Math.max(3, (int) Math.round(3 / meshScale))" if self.lang == "java"
                      else "max(3, round(3 / mesh_scale))")
                e.st(f'{MESH}.feature("swe_cu").feature("dis1").set("numelem", {ne})')
            e.st(f'{MESH}.create("fm1", {q(kind)})')
            e.st(f'{MESH}.feature("size").set("hauto", 2)')
            hmin, sel, dim = self._mesh_focus()
            if sel:
                e.st(f'{MESH}.feature("fm1").create("size1", "Size")')
                e.st(f'{MESH}.feature("fm1").feature("size1").selection().geom("geom1", {dim})')
                e.st(f'{MESH}.feature("fm1").feature("size1").selection().named({q(sel)})')
                e.st(f'{MESH}.feature("fm1").feature("size1").set("custom", "on")')
                e.st(f'{MESH}.feature("fm1").feature("size1").set("hmaxactive", {e.b(True)})')
                e.st(f'{MESH}.feature("fm1").feature("size1").set("hmax", {q(f"{hmin}*mesh_scale")})')
            if skin and not skin["bl"] and not self.dim3:
                e.c(f"skin depth {num(skin['delta'] * 1e6)} um >= half the {num(skin['tmin'] * 1e6)} um copper: no "
                    "boundary layers; conductor elements <= min(t/3, delta/2) (at least 3 through the thickness)")
                e.st(f'{SEL}.create("sel_cond_mesh", "Union")')
                e.st(f'{COMP}.selection("sel_cond_mesh").set("entitydim", 2)')
                e.st(f'{COMP}.selection("sel_cond_mesh").set("input", {e.S(*skin["conductors"])})')
                e.st(f'{MESH}.feature("fm1").create("size_cu", "Size")')
                e.st(f'{MESH}.feature("fm1").feature("size_cu").selection().geom("geom1", 2)')
                e.st(f'{MESH}.feature("fm1").feature("size_cu").selection().named("sel_cond_mesh")')
                e.st(f'{MESH}.feature("fm1").feature("size_cu").set("custom", "on")')
                e.st(f'{MESH}.feature("fm1").feature("size_cu").set("hmaxactive", {e.b(True)})')
                e.st(f'{MESH}.feature("fm1").feature("size_cu").set("hmax", '
                     f'{q("min(" + skin["tmin_expr"] + "/3, delta/2)*mesh_scale")})')
            if skin and skin["bl"]:
                e.c("boundary layers resolve the skin depth delta = sqrt(2 / (2 pi f0 mu0 sigma)) "
                    "(delta < half the smallest conductor dimension)")
                e.st(f'{MESH}.create("bl1", "BndLayer")')
                e.st(f'{MESH}.feature("bl1").create("blp1", "BndLayerProp")')
                bsel = "sel_copper" if self.dim3 else "sel_loss"
                e.st(f'{SEL}.create("sel_copper_bnd", "Adjacent")')
                e.st(f'{COMP}.selection("sel_copper_bnd").label("conductor boundaries (boundary layers)")')
                e.st(f'{COMP}.selection("sel_copper_bnd").set("input", {e.S(bsel)})')
                e.st(f'{MESH}.feature("bl1").selection().named({q(bsel)})')
                e.st(f'{MESH}.feature("bl1").feature("blp1").selection().named({q("sel_copper_bnd")})')
                # 6 layers from delta/4 with the default stretching 1.2 are ~2.5 delta thick; fewer when that
                # would not fit in the conductor
                nl = 6 if 2.5 * skin["delta"] < 0.8 * skin["tmin"] else 4
                e.st(f'{MESH}.feature("bl1").feature("blp1").set("blnlayers", {nl})')
                e.st(f'{MESH}.feature("bl1").feature("blp1").set("blhminfact", 1)')
                e.st(f'{MESH}.feature("bl1").feature("blp1").set("blhmin", "delta/4*mesh_scale")')
        e.blank()

    def _skin_plan(self) -> dict | None:
        """Skin-depth meshing for eddy-current models: boundary layers only when delta is below half the smallest
        conductor dimension (else they would not fit in 35 um copper); otherwise thin copper is swept (3D) or
        sized to min(t/3, delta/2) (2D)."""
        m = self.m
        if m.physics != "magnetoquasistatic" or not m.frequency_hz:
            return None
        cu = next(mt for mt in m.materials if mt["name"] == "copper")
        delta = math.sqrt(2 / (2 * math.pi * m.frequency_hz * 4e-7 * math.pi * cu["sigma"]))
        conds = [g for g in m.geometry if g.get("role") in ("conductor", "port") and g["name"] in self.sel]
        sizes = []
        for g in conds:
            if g["type"] in ("wire", "circle", "cylinder"):
                sizes.append((g["radius"], self.p(g, "radius")))
            elif g["type"] == "box":
                sizes.append(min((g["depth"], self.p(g, "depth")), (g["height"], self.p(g, "height")),
                                 (g["width"], self.p(g, "width"))))
            elif g["type"] == "rectangle":
                sizes.append(min((g["height"], self.p(g, "height")), (g["width"], self.p(g, "width"))))
        tmin, tmin_expr = min(sizes)
        thin = [self.sel[g["name"]] for g in conds if g["type"] == "box" and g.get("role") == "conductor"
                and min(g["depth"], g["height"], g["width"]) < 2 * delta]
        bl = delta < tmin / 2
        inplane = min(self.p(g, "width") for g in conds if g["type"] == "box") + "/4" if thin else ""
        return {"delta": delta, "tmin": tmin, "tmin_expr": tmin_expr, "bl": bl, "thin": [] if bl else thin,
                "inplane": inplane, "conductors": [self.sel[g["name"]] for g in conds]}

    def _mesh_focus(self) -> tuple[str, str | None, int]:
        m = self.m
        if m.physics == "electrostatics":
            cond = [g for g in m.geometry if g.get("role") == "conductor" and g["type"] != "segment"]
            segs = [g for g in m.geometry if g["type"] == "segment" and g.get("role") == "conductor"]
            peak = next((p for p in m.probes if p["type"] == "boundary_max"), None)
            if peak is not None:
                g = next(g for g in m.geometry if g["name"] == peak["target"])
                r = self.p(g, "corner_radius") if g.get("corner_radius") else self.p(g, "radius")
                return f"{r}/10", self.sel[g["name"]], 1
            tgt = (cond or segs)[-1]
            size = (self.p(tgt, "height") + "/4") if tgt["type"] == "rectangle" else \
                f"abs({self.p(tgt, 'x1')}-({self.p(tgt, 'x0')}))/100"
            return size, self.sel[tgt["name"]], 1
        if m.physics == "magnetoquasistatic":
            if self.dim3:
                g = m.geometry[0]
                size = self.p(g, "radius") if g["type"] == "wire" else self.p(g, "width") + "/4"
                return size, "sel_copper", 3
            return "delta", "sel_loss", 2
        if m.physics == "magnetostatics":
            return "0.0005", self.sel["_filament"], 1
        return "1", None, 0

    # ------------------------------------------------------------------ study
    def study(self) -> None:
        e, m = self.e, self.m
        e.c("---- studies ---------------------------------------------------------------------------")
        e.st('model.study().create("std1")')
        e.st('model.study("std1").create("stat", "Stationary")')
        if m.physics == "magnetoquasistatic":
            e.st('model.study().create("std2")')
            e.st('model.study("std2").create("freq", "Frequency")')
            e.st('model.study("std2").feature("freq").set("plist", "f0")')
        e.blank()

    # ------------------------------------------------------------------ solve + evaluate
    def solve_and_write(self) -> None:
        getattr(self, "_eval_" + self.m.physics)()

    def _solve(self, std: str = "std1") -> None:
        self.e.st(f'model.study({q(std)}).run()')

    def _setp(self, name: str, expr: str) -> None:
        self.e.st(f'model.param().set({q(name)}, {q(expr)})')

    def _add(self, qty: str, unit: str, expr: str, loc: tuple | None = None) -> None:
        e = self.e
        if loc is None:
            e.st(f'add({q(qty)}, {q(unit)}, {expr})')
        else:
            e.st(f'add({q(qty)}, {q(unit)}, {expr}, {loc[0]}, {loc[1]}, {loc[2]})')

    def _finish(self) -> None:
        e = self.e
        if self.lang == "java":
            e.st('String version = model.getComsolVersion()')
            e.st(f'String meshInfo = "mesh1 " + {MESH}.getNumElem() + " elements"')
            e.st('writeCsv(version, meshInfo)')
        else:
            e.st('version = str(model.getComsolVersion())')
            e.st(f'mesh_info = "mesh1 " + str({MESH}.getNumElem()) + " elements"')
            e.st('write_csv(version, mesh_info)')

    def _evalg(self, var: str, tag: str, expr: str, unit: str, data: str = "dset1") -> None:
        fn = "evalGlobal" if self.lang == "java" else "eval_global"
        self.e.let(var, f'{fn}(model, {q(tag)}, {q(expr)}, {q(unit)}, {q(data)})')

    def _eval_electrostatics(self) -> None:
        e, m = self.e, self.m
        diel = [mt for mt in m.materials if mt["name"] not in ("air", "copper")
                and any(g.get("material") == mt["name"] for g in m.geometry)]
        volts = [x for x in m.excitations if x["type"] in ("voltage", "terminal")]
        terms = [x for x in m.excitations if x["type"] == "terminal"]
        qs = [o["quantity"] for o in m.outputs]
        peak = next((p for p in m.probes if p["type"] == "boundary_max"), None)
        if peak is not None:
            e.c("peak |E| on the conductor boundary and its location (Maximum operator)")
            self._solve()
            self._evalg("Epk", "gev_E", "maxop_peak(es.normE)", "V/m")
            self._evalg("Epk_x", "gev_Ex", "maxop_peak(es.normE, x)", "m")
            self._evalg("Epk_y", "gev_Ey", "maxop_peak(es.normE, y)", "m")
            self._add("E_peak", "V/m", "Epk", ("Epk_x", "Epk_y", "0.0"))
            self._finish()
            return
        cases = [("", diel)]
        if "eeff" in qs or "Z0_even" in qs:
            cases.append(("0", []))
        for sfx, use in cases:
            for mt in diel:
                self._setp("er_" + ident(mt["name"]), self.mat_param(mt, "er") if mt in use else "1")
            if sfx:
                e.c("C0: the same geometry with every dielectric at er = 1")
            if not terms:
                self._solve()
                self._evalg(f"C{sfx}", f"gev_C{sfx}", f"2*intop_all(es.We)/{self.exc_param(volts[0])}^2", "F/m")
            else:
                e.c("Maxwell capacitance matrix from three energy solves: W(1,0) = C11/2, W(0,1) = C22/2,")
                e.c("W(1,1) = (C11 + 2 C12 + C22)/2")
                t1, t2 = terms[0], terms[1]
                for tag, (a, b) in (("a", ("1", "0")), ("b", ("0", "1")), ("c", ("1", "1"))):
                    self._setp("Vset_" + ident(t1["target"]), f"{self.exc_param(t1)}*{a}")
                    self._setp("Vset_" + ident(t2["target"]), f"{self.exc_param(t2)}*{b}")
                    self._solve()
                    self._evalg(f"W{tag}{sfx}", f"gev_W{tag}{sfx}",
                                f"intop_all(es.We)/{self.exc_param(t1)}^2", "J/m")
                e.let(f"C11{sfx}", f"2*Wa{sfx}")
                e.let(f"C22{sfx}", f"2*Wb{sfx}")
                e.let(f"C12{sfx}", f"Wc{sfx} - Wa{sfx} - Wb{sfx}")
        if "Z0" in qs and "eeff" in qs:
            e.let("Z0", "1/(C_LIGHT*sqrt(C*C0))")
            self._add("Z0", "ohm", "Z0")
            self._add("eeff", "1", "C/C0")
        elif "Z0" in qs:
            mt = diel[0]
            e.c("homogeneous dielectric: Z0 = sqrt(er) / (c0 C)")
            e.let("er_used", f"{num(mt['er'])}")
            e.let("Z0", "sqrt(er_used)/(C_LIGHT*C)")
            self._add("Z0", "ohm", "Z0")
        if "Z0_even" in qs:
            e.c("L = mu0 eps0 inv(C0); even/odd modes C_e = C11 + C12, C_o = C11 - C12")
            e.let("det0", "C110*C220 - C120*C120")
            e.let("L11", "MU0*EPS0*C220/det0")
            e.let("L12", "-MU0*EPS0*C120/det0")
            e.let("Z0_even", "1/(C_LIGHT*sqrt((C11 + C12)*(C110 + C120)))")
            e.let("Z0_odd", "1/(C_LIGHT*sqrt((C11 - C12)*(C110 - C120)))")
            for qq, u, ex in (("Z0_even", "ohm", "Z0_even"), ("Z0_odd", "ohm", "Z0_odd"), ("C11", "F/m", "C11"),
                              ("C12", "F/m", "C12"), ("L11", "H/m", "L11"), ("L12", "H/m", "L12"),
                              ("NEXT", "1", "(L12/L11 - C12/C11)/4"), ("FEXT", "1", "-(L12/L11 + C12/C11)/2")):
                self._add(qq, u, ex)
        self._finish()

    def _probe_points(self, data: str) -> None:
        e = self.e
        fn = "evalPoint" if self.lang == "java" else "eval_point"
        pts = [p for p in self.m.probes if p["type"] == "point"]
        for i, p in enumerate(pts):
            expr = {"V": "V", "H": "mf.normH", "E": "es.normE", "J": "ec.normJ"}[p["quantity"]]
            unit = {"V": "V", "H": "A/m", "E": "V/m", "J": "A/m^2"}[p["quantity"]]
            zz = num(p["z"]) if self.dim3 else ("null" if self.lang == "java" else "None")
            e.let(f"p{i + 1}", f'{fn}(model, {q(f"cpt{i + 1}")}, {num(p["x"])}, {num(p["y"])}, {zz}, {q(expr)}, '
                               f'{q(unit)}, {q(data)})')
            self._add(p["name"], unit, f"p{i + 1}", (num(p["x"]), num(p["y"]), num(p["z"])))

    def _grid_export(self, data: str, sign: str = "1.0") -> None:
        e, m = self.e, self.m
        for g in [p for p in m.probes if p["type"] == "grid"]:
            fld = {"J": "J", "H": "H", "E": "E"}[g["quantity"]]
            pre = {"J": "ec", "H": "mf", "E": "es"}[g["quantity"]]
            unit = {"J": "A/m^2", "H": "A/m", "E": "V/m"}[g["quantity"]]
            xs = f"range({num(g['x0'])}, ({num(g['x1'])}-({num(g['x0'])}))/({g['nx']}-1), {num(g['x1'])})"
            ys = f"range({num(g['y0'])}, ({num(g['y1'])}-({num(g['y0'])}))/({g['ny']}-1), {num(g['y1'])})"
            zs = num(g["z"])
            e.c(f"{g['name']}: {g['nx']} x {g['ny']} grid at z = {g['z']:g} m; verify excludes points within "
                f"{g['exclude_within_m']:g} m of conductors")
            e.let(f"exclude_{ident(g['name'])}", num(g["exclude_within_m"]))
            exprs = e.S(*(f"{pre}.{fld}{c}" for c in "xyz"))
            units = e.S(unit, unit, unit)
            base = f"{m.id}_{fld}"
            if self.lang == "java":
                e.st('new File(OUT, "raw").mkdirs()')
                e.st(f'exportGrid(model, "data_{fld}", {q(data)}, {exprs}, {units}, {q(xs)}, {q(ys)}, {q(zs)}, '
                     f'new File(OUT, {q("raw/" + base + ".txt")}).getPath())')
                e.st(f'List<double[]> map_{fld} = txtToCsv(new File(OUT, {q("raw/" + base + ".txt")}).getPath(), '
                     f'new File(OUT, {q(base + ".csv")}).getPath(), {q(fld)}, {sign})')
            else:
                e.st('(OUT / "raw").mkdir(parents=True, exist_ok=True)')
                e.st(f'export_grid(model, "data_{fld}", {q(data)}, [{", ".join(q(f"{pre}.{fld}{c}") for c in "xyz")}], '
                     f'[{q(unit)}] * 3, {q(xs)}, {q(ys)}, {q(zs)}, OUT / "raw" / {q(base + ".txt")})')
                e.st(f'map_{fld} = txt_to_csv(OUT / "raw" / {q(base + ".txt")}, OUT / {q(base + ".csv")}, {q(fld)}, {sign})')

    def _eval_dc_conduction(self) -> None:
        e, m = self.e, self.m
        self._solve()
        qs = [o["quantity"] for o in m.outputs]
        if "R_dc" in qs:
            x = next(x for x in m.excitations if x["type"] == "current")
            self._evalg("Vin", "gev_V", f'ave_{ident(x["target"])}(V)', "V")
            e.c("R = mean potential of the current terminal / injected current")
            self._add("R_dc", "ohm", f"Vin/{num(x['value'])}")
        self._probe_points("dset1")
        self._grid_export("dset1")
        self._finish()

    def _eval_magnetoquasistatic(self) -> None:
        e, m = self.e, self.m
        x = next(x for x in m.excitations if x["type"] == "current")
        I = num(x["value"])
        if self.dim3:
            e.c("DC: L = 2 W / I^2;  f0: L = 4 <W> / |I|^2 (time-average energy, peak phasor current)")
            self._solve("std1")
            self._evalg("Wdc", "gev_Wdc", "intop_all(mf.Wm)", "J", "dset1")
            self._solve("std2")
            self._evalg("Wac", "gev_Wac", "intop_all(mf.Wm)", "J", "dset2")
            qac = "L_1MHz" if abs((m.frequency_hz or 0) - 1e6) < 1 else f"L_{m.frequency_hz:g}Hz"
            e.let("Ldc", f"2*Wdc/({I}*{I})")
            e.let("Lac", f"4*Wac/({I}*{I})")
            self._add("L_dc", "H", "Ldc")
            self._add(qac, "H", "Lac")
            e.c("consistency check: COMSOL's coil inductance next to the energy-based value")
            fn = "addCoilInductance" if self.lang == "java" else "add_coil_inductance"
            e.st(f'{fn}(model, "L_dc", "dset1", Ldc)')
            e.st(f'{fn}(model, {q(qac)}, "dset2", Lac)')
        else:
            e.c("Rac/Rdc = 2 <Q_ac> / Q_dc (time-average loss at f0 with a peak current I vs the DC loss at I)")
            self._solve("std1")
            self._evalg("Qdc", "gev_Qdc", "intop_loss(mf.Qrh)", "W/m", "dset1")
            self._solve("std2")
            self._evalg("Qac", "gev_Qac", "intop_loss(mf.Qrh)", "W/m", "dset2")
            self._add("Rac_Rdc", "1", "2*Qac/Qdc")
        self._finish()

    def _loop_reference(self) -> tuple[float, float, bool, float]:
        """Loop centre, orientation (True: counter-clockwise seen from +z) and the exact Biot-Savart Hz at the
        centre probe height, for the post-solve check."""
        import numpy as np
        from ...solvers.biot_savart import polygon_field
        m = self.m
        I = next(x for x in m.excitations if x["type"] == "current")["value"]
        zp = m.probes[0]["z"]
        circ = next((g for g in m.geometry if g["type"] == "circle_filament"), None)
        if circ is not None:
            r, dz = circ["radius"], zp - circ.get("z", 0.0)
            return circ["x"], circ["y"], True, I * r * r / (2 * (r * r + dz * dz) ** 1.5)
        segs = [g for g in m.geometry if g["type"] == "segment"]
        pts = [(g["x0"], g["y0"], g.get("z0", 0.0)) for g in segs]
        cx, cy = sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)
        area = sum(g["x0"] * g["y1"] - g["x1"] * g["y0"] for g in segs) / 2
        hz = float(polygon_field(pts, I, np.array([[cx, cy, zp]]))[0, 2])
        return cx, cy, area > 0, hz

    def _eval_magnetostatics(self) -> None:
        e, m = self.e, self.m
        cx, cy, ccw, hz_bs = self._loop_reference()
        zp = m.probes[0]["z"]
        Ip = self.exc_param(next(x for x in m.excitations if x["type"] == "current"))
        e.c("pass 1: solve, then read each edge group's orientation from its integrated tangent and set the sign of")
        e.c(f"its current so that the whole loop runs {'counter-' if ccw else ''}clockwise seen from +z (as in the model)")
        self._solve()
        for k, tag in enumerate(self.edge_groups, 1):
            pn = "Ie_" + tag[4:]
            self._evalg(f"tan{k}", f"gev_tan{k}", f"intop_e{k}((x-({num(cx)}))*t1y-(y-({num(cy)}))*t1x)", "m^2",
                        "dset1")
            good = f"tan{k} > 0" if ccw else f"tan{k} < 0"
            e.raw(f'model.param().set("{pn}", {good} ? "{Ip}" : "-{Ip}");\n'
                  f'System.out.println("{pn}: edge oriented " + (tan{k} > 0 ? "counter-clockwise" : "clockwise") '
                  f'+ ", current sign " + ({good} ? "+" : "-"));',
                  f'model.param().set("{pn}", "{Ip}" if {good} else "-{Ip}")\n'
                  f'print("{pn}: edge oriented", "counter-clockwise" if tan{k} > 0 else "clockwise", '
                  f'"-> current sign", "+" if {good} else "-")')
        e.c("pass 2: the solve with consistent edge currents")
        self._solve()
        fn = "evalPoint" if self.lang == "java" else "eval_point"
        e.c("check: Hz at the loop centre against the closed-form Biot-Savart value of the model (computed by")
        e.c("pcb-em-sim at export); more than 1 % off means the edge currents, the air sphere or the mesh are wrong")
        e.let("hz_centre", f'{fn}(model, "cpt_sign", {num(cx)}, {num(cy)}, {num(zp)}, "mf.Hz", "A/m", "dset1")')
        e.let("hz_bs", num(hz_bs))
        e.raw(f'double hzDev = Math.abs(hz_centre - hz_bs) / Math.abs(hz_bs);\n'
              f'System.out.println("H check: Hz at (" + {num(cx)} + ", " + {num(cy)} + ", " + {num(zp)} + ") = " '
              f'+ hz_centre + " A/m, Biot-Savart " + hz_bs + " A/m (" + (100 * hzDev) + " %)");\n'
              f'if (hzDev > 0.01) System.out.println("WARNING: more than 1 % from Biot-Savart: check the edge-current '
              f'signs printed above, the air sphere and the mesh before trusting these numbers");',
              f'hz_dev = abs(hz_centre - hz_bs) / abs(hz_bs)\n'
              f'print(f"H check: Hz at ({num(cx)}, {num(cy)}, {num(zp)}) = {{hz_centre:.6g}} A/m, Biot-Savart '
              f'{{hz_bs:.6g}} A/m ({{100 * hz_dev:.2f}} %)")\n'
              f'if hz_dev > 0.01:\n'
              f'    print("WARNING: more than 1 % from Biot-Savart: check the edge-current signs printed above, the air '
              f'sphere and the mesh before trusting these numbers")')
        e.c("with consistent edge currents the sign is +1; kept as a guard for the exported vector map")
        e.let("sign", "hz_centre * hz_bs >= 0 ? 1.0 : -1.0" if self.lang == "java" else
              "1.0 if hz_centre * hz_bs >= 0 else -1.0")
        self._probe_points("dset1")
        grids = [p for p in m.probes if p["type"] == "grid"]
        self._grid_export("dset1", "sign")
        if grids and any(o["quantity"] == "H_peak" for o in m.outputs):
            e.c("H_peak: max |H| over the exported map grid, with its location")
            if self.lang == "java":
                e.raw("""double hpk = -1.0; double[] hloc = new double[3];
for (double[] r : map_H) {
    double h = Math.sqrt(r[3] * r[3] + r[4] * r[4] + r[5] * r[5]);
    if (h > hpk) { hpk = h; hloc[0] = r[0]; hloc[1] = r[1]; hloc[2] = r[2]; }
}
add("H_peak", "A/m", hpk, hloc[0], hloc[1], hloc[2]);""", "")
            else:
                e.raw("", """best = max(map_H, key=lambda r: r[3] ** 2 + r[4] ** 2 + r[5] ** 2)
add("H_peak", "A/m", math.sqrt(best[3] ** 2 + best[4] ** 2 + best[5] ** 2), best[0], best[1], best[2])""")
        self._finish()

    # ------------------------------------------------------------------ assemble
    def render(self) -> str:
        e = self.e
        self.params()
        self.geometry()
        self.selections()
        self.materials()
        self.physics()
        self.mesh()
        self.study()
        body_build = e.lines
        e.lines = []
        self.solve_and_write()
        body_solve = e.lines
        if self.lang == "java":
            return (self.header() + "\n" + self.preamble_java_top() + "\n"
                    f"public class {self.cls} {{\n\n{self.java_helpers()}\n"
                    "    /** Build the model (geometry, selections, materials, physics, mesh, studies). */\n"
                    "    public static Model build(double meshScale) {\n"
                    '        Model model = ModelUtil.create("Model");\n'
                    f'        model.modelPath(new File(".").getAbsolutePath());\n'
                    + "\n".join(body_build) + "\n"
                    '        model.param().set("mesh_scale", Double.toString(meshScale));\n'
                    "        return model;\n    }\n\n"
                    "    /** Solve, evaluate and write refs/<id>.csv (+ maps). */\n"
                    "    public static void solveAndWrite(Model model) throws IOException {\n"
                    + "\n".join(body_solve) + "\n    }\n\n"
                    "    public static void main(String[] args) throws IOException {\n"
                    "        double meshScale = args.length > 0 ? Double.parseDouble(args[0]) : 1.0;\n"
                    "        OUT.mkdirs();\n"
                    "        Model model = build(meshScale);\n"
                    "        model.component(\"comp1\").mesh(\"mesh1\").run();\n"
                    "        solveAndWrite(model);\n"
                    f'        model.save(new File(OUT, BENCHMARK_ID + ".mph").getAbsolutePath());\n'
                    "    }\n}\n")
        ind = lambda ls: "\n".join(("    " + l) if l else "" for l in ls)  # noqa: E731
        return (self.header() + "\n" + self.preamble_python() + "\n\n"
                "def build(model, mesh_scale=1.0):\n"
                '    """Geometry, selections, materials, physics, mesh and studies (COMSOL Java API via MPh)."""\n'
                + ind(body_build) + "\n"
                '    model.param().set("mesh_scale", repr(float(mesh_scale)))\n'
                '    model.component("comp1").mesh("mesh1").run()\n\n\n'
                "def solve_and_write(model):\n"
                '    """Solve, evaluate and write refs/<id>.csv (+ maps) in the pcb-em-sim verify format."""\n'
                + ind(body_solve) + "\n\n\n"
                'if __name__ == "__main__":\n    main()\n')


def _is_region(m: ReferenceModel) -> bool:
    return (m.reference or {}).get("kind") == "board_region"


def render_mph(m: ReferenceModel) -> str:
    """The MPh (Python) script for ``m``."""
    if _is_region(m):
        from .region import render_region_comsol
        return render_region_comsol(m, "python")
    return ComsolScript(m, "python").render()


def render_java(m: ReferenceModel) -> str:
    """The COMSOL Java file (comsolbatch) for ``m``."""
    if _is_region(m):
        from .region import render_region_comsol
        return render_region_comsol(m, "java")
    return ComsolScript(m, "java").render()
