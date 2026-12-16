# ksmt-ml

ksmt-ml develops and validates cvc5 tuning providers. Production applications
use the stable JVM APIs from ksmt-ml-tuner and never depend on this repository
directly.

Two provider artifacts are planned:

1. a versioned ONNX bundle for one-shot inference from KSolverProfile;
2. a separately deployable Python search worker providing Random Search,
   evolutionary search, SMAC, and — on the `feature/additional-search-providers`
   branch — ParamILS, TPE, MCTS, and MAP-Elites through the tuner worker
   protocol.

This repository owns provider schemas, handoff documentation, and the
experimental evaluator, search, persistence, and campaign implementations.
The source-tree worker runs with `python -m ksmt_ml.worker <session-id>` and
uses the search environment from `make search-env`. Standalone distribution
and ONNX bundle packaging are planned.

## System boundary

    KSMT
        KSolverProfile and KSolverProfiler contracts

    TSA or another application
        workload capture and Cvc5TrialEvaluator implementation

    ksmt-ml-tuner
        production JVM API, validation, lifecycle, fallback, telemetry
        external-worker host and planned ONNX adapter

    ksmt-ml
        ONNX bundle producer
        Python search worker producer (RS / ES / SMAC + new providers)
        experiments, evidence, and conformance fixtures

The application applies an accepted configuration only while constructing a
fresh cvc5 solver, before its first assertion. Active solvers are never
reconfigured.

## Cross-repository smoke

Place the KSMT, tuner and TSA checkouts next to this checkout as
`ksmt`, `ksmt-ml-tuner` and `tsa`. Use JDK 17 and Python 3.12. To reproduce
the tested setup, check out these companion commits before running the smoke.

| Checkout | Commit |
| --- | --- |
| `ksmt` | `b5c35bb781e927f170f48d5671403431ded7ac52` |
| `ksmt-ml-tuner` | `98d8f3baa2c47710af22ff6622fbceffbde926bb` |
| `tsa` | `a1135ff562c740d0592a8ee56ed66e61bc810b01` |

```bash
make search-env
./scripts/smoke-tuning-worker.sh /tmp/cvc5-worker-smoke
```

Choose a new output directory for each run. The runner captures a real TSA
BoC workload, replays the targeted profiles, evaluates eight trials per
algorithm and checks that each accepted configuration was applied in a
separate fresh TSA JVM. The output includes the tested revisions, budgets,
input checksums, solver configurations and smoke log. Run the tuner's JVM
tests for worker startup, validation, wrong answers, timeouts and fallback.
The smoke runs locally on one workload and one seed. Repository CI runs
`make check`.

See the [experiment archive index](docs/experiments/README.md) for historical
datasets and results.

## ONNX provider

The model path is inference-only at runtime:

    KSolverProfile
        -> deterministic versioned feature projection
        -> one pre-trained ONNX inference
        -> decoded Cvc5ConfigurationPatch
        -> parameter-space validation
        -> Cvc5ValidatedConfigurationPatch

A deployable bundle contains the graph, manifest, feature and parameter
schemas, checksums, and cross-runtime golden vectors. The current
cvc5-tuner-bundle-v0 and cvc5-parameter-space-v0 schemas define the producer
side of that handoff.

There is no trained model or production bundle yet.

## Search provider

The search path reuses a Python optimizer without exposing Python APIs to a JVM
application:

    tuner host -> ASK
    search worker -> PROPOSAL
    tuner host validates the proposed patch
    application evaluator receives Cvc5ValidatedConfigurationPatch
    application evaluator -> TELL observation
    search worker -> next proposal or RESULT

The canonical worker protocol is owned by ksmt-ml-tuner. The
worker owns algorithm state and proposal selection. The tuner host remains
authoritative for budgets, cancellation, process isolation, correctness,
artifacts, validation, and fallback.

The worker reuses the RS, ES, and SMAC strategies and receives observations
from the host. It serves fresh serial sessions with one whole-workload
instance, one repetition and a finite trial limit.

The `feature/additional-search-providers` branch adds the `paramils-v0`,
`tpe-v0`, `mcts-v0`, and `map-elites-v0` strategies and extends the worker
protocol to `cvc5-search-worker-v1`. The tuner host on `main` still speaks
`cvc5-search-worker-v0` and supports only the three original algorithms end
to end: JVM-side `v1` negotiation, the matching `Cvc5SearchAlgorithmConfig`
types, and the seven-algorithm smoke remain open. Until then, exercise the new
providers through the offline `ksmt_ml.tuning` CLI and the Python worker, not
through the JVM path.

For runs whose result will be applied to a fresh TSA analysis, derive the
live parameter space with `python -m ksmt_ml.parameter_space tsa-live`.
It preserves the replay space and removes `assign-function-values` from
the new space so TSA can read function values during model evaluation.

## Stable and experimental surfaces

Stable handoffs:

- versioned model-bundle and parameter-space documents;
- the tuner-owned external worker protocol;
- conformance fixtures and golden vectors;
- final aggregate evidence with frozen provenance.

Not production interfaces:

- notebooks and training modules;
- experiment campaign scripts;
- raw run directories and caches;
- direct TSA process invocation;
- internal Python strategy or persistence classes.

## Current state

| Area | Status |
|---|---|
| KSMT profiling API | profile contract and recording implementation |
| tuner inference/search API | JVM inference pipeline with smoke stubs, search contracts |
| TSA launch/evaluator API | opt-in cvc5 capture and replay |
| RS / ES / SMAC | source-tree JSON Lines worker; standalone packaging pending |
| ONNX model and bundle | not implemented |
| historical replay smoke | complete; no strategy passed the holdout gain gate |
| multi-seed campaign and ablation | complete; no general gain, one finalist rejected for wrong answers |
| positive performance claim | none |

## Documentation map

Start with docs/project-mental-model-ru.md for the architecture, provider modes,
evidence levels, and current limitations. GLOSSARY.md defines the shared domain
terms.

Choose a scenario-specific guide:

- docs/worker-smoke-quickstart-ru.md — external worker and fresh-TSA integration;
- docs/demo-end-to-end-quickstart-ru.md — development/holdout campaign smoke;
- docs/demo-end-to-end-ru.md — full experimental protocol;
- docs/next-multi-seed-experiment-runbook-ru.md — staged multi-seed evidence.

## Development

Requirements are Python 3.12 and GNU Make.

    make check
    make analysis-env
    make onnx-env

The roadmap is PROJECT_PLAN.md. Claim-bearing evaluation requirements are in
docs/experiment-protocol.md.

For the experimental campaign on the current main/master branches, start with
docs/demo-end-to-end-quickstart-ru.md. The full operational protocol is in
docs/demo-end-to-end-ru.md.

The historical Russian runbook for the completed multi-seed campaign is in
docs/next-multi-seed-experiment-runbook-ru.md. Its scripts stop after capture,
baseline construction, validation-only noise calibration, each configurator,
and sealed confirmation so artifacts can be reviewed between costly stages.

The [experiment archive](docs/experiments/README.md) contains the frozen results.
For a new corpus, the design commands validate the manifest and build a deterministic paired schedule:

    PYTHONPATH=src python3 -m ksmt_ml.experiment_design build-corpus \
        --corpus-id <corpus-v0> --solver-version 1.3.4 \
        --parameter-space-id <space-id> \
        --grouping-key contract-family-and-revision-v0 \
        --group development <group-id> <leakage-group-id> <baseline-manifest> \
        --group validation <group-id> <leakage-group-id> <baseline-manifest> \
        --group test <group-id> <leakage-group-id> <baseline-manifest> \
        --output <corpus.json>
    PYTHONPATH=src python3 -m ksmt_ml.experiment_design validate-corpus \
        --manifest <corpus.json>
    PYTHONPATH=src python3 -m ksmt_ml.experiment_design validate-campaign \
        --manifest <campaign.json>
    PYTHONPATH=src python3 -m ksmt_ml.experiment_design build-confirmation-schedule \
        --campaign <campaign.json> --candidate <candidate-id> \
        --output <schedule.json>

The schedule keeps every matched default/candidate pair adjacent while
randomizing pair order and within-pair order from the frozen seed. It also has
an opt-in balanced mode for repeated default/default calibration. Grouped final
statistics treat a workload group—not an individual solver check—as the
independent unit.

After a campaign manifest is frozen, measure the host noise floor by executing
the same default configuration on both sides of every randomized pair:

    scripts/run-default-noise-calibration-v0.sh \
        <corpus.json> <campaign.json> <parameter-space.json> \
        <tsa-cli.jar> <output-directory>

The runner writes one report per scheduled trial, validates and reuses completed
reports after interruption, persists observations after every pair, and emits a
dedicated v0 noise summary. By default it measures 12 balanced pairs, bootstraps
the repeated pairs, reports replay-proxy, full solver, and wall-time intervals,
and fails automatically unless their noise is small relative to the campaign's
minimum useful effect. Search entrypoints verify this bound artifact and refuse
to start unless its gate passed. This calibration is required before a costly
search.

For a multi-seed comparison, materialize the frozen campaign before starting
any optimizer:

    PYTHONPATH=src python3 -m ksmt_ml.multi_seed_campaign initialize \
        --campaign <campaign.json> \
        --output-dir <campaign-workspace>

The workspace creates one explicit run slot for each combination of
`random/evolution/smac` and seed. Populate those directories through the common
`ksmt_ml.tuning run` interface. The collector rejects unfinished runs, a seed or
algorithm mismatch, a non-development baseline, and budgets different from the
campaign manifest. A finished slot without a feasible incumbent is preserved as
`NO_FEASIBLE_CANDIDATE`, rather than treated as a corrupt experiment. Only an
incumbent that successfully covered the complete development workload is
qualified for sealed confirmation; partial SMAC instance results and penalized
incumbents are retained as negative evidence but are not test candidates.

Current claim-bearing campaigns use
`workload-total-effective-cost-log-speedup-v0`: effective profile costs are
summed before the log ratio is calculated. Random Search and evolution score the
whole replay matrix directly. SMAC receives baseline-cost-weighted instance
costs whose mean is algebraically equal to the same whole-workload normalized
cost. The old unweighted profile-macro objective remains readable for artifact
compatibility but is not the default for newly prepared campaigns.

After every declared run is finished, extract all seed incumbents, build the
common sealed-test schedule, execute it resume-safely, and write the grouped and
anytime reports with:

    scripts/finalize-multi-seed-campaign-v0.sh \
        <campaign-workspace> <parameter-space.json> <tsa-cli.jar>

This records the outcome of every seed and confirms every development-qualified
seed finalist. It does not choose the best seed after seeing sealed-test
measurements. Generated run, confirmation, and raw report directories remain
outside Git.

## Data policy

Do not commit raw formulas, application traces, generated datasets, tuning run
history, caches, or large models. Small synthetic fixtures, schemas,
conformance messages, final aggregate reports, and golden vectors may be
reviewed in Git.
