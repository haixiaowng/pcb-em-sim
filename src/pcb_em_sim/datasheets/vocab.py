"""Vocabulary of the canonical datasheet parameters and section kinds.

Each :class:`ParamSpec` says how a parameter is recognised: label keywords (regexes on lower-case text,
tolerant of missing spaces and hyphens), exclusion words that veto a label ("Input Voltage *Threshold*" is not
the input voltage range), table symbols (``fSW``, ``VIN``, ``VFB``), the physical dimension, and which
MIN/TYP/MAX column carries the value. The vocabulary is deliberately generic (it is what any power or
gate-driver datasheet uses), not tuned to particular datasheets.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

CANONICAL = ("f_sw", "t_rise", "t_fall", "t_prop", "i_peak_source", "i_peak_sink", "i_out_max", "i_limit",
             "v_in_min", "v_in_max", "v_out", "v_fb", "v_supply_min", "v_supply_max")

UNIT_OF_DIM = {"Hz": "Hz", "s": "s", "A": "A", "V": "V"}


def _kw(*phrases: str) -> list[re.Pattern]:
    """Compile phrases; a space in a phrase matches any run of spaces/hyphens, including none."""
    out = []
    for p in phrases:
        out.append(re.compile(p.replace(" ", r"[\s\-]*"), re.I))
    return out


@dataclass(frozen=True)
class ParamSpec:
    """How one parameter family is recognised."""

    name: str  # canonical name, or family name ("v_in") for range parameters
    dim: str  # Hz | s | A | V
    keywords: tuple[re.Pattern, ...]
    exclude: tuple[re.Pattern, ...] = ()
    symbols: tuple[re.Pattern, ...] = ()
    columns: tuple[str, ...] = ("typ",)  # preferred table column order for single-valued parameters
    ranged: bool = False  # True: MIN -> <name>_min, MAX -> <name>_max
    upto: bool = False  # "up to X" in text gives this parameter's value
    free_text: bool = True  # False: only tables and labelled lines (running text quotes example designs)


_COMMON_EXCL = _kw(r"temperature", r"thermal", r"esd", r"hbm", r"cdm")

SPECS: tuple[ParamSpec, ...] = (
    ParamSpec("i_peak_sink", "A",
              tuple(_kw(r"pull ?down current", r"sink(?:ing)? current", r"peak sink", r"sink peak")),
              tuple(_kw(r"leakage", r"pull ?down resist", r"quiescent")),
              columns=("typ", "nom", "value", "min")),
    ParamSpec("i_peak_source", "A",
              tuple(_kw(r"pull ?up current", r"sourc(?:e|ing) current", r"peak source", r"source peak")),
              tuple(_kw(r"leakage", r"pull ?up resist", r"quiescent", r"current source")),
              columns=("typ", "nom", "value", "min")),
    ParamSpec("t_prop", "s", tuple(_kw(r"propagation (?:delay|time)s?")),
              tuple(_kw(r"matching", r"mismatch", r"skew")), columns=("typ", "nom", "value", "max")),
    ParamSpec("t_rise", "s", tuple(_kw(r"rise time", r"rise (?:/|and|&) ?fall times?", r"rising time")),
              tuple(_kw(r"soft ?start", r"slew")), symbols=(re.compile(r"^t(r|rise|rc)$", re.I),),
              columns=("typ", "nom", "value", "max")),
    ParamSpec("t_fall", "s", tuple(_kw(r"fall time", r"rise (?:/|and|&) ?fall times?", r"falling time")),
              tuple(_kw(r"soft ?start", r"slew")), symbols=(re.compile(r"^t(f|fall|fc)$", re.I),),
              columns=("typ", "nom", "value", "max")),
    ParamSpec("i_limit", "A",
              tuple(_kw(r"current limit", r"over ?current (?:limit|threshold|protection)", r"switch current limit")),
              tuple(_kw(r"negative", r"reverse", r"hiccup", r"time", r"delay", r"accuracy", r"hysteresis", r"valley",
                        r"low ?side", r"sink")),
              symbols=(re.compile(r"^i\(?(lim|limit|cl|lim_hs|ocp|lim,?hs)\)?", re.I),),
              columns=("typ", "nom", "value", "min")),
    ParamSpec("f_sw", "Hz",
              tuple(_kw(r"switching frequenc", r"oscillator frequenc", r"operating frequenc",
                        r"frequency (?:is )?(?:fixed|set)")),
              tuple(_kw(r"foldback", r"spread", r"dither", r"sync", r"accuracy", r"modulation", r"jitter",
                        r"shift", r"minimum on", r"range")),
              symbols=(re.compile(r"^f\(?(sw|osc|s)\)?(\(\w+\))?$", re.I),), columns=("typ", "nom", "value")),
    ParamSpec("v_fb", "V",
              tuple(_kw(r"feedback (?:regulation )?voltage", r"reference voltage", r"feedback threshold")),
              tuple(_kw(r"accuracy", r"tolerance", r"leakage", r"current", r"hysteresis", r"over ?voltage",
                        r"under ?voltage", r"power ?good", r"protection", r"line regulation", r"load regulation")),
              symbols=(re.compile(r"^v\(?(fb|ref)\)?$", re.I),), columns=("typ", "nom", "value")),
    ParamSpec("v_in", "V",
              tuple(_kw(r"input (?:supply )?voltage(?: range)?", r"operating input voltage", r"input (?:operating )?range",
                        r"input voltage operating range", r"wide input")),
              tuple(_kw(r"threshold", r"uvlo", r"under ?voltage", r"over ?voltage", r"level", r"logic", r"hysteresis",
                        r"ripple", r"current", r"capacit", r"transient", r"leakage", r"ratio", r"ovp", r"rejection",
                        r"turn ?on", r"start ?up", r"rising", r"falling", r"high", r"low", r"\bin ?[+\u2212\-]",
                        r"enable", r"\ben\b", r"pin")),
              symbols=(re.compile(r"^v\(?in\)?$", re.I),), ranged=True),
    ParamSpec("v_supply", "V",
              tuple(_kw(r"supply voltage", r"supply range", r"bias voltage")),
              tuple(_kw(r"input", r"bootstrap", r"threshold", r"uvlo", r"under ?voltage", r"rejection", r"current",
                        r"rising", r"falling", r"hysteresis", r"quiescent", r"ripple")),
              symbols=(re.compile(r"^v\(?(dd|cc|bias|aux)\)?$", re.I),), ranged=True),
    ParamSpec("v_out", "V", tuple(_kw(r"output voltage")),
              tuple(_kw(r"level", r"accuracy", r"ripple", r"range", r"discharge", r"threshold", r"tolerance",
                        r"regulation", r"overshoot", r"undershoot", r"sense", r"adjust", r"low", r"high", r"drop",
                        r"transient", r"set ?point", r"ldo", r"vcc", r"internal", r"bias", r"reference")),
              columns=("typ", "nom", "value"), free_text=False),
    ParamSpec("i_out_max", "A",
              tuple(_kw(r"output current", r"load current", r"continuous current")),
              tuple(_kw(r"peak", r"short ?circuit", r"quiescent", r"shutdown", r"limit", r"leakage", r"sense",
                        r"reverse", r"discharge", r"offset", r"bias", r"error", r"accuracy", r"sink", r"source")),
              columns=("max", "value", "typ", "nom"), upto=True),
)
SPEC_BY_NAME = {s.name: s for s in SPECS}

#: datasheet sections that never carry the operating values (their numbers are limits or unrelated).
EXCLUDED_SECTIONS = {"absolute_maximum_ratings", "esd_ratings", "thermal_information", "revision_history",
                     "mechanical", "ordering", "typical_characteristics", "device_comparison"}

#: sections whose numbers describe an example design (chosen values), not the part's specification.
EXAMPLE_SECTIONS = {"application_information"}

#: section kinds recognised from headings (regex on the lower-case heading with spaces removed).
SECTION_KINDS: tuple[tuple[str, re.Pattern], ...] = tuple((k, re.compile(p)) for k, p in (
    ("layout_guidelines", r"layoutguideline|layoutconsideration|pcblayout(?!example)|layoutrecommendation"),
    ("layout_example", r"layoutexample"),
    ("pin_functions", r"pinfunction|pinconfiguration|pindescription|terminalfunction|pinassignment|pinout"),
    ("electrical_characteristics", r"electricalcharacteristic"),
    ("switching_characteristics", r"switchingcharacteristic"),
    ("timing_requirements", r"timingrequirement|timingcharacteristic"),
    ("recommended_operating_conditions", r"recommendedoperatingcondition"),
    ("absolute_maximum_ratings", r"absolutemaximum"),
    ("esd_ratings", r"esdrating|handlingrating"),
    ("thermal_information", r"thermalinformation|thermalcharacteristic"),
    ("typical_characteristics", r"typicalcharacteristic"),
    ("power_supply_recommendations", r"powersupplyrecommendation"),
    ("application_information", r"applicationinformation|applicationandimplementation|typicalapplication"),
    ("revision_history", r"revisionhistory|changesfromrevision"),
    ("device_comparison", r"devicecomparison|deviceoptions"),
    ("mechanical", r"mechanical|packaginginformation|packageoption|tapeandreel|packagematerial"),
    ("ordering", r"orderinginformation|orderableaddendum"),
))


def section_kind(title: str) -> str | None:
    """Kind of a section heading (``'11.1 Layout Guidelines'`` -> ``'layout_guidelines'``), else ``None``."""
    t = re.sub(r"[\s\-]+", "", title.lower())
    t = re.sub(r"^(table)?\d+(\.\d+)*[\-.:]?\d*\.?", "", t)
    for kind, rx in SECTION_KINDS:
        if rx.search(t):
            return kind
    return None


def match_label(label: str, symbol: str | None = None, window: tuple[int, int] | None = None
                ) -> list[tuple[ParamSpec, int, int, bool]]:
    """Parameters whose keywords match ``label`` (and are not vetoed). Returns ``(spec, start, end, by_symbol)``.

    ``window`` limits the exclusion check to ``(chars_before, chars_after)`` around the keyword (free text);
    ``None`` checks the whole label (table rows).
    """
    out = []
    low = label.lower()
    for spec in SPECS:
        hit = None
        for rx in spec.keywords:
            m = rx.search(low)
            if m:
                hit = m
                break
        if hit:
            if window is None:
                ctx = low
            else:
                ctx = low[max(0, hit.start() - window[0]):hit.end() + window[1]]
            if any(x.search(ctx) for x in spec.exclude) or any(x.search(ctx) for x in _COMMON_EXCL):
                continue
            out.append((spec, hit.start(), hit.end(), False))
        elif symbol and any(rx.match(symbol) for rx in spec.symbols):
            if any(x.search(low) for x in spec.exclude):
                continue
            out.append((spec, 0, 0, True))
    return out
