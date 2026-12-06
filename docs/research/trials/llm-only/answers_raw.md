# Raw LLM-alone answers (verbatim), 2026-12-06

Method: three fresh Claude Code sub-agents (model aliases opus, sonnet, haiku; i.e. Claude Opus 5.5,
Sonnet 5.5, Haiku 5.5), each given questions.md verbatim with the instruction to call no tools, write no
code and no step-by-step working. ANTHROPIC_API_KEY was not set on this machine, so the Anthropic API could
not be called directly. All three agents reported 0 tool uses. Note: despite the instruction, the models
quoted formulas in their one-line justifications (i.e. they did mental arithmetic); this is recorded as-is.

## Opus (tool_uses 0, 35.6 s)
Q1: 50.5 ohm — Hammerstad-Jensen with w/h = 1.875 gives about 50.8 ohm; the 35 um copper lowers it slightly.
Q2: 3.32 — Hammerstad eps_eff = (er+1)/2 + (er-1)/2·(1+12h/w)^-0.5 gives about 3.33, and copper thickness nudges it down a little.
Q3: 42.1 ohm — Cohn's exact elliptic-integral result for w/b = 0.5 is about 88 ohm in air, divided by sqrt(4.4).
Q4: 38.5 nH — Grover's rectangular-loop formula with a = 20 mm, b = 10 mm, r = 0.25 mm and no internal inductance term.
Q5: 0.80 kV/mm — The exact two-wire solution with acosh(3) and equivalent line charges at ±1.414 mm gives about 802 V/mm on the facing surfaces.
Q6: 35.8 A/m — On-axis field H = I·a²/(2(a²+z²)^1.5) with a = 10 mm and z = 5 mm.
Q7: 36.4 A/m — Biot-Savart for a rectangle at its centre axis: H = (I/π)·ab/sqrt(a²+b²+z²)·[1/(a²+z²) + 1/(b²+z²)], using half-sides a = 10 mm and b = 5 mm.
Q8: 197 milliohm — R = ρL/(w·t) = 1.72e-8 × 0.1 / (0.25e-3 × 35e-6).
Q9: 4.0 — The skin depth is about 66 um at 1 MHz, so r/δ ≈ 7.6 and Rac/Rdc ≈ r/(2δ) + 0.25 ≈ 4.04.
Q10: 33 ohm — A Kirschning/Garg-Bahl odd-mode capacitance estimate: the 0.2 mm gap adds a lot of coupling capacitance, pulling Z0o well below the single-line 50.8 ohm. This is my least certain answer, roughly ±3 ohm.

## Sonnet (tool_uses 0, 7.1 s)
Q1: 50 ohm — W/h≈1.9 on FR-4 gives roughly 50 ohm by Hammerstad (thickness lowers it slightly, ~49).
Q2: 3.3 — eps_eff ≈ (5.4/2) + (3.4/2)/sqrt(1+12/1.875) ≈ 3.3 for W/h≈1.9.
Q3: 28 ohm — Cohn's formula for W/b=0.5 with eps_r 4.4 gives about 28 ohm (≈60 ohm in air, divided by 2.1).
Q4: 45 nH — Rectangular loop inductance formula, L=(μ0/π)[…], for 20x10 mm and a=0.25 mm gives about 45 nH.
Q5: 1.9 kV/mm — With a=0.5 mm and D=3 mm, the field is about V/(2a·acosh(D/2a)) ≈ 1000/(2·0.5·1.76)… and the peak surface field is about 1.9 kV/mm after the proximity factor.
Q6: 1.4e1 → 14 A/m — H = I·R²/(2(R²+z²)^1.5) = 100/(2·1397) mm⁻¹ ≈ 35.8 A/m·… = 35.8 A/m.
Q7: 33 A/m — For a 20x10 mm rectangle at 5 mm height, Biot-Savart summed over four sides gives roughly 33 A/m.
Q8: 0.2 ohm → 197 mohm — R=ρL/A=1.72e-8·0.1/(0.25e-3·35e-6)=1.72e-9/8.75e-9≈0.197 ohm = 197 mohm.
Q9: 3.9 — Skin depth at 1 MHz is ≈66 um, so with a=0.5 mm Rac/Rdc≈a/(2δ)+1/4≈3.9.
Q10: 38 ohm — For a pair with s/h≈0.125 and W/h≈1.9, the single-line 50 ohm odd-mode impedance drops to roughly 38 ohm.

## Haiku (tool_uses 0, 40.4 s)
Q1: 50 ohm — Hammerstad with W/h = 1.875 and eps_eff ≈ 3.3 gives about 50.8 ohm, trimmed slightly for 35 um copper.
Q2: 3.3 (dimensionless) — Hammerstad with W/h = 1.875 and eps_r = 4.4 gives about 3.33.
Q3: 45 ohm — Symmetric stripline with w/b = 0.5 and eps_r = 4.4 gives about 45 ohm from the IPC-style log formula.
Q4: 41 nH — Grover-style sum of self and mutual terms for the 20 x 10 mm loop with 0.25 mm wire radius gives about 41 nH.
Q5: 0.68 kV/mm — Two-wire capacitance with D/2a = 3 gives line charge, and summing the two conductors' surface fields gives about 680 V/mm.
Q6: 36 A/m — Axial field of a circular loop, I a² / (2(a² + z²)^{3/2}) with a = 10 mm and z = 5 mm, gives about 35.8 A/m.
Q7: 36 A/m — Biot-Savart sum over the four sides of the rectangle at 5 mm height gives about 36.4 A/m.
Q8: 197 milliohm — R = ρL/(wt) = 1.72e-8 × 0.1 / (0.25e-3 × 35e-6) ≈ 0.197 ohm.
Q9: 3.9 (dimensionless) — Skin depth at 1 MHz is about 66 um, so Rac/Rdc ≈ r/(2δ) + 1/4 ≈ 3.8 to 4.0 for a 0.5 mm radius.
Q10: 39 ohm — Tight coupling (s/h = 0.125, w/h ≈ 1.9) pulls the odd-mode impedance well below the ~50 ohm single-line value.
