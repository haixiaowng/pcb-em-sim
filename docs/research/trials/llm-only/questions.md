# LLM-alone benchmark questions (posed verbatim, no tools allowed)

Instruction given to the model: "Answer each question with a single best numerical estimate and unit.
Do not use any tools, do not run code, and do not write out step-by-step calculations: give the number
you would quote from your knowledge and engineering judgement, then a one-line justification."

Q1. Microstrip on FR-4: trace width 3.0 mm, copper thickness 35 um, dielectric height 1.6 mm, relative permittivity 4.4, ground plane below, air above. What is the characteristic impedance Z0 (ohm, quasi-static)?
Q2. Same microstrip as Q1: what is the effective permittivity eps_eff (quasi-static)?
Q3. Symmetric stripline: zero-thickness strip of width 0.5 mm centred between two ground planes spaced 1.0 mm apart, dielectric relative permittivity 4.4 filling the space. What is Z0 (ohm)?
Q4. A rectangular loop of round copper wire, 20 mm x 10 mm (centre-line dimensions), wire diameter 0.5 mm, in air, high frequency so internal inductance is negligible. What is the loop's self-inductance (nH)?
Q5. Two long parallel round conductors in air, each 1.0 mm diameter, centre-to-centre spacing 3.0 mm, with 1000 V between them. What is the peak electric field strength on the conductor surfaces (kV/mm)?
Q6. A circular loop of thin wire, radius 10 mm, carries 1 A DC. What is the magnetic field strength H on the loop axis at a height of 5 mm above the plane of the loop (A/m)?
Q7. A rectangular loop of thin wire, 20 mm x 10 mm, carries 1 A DC. What is H at the point 5 mm directly above the centre of the loop (A/m)?
Q8. A PCB trace of 1 oz copper (35 um thick), 0.25 mm wide and 100 mm long, at 20 C (resistivity 1.72e-8 ohm m). What is its DC resistance (milliohm)?
Q9. A straight round copper wire, 1.0 mm diameter, resistivity 1.72e-8 ohm m, isolated (no proximity effect). What is the ratio of its AC resistance at 1 MHz to its DC resistance (Rac/Rdc)?
Q10. Edge-coupled microstrip pair on FR-4 (eps_r 4.4, h 1.6 mm), each trace 3.0 mm wide, 0.2 mm edge-to-edge gap, zero thickness. What is the odd-mode impedance Z0o (ohm)?
