# Expanded application sessions

This panel combines the original solver-defaults-v1 and kind2-cvc5-v1 comparisons with a new collection from the same nine applications. Each baseline compares the installed solver's defaults with the application's search options on the same recorded command stream. Complete check coverage and wall time are separate metrics.

## Source selection and admission

The collector froze 256 previously unmeasured upstream source files before acquisition. For the eight Z3 applications it selected 24 files each, or 32 for OpenJML and Stainless. For Kind 2 it selected 48. Selection hashes each path, deduplicates file content, excludes the previous campaign's source hashes and cycles across the listed source collections. The sample includes files that may never open a solver or may perform only one check. Acquisition records these trials. File counts are coverage of upstream examples and regression tests, not independent samples of end users.

A session must contain at least two check commands with a complete reply sequence, pass replay of the captured configuration and actually change a search option. The Z3 client uses its previous release launch recipe, retaining its native feature flags and limits. Client return code zero is admitted; verification failures with documented outcomes can also be admitted for Dafny (4) and OpenJML (6). A separate 240 s acquisition watchdog bounds each client. Z3 measurements have four alternating pairs and a 90 s watchdog. Kind 2 uses its native cvc5 backend with the previous 15 s client and 10 s replay budgets, six alternating pairs. Hardware and binary identifiers are recorded. Conditioning admission on a successful shipped replay favors coverage of workloads the application can originally handle.

The reference manifest joins each session to content-addressed SMT-LIB inputs, the ordered captured replies, all source associations, and one or more blocks of measurement observations. Identical session bytes with identical solver build, application and arm arguments count once in the combined report. If multiple captures match, use the first complete measured block (v1 first) for the published aggregate; all independently measured blocks are available. Each source gets an equal weight in its application's geometric mean of paired time ratios. Only sessions matching every recorded answer under both configurations in every repeat enter the speed comparison. Fully solved counts require successful processes and definite answers on every check in every repeat; contradictory answers are audited separately.

## Release files

- The reference archive is for evaluators. It contains original flags and measurements, frozen source choices, acquisition counts/reasons, software/hardware provenance and notices. Solver binaries are identified by their hashes.
- The training and holdout archives contain the default-arm input, required default arguments, its exact solver build, timeout and opaque grouping ID. Pass only the training archive to a tuner. Source family patterns in holdout.json were fixed from source names before examining timings. All sessions from a source stay together. Shared byte-identical tuner-visible inputs join their sources, and the holdout assignment wins. These groupings do not prove semantic independence. Some v1 inputs are already public.
- All SMT byte digests refer to decompressed input. In the tuner archives, comments have been removed. The reference observations include errors, partial answers and timeouts in either timed arm. A solver replay measures process wall time; it does not measure end-to-end application performance.

## Reproduction on the acquisition layout

Supply the original client installations and pinned sources (under app-sessions), the original acquisition manifest (app-sessions/bundle/manifest.json), and the previous Kind 2 checkout and manifest (kind2-shipped-v1). ROOT is their common parent. WORK is an empty output directory. Original release instructions describe tool installation and inspecting captured commands. The first step freezes the source list; a published release also includes that list. Capture checkpoints each completed Z3 source. Timed Z3 replays checkpoint complete sessions.

```sh
python3 collect_panel.py plan "$ROOT" "$WORK"
python3 collect_panel.py capture "$ROOT" "$WORK"
python3 measure_panel.py kind2 "$ROOT" "$WORK"
python3 measure_panel.py z3 "$ROOT" "$WORK"
```

For consolidation, OLD is the unpacked v1 data directory with the kind2-cvc5-v1 reference extracted in OLD/kind2. Provide source notices, holdout.json and provenance.json in WORK. Run the following to rebuild the three archives and report summary.

```sh
python3 consolidate.py "$OLD" "$WORK" "$OUT"
```
