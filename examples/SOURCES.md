# Example boards and datasheets (pinned test fixtures)

Downloaded by the planner (job 108) on 2026-12-06. These files are pinned: no job may change them.
Third-party copyright remains with the owners; they are kept here for internal testing only.

## Boards

| Folder | Board | Source | Commit | Licence | Facts read from the files |
|---|---|---|---|---|---|
| `boards/mppt-2420-hc/` | LibreSolar MPPT 2420 HC (primary) | https://github.com/LibreSolar/mppt-2420-hc (`kicad/mppt-2420-hc.kicad_pcb`) | b1c11fee826d40b0465eae3dd58a15a336be2d7c | CERN-OHL-W-2.0 (`LICENCE`) | KiCad 5.1.9 format (version 20171130); 4 copper layers named Top, GND, 3V3, Bottom; Edge.Cuts 100.0 x 100.0 mm; board thickness 1.6 mm; no `(stackup)` block (εr, tan δ and copper thickness are defaults); `(nets 100)` = 99 named nets + the unnamed net 0; 172 footprints; 282 vias; 1263 track segments; 38 zones. Regulators: LM5107 (half-bridge driver of the 20 A synchronous buck), LMR16006X (aux buck). No Gerbers in the repository. |
| `boards/esp32-poe-m1/` | Olimex ESP32-PoE rev M1 (second board) | https://github.com/OLIMEX/ESP32-POE (`HARDWARE/ESP32-PoE-hardware-revision-M1/`) | deb38a377d50eadb04ddc7118a17a5ae58b1ee53 | Apache-2.0 (`LICENSE`) | KiCad 7 format (version 20221018); 4 copper layers F.Cu, In1.Cu, In2.Cu, B.Cu; Edge.Cuts 28.0 x 80.0 mm; full `(stackup)` block (3 x 0.48 mm FR4, εr 4.5, tan δ 0.02, 35 µm copper); 119 named nets + net 0; 142 footprints; 233 vias. Regulators: TX4138 (PoE-side buck), TPS62A02A (3.3 V buck). Gerbers + Excellon exported by KiCad 7.0.9 on the same date (2025-02-21) as the board file, no `.gbrjob`. |

## Datasheets (manufacturer pages)

| File | Part | URL | Revision | SHA-256 |
|---|---|---|---|---|
| `datasheets/lm5107.pdf` | TI LM5107 | https://www.ti.com/lit/ds/symlink/lm5107.pdf | SNVS333F, Sept 2016 | e9af42449dfe522ce08e044c9506d086ba9926fcdf23663470ec10226d0ec1a4 |
| `datasheets/lmr16006.pdf` | TI LMR16006 | https://www.ti.com/lit/ds/symlink/lmr16006.pdf | SNVSA24, Oct 2014 | 6a7945205357cafb3ee494b0de099cc32ce1cb1fcd270d8b5c2e44490c098a2c |
| `datasheets/tps62a02a.pdf` | TI TPS62A02A | https://www.ti.com/lit/ds/symlink/tps62a02a.pdf | SLUSEG9E, June 2024 | cad0b23ab86368916991fc9bb2840df5f9b8013320eb8b62b28ae517e53f6518 |

The TX4138 has no manufacturer datasheet that could be downloaded; it is listed as "no datasheet" (an uncertain-value case for the tool).

Hand-recorded expected datasheet values (PDF page numbers, 1-based) are in `tests/functional/expected_datasheets.json`.
