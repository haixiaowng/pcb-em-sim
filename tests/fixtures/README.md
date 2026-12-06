# Import test fixtures

Exported by job J2 on 2026-12-06 with **KiCad 9.0.9** (`kicad-cli` from the official macOS dmg,
`kicad-unified-universal-9.0.9.dmg`, GitHub release KiCad/kicad-source-mirror 9.0.9, run from the mounted
image, not installed) from the pinned example boards in `examples/boards/` (see `examples/SOURCES.md`).
The boards' licences apply: LibreSolar MPPT 2420 HC CERN-OHL-W-2.0, Olimex ESP32-PoE rev M1 Apache-2.0.
KiCad is not a runtime dependency of pcb-em-sim.

| File | Content | Command |
|---|---|---|
| `mppt-2420-hc_kicad9.zip` | the MPPT board re-saved in KiCad 9 format (version 20241229, new layer ids, user layer names) | KiCad's bundled Python: `pcbnew.SaveBoard(out, pcbnew.LoadBoard("mppt-2420-hc.kicad_pcb"))` |
| `mppt-2420-hc_gerbers.zip` | 4 copper layers, Edge.Cuts, masks, PTH/NPTH Excellon and the `.gbrjob` (X2 attributes and netlist attributes on) | `kicad-cli pcb export gerbers`, `kicad-cli pcb export drill --excellon-separate-th` |
| `esp32-poe-m1_gerbers_nox2.zip` | ESP32 copper + Edge.Cuts **without** X2/netlist attributes, one mixed drill file, `.gbrjob` | `kicad-cli pcb export gerbers --no-x2 --no-netlist -l F.Cu,In1.Cu,In2.Cu,B.Cu,Edge.Cuts`, `kicad-cli pcb export drill` |
| `mppt-2420-hc_odb.tgz`, `esp32-poe-m1_odb.tgz` | ODB++ 8.1 jobs | `kicad-cli pcb export odb --compression tgz --precision 4` |
| `mppt-2420-hc_ipc2581.zip`, `esp32-poe-m1_ipc2581.zip` | IPC-2581 rev C XML (zipped) | `kicad-cli pcb export ipc2581` |

Expected facts (checked by `tests/unit/test_import_formats.py`): every format gives the same layer count,
board size, named-net count (where the format has nets), via count and copper area per layer as the
KiCad import of the source board (within 0.1 %; 1 % is the tolerance).
KiCad 9 converts the MPPT board's KiCad-5 zone fills (stroked with `min_thickness`) on load, so these
fixtures also check the importer's handling of the old fill format.
