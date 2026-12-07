# pcb-em-sim

Tiered PCB electromagnetic field simulator with a local web UI. Full documentation arrives with job J9.

## Install (conda environment, macOS arm64 / Linux)

See `docs/design/dependencies.md` and `environment.yml`.

## Datasheet extraction (`pcb-em-sim datasheets`)

```sh
~/opt/envs/pcbem/bin/python -m pcb_em_sim datasheets examples/datasheets \
    --board examples/boards/mppt-2420-hc/mppt-2420-hc.kicad_pcb \
    --out run/ --html run/datasheet_review.html
```

- pdfplumber reads the text, words (with boxes) and tables of every page; no PyMuPDF, marker or OCR.
- Table rows are read by column position (MIN/TYP/MAX/UNIT headers), text by unit-aware patterns
  (`4 V to 60 V`, `up to 600 mA`, `15-ns rise and fall times`, `1.4-A sink / 1.3-A source`).
- Canonical parameters: `f_sw t_rise t_fall t_prop i_peak_source i_peak_sink i_out_max i_limit v_in_min v_in_max
  v_out v_fb v_supply_min v_supply_max`, plus pin-function tables and sections (layout guidelines, pin functions,
  electrical/switching characteristics, recommended operating conditions) with pages.
- Every value records file, 1-based page, bbox in PDF points, matched text, method and confidence
  (table 0.90 > labelled line 0.80 > free text 0.65, raised when several pages agree, lowered by conflicts).
- With `--board`, each datasheet is matched to the footprint values: LMR16006X on the board makes 700 kHz the
  accepted f_sw while LMR16006Y's 2.1 MHz stays listed as another variant. Board ICs without a datasheet are listed
  as assumptions (switch-node ICs such as TX4138 get flagged default values).
- Values below `--threshold` (0.8) are written to `run/datasheet_overrides.yaml` with `status: needs_review`. Set
  `status: confirmed` or `status: overridden` with a new `value` and pass the file back with `--overrides FILE`
  (also accepted by `analyse`); overridden values keep their page/text provenance and `original_value`.
- `--html FILE` writes a self-contained review page: each value next to a crop of its PDF page with the match
  outlined (example: `docs/datasheets/datasheet_review.html`).
- Optional: with `ANTHROPIC_API_KEY` set, Claude (`claude-opus-5-5`, override with `PCBEM_LLM_MODEL`) reads the PDF
  with citations and proposes values the patterns missed. A proposal is kept only if its cited text matches
  pdfplumber's text of that page (whitespace-normalised) and contains the proposed number; it is then located on the
  page for a bbox and always needs review. `--no-llm` disables the layer. The LLM never supplies a number that is
  not printed in the PDF.
- Speed (Apple M3): the three example datasheets (87 pages) take 8.3 s cold; unchanged PDFs are reused from the
  extraction cache (`~/.cache/pcb-em-sim/datasheets`, keyed by PDF hash and extractor version; `--no-cache` to skip).
- Missing values are never silent: edge times a regulator datasheet does not state, the PWM frequency of a gate
  driver (set by the controller) and the key values of switch-node ICs without a datasheet are written to the
  overrides file with `status: default` and listed as assumptions; replace them with `status: overridden`.
