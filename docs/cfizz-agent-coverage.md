# CFIZZ Agent visualization coverage

Updated 2026-12-16 for CFIZZ Agent 0.3.1 (API 20).

## Supported catalogue

The Agent has **14 figure types**, comprising **8 direct selections**, **6
conversation workflows**, and **6 categories**.

| Category | Types |
| --- | --- |
| Basic Hi-C | `hic_triangle`, `hic_square` |
| Comparison | `hic_multi`, `hic_triangle_multi` |
| Compartment | `compartment`, `compartment_multi` |
| TAD | `tad_insulation`, `tad_multi` |
| Loop | `loop_heatmap`, `loop_integrated`, `loop_multi`, `loop_integrated_multi` |
| Tracks | `tracks_integrated`, `tracks_mixed` |

The Agent has suspended the three differential region workflows. Existing
sessions can display saved exports. Use the multi-sample views to compare
a region manually. To call differential events and plot individual events,
run CFIZZ workflows `6_1` and `6_2` separately.

The two TAD views use `quick_plot_integrated` to overlay boundaries on
triangular heatmaps. Each sample has its own insulation table. The bin
width determines the heatmap resolution. The selected window must exist
in every table. Visible gene, interval and signal tracks appear below the
heatmaps. Confirm the displayed pairings on the right or reply “confirm
pairing” in chat. Changing the selected samples requires a fresh review.

Saddle, pileup and APA are available through the CFIZZ CLI or Python API.
Use `tracks_mixed` for BigWig/GTF/BED figures or `tracks_integrated` for tracks
alongside Hi-C.

The two integrated Loop types use `quick_plot_integrated` with `n_tracks=0`.
Each Hi-C sample must have its own Loop input. Their default triangle ratio is
1.0; the second sample is flipped. The Loop-specific handoff requirement uses
alternating orientation for three or more samples. Individual layer flip edits
are forwarded to the renderer. General comparison presets instead default to
no flips for three or more samples.

Multi-sample Compartment accepts Hi-C plus one E1 table per sample. E1 identity
is matched to its sample, the E1 grid determines the compatible resolution,
and O/E arrays are computed and cached automatically. Users need not supply NPY
files.

## Parameters and presets

`GET /api/visualization-parameters?figure_type=loop_integrated_multi` returns
parameter templates. `GET /api/sessions/{session_id}/parameters` includes current
values, defaults, bounds and supported operations. Scientific parameter changes require confirmation.

Presets are available through chat (`publication_preset`, `comparison_preset`,
`loop_preset`) and applicable controls in the figure footer:

- The publication preset applies the width and margins supported by the selected
  layout, 6 pt fonts, 600 DPI, SVG and PDF export.
- Comparison: preserves region/resolution, shares numeric track axes by assay,
  and applies the two-sample triangular orientation where editable. Different
  histone marks are distinct assays; unknown assays remain independent.
- Loop: blue markers, alpha 0.6, marker size 12, and triangle ratio 1.0 where
  the selected workflow supports these settings.

The Agent wheel depends on the pinned CFIZZ commit `8b2ca00` and contains
only the Agent and its integration helpers. All 14 figure profiles use that
verified dependency. Each manifest records the actual
callable and commit under `renderer`.

Integrated figures accept plot width, margins and gap before layout. Square
heatmaps use the upstream panel size. No export rescales axes. Integrated and
track-only exports add space for labels by default. Set `export.preserve_canvas`
to retain the exact native canvas and receive warnings for clipped labels.

Independent heatmap scales use one labeled colorbar per sample. Compartment
retains a common E1 axis. Both integrated and standalone tracks support grouped
numeric axes. Square Loop heatmaps retain the original diagonal by default.
Set `analysis.mask_diagonal` to hide the central five diagonals for comparison
with earlier exports.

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
