# CFIZZ Agent visualization coverage

Updated 2026-12-11. This document describes the Agent catalogue, not the full
CFIZZ Python/CLI catalogue. Every render uses an allow-listed CFIZZ entrypoint.

## Supported catalogue

The Agent has **17 figure types**, comprising **8 direct selections**, **9
conversation workflows**, and **7 categories**.

| Category | Types |
| --- | --- |
| Basic Hi-C | `hic_triangle`, `hic_square` |
| Comparison | `hic_multi`, `hic_triangle_multi` |
| Compartment | `compartment`, `compartment_multi` |
| TAD | `tad_insulation`, `tad_multi` |
| Loop | `loop_heatmap`, `loop_integrated`, `loop_multi`, `loop_integrated_multi` |
| Tracks | `tracks_integrated`, `tracks_mixed` |
| Altered-feature visualization | `compartment_diff_region`, `tad_diff_region`, `loop_diff_region` |

The three Altered-feature views display precomputed regional results. Saddle,
pileup, APA and differential computation/classification are available through
CFIZZ CLI/Python, not through the Agent. Pure BigWig/GTF/BED figures use
`tracks_mixed`; Hi-C figures with additional tracks use `tracks_integrated`.

The two integrated Loop types use `quick_plot_integrated` with `n_tracks=0`.
Each Hi-C sample must have its own Loop input. Their default triangle ratio is
1.0; the second sample is flipped. The Loop-specific handoff requirement uses
alternating orientation for three or more samples. Individual layer flip edits
are forwarded to the renderer. General comparison presets instead default to
no flips for three or more samples.

Multi-sample Compartment accepts Hi-C plus one E1 table per sample. E1 identity
is matched to its sample, the E1 grid determines the compatible resolution,
and O/E arrays are computed and cached automatically. Users need not supply NPY
files. This also applies to `compartment_diff_region`.

## Parameters and presets

The current registry contains **90 editable definitions**. Counts refer to definitions, not the number of
instances across layers. The handoff estimate of approximately 87 predates the
export-format, integrated Loop triangle-ratio and shared-scale additions.

`GET /api/visualization-parameters?figure_type=loop_integrated_multi` returns
parameter templates. `GET /api/sessions/{session_id}/parameters` includes current
values, defaults, bounds and supported operations. Scientific parameter changes require confirmation.

Presets are available through chat (`publication_preset`, `comparison_preset`,
`loop_preset`) and applicable controls in the figure footer:

- Publication: all supported figure families use 14.5 cm plotting width plus
  1.5/2 cm margins (18 cm total), 6 pt fonts, 600 DPI, SVG and PDF export.
- Comparison: preserves region/resolution, shares numeric track axes by assay,
  and applies the two-sample triangular orientation where editable. Different
  histone marks are distinct assays; unknown assays remain independent.
- Loop: blue markers, alpha 0.6, marker size 12, and triangle ratio 1.0 where
  the selected workflow supports these settings.

Width, left/right margins and font controls are supported for all 17 figure
types. Gap controls are exposed for integrated layouts. Non-integrated figures
retain data limits and aspect ratios when their physical layout changes.
Vertical canvas space expands to fit axes and text; the requested plotting
width and horizontal margins remain exact. Raster and vector exports use the
same layout. Numeric track axis groups work in both integrated and standalone
track figures.

**Shared scales:** the heatmap scale switch is editable. Shared mode uses the
existing common limits; independent mode uses per-sample limits and a labeled
colorbar for each sample. Compartment keeps a common E1 axis even when heatmap
scales are independent. The comparison preset restores shared scales.

**Clipping diagnostics:** before saving, the renderer measures text bounds.
Horizontal clipping produces an actionable warning delivered through the
render worker, job API and UI. Small-margin notices remain early heuristics.

**Renderer extension:** on the user's follow-up request to finish the remaining
items, the implementation now extends CFIZZ rendering as well as the Agent.
The scoped `cfizz.viz.render_options.render_options` API carries presentation
settings without process-global monkeypatches. Calls outside that context
retain their previous defaults. This is an explicit scope expansion from the
handoff's original Agent-only proposal; it is not a benchmark-only adjustment.

## Language and data management

UI language is supplied on every chat request. Local edit replies describe
validated operations in that language; model prompts request the same language.
Version history provides an English display summary derived from the stored
revision, including older sessions. User text and custom labels are preserved.
Earlier conversation messages retain their original language.

At the user’s request, the right pane owns importing/managing sources,
choosing analysis files and showing compatible figures. The left Figure and
settings tab contains figure controls and dialogue settings; the duplicate
data-import entry and source summary have been removed.

English diagnostics cover upload, file inspection, parameter validation,
FigureSpec/FigurePatch validation, sample pairing, reference annotation and
render failures. Translation also applies to nested API diagnostics and
asynchronous job errors. Parameter descriptions are translated. Captured
paths, IDs, custom labels and external library messages are retained; unknown
third-party diagnostics are never replaced with a misleading generic error.
The 40-task benchmark is outside this modification audit.

## Verification of the remaining changes

- Full Agent regression: 263 tests and 41 subtests passed.
- Subsequent API, adapter, capability, intent, localization and presentation
  regression: 153 tests passed.
- Final font-preservation, renderer, adapter and integrated-gene checks:
  39 tests passed. Explicit per-track font settings survive global layout edits.
- Browser: shared-scale toggle rendered successfully, undo restored shared
  mode, and no JavaScript errors were observed.
- Bundled experimental inputs: two-sample integrated Loop and Compartment
  rendered SVG, PNG and PDF with independent heatmap scales.
- Compartment output was inspected after vertical-padding repair; no clipping
  warning remained. The E1 range remains shared.
- Source audit: explicit exception templates in the Agent web, adapter,
  dataset, reference, capability, parameter, session, inspection and patch
  modules, plus registered parameter descriptions, have English translations.

These are engineering regression checks, not the excluded 40-task benchmark.
