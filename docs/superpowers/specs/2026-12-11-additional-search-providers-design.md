# Additional cvc5 Search Providers Design

> **Implementation status (2026-12-16).** Python strategies, registry, and the
> offline `v1` manifest/state schemas are implemented and committed. The worker
> `v1` wiring, CLI strategy names, and worker tests exist in the working tree
> but are not committed yet. The JVM side is not implemented: the tuner host
> still speaks `cvc5-search-worker-v0`, and
> `cvc5-search-worker-message-v1.schema.json` exists only as an untracked file
> in the tuner worktree. The real smoke still runs the three original
> algorithms. This document describes the design, not the current repository
> state.

## Intent

Expand the existing search-provider zoo with four algorithms that propose candidates through fundamentally different mechanisms. The current Random Search, Evolution Search, and SMAC3 providers remain available with their existing algorithm identifiers and defaults.

The result is a set of usable providers, not a performance claim. Every provider must use the same validated candidate contract, real evaluator, correctness policy, host-enforced budget, and fresh-solver application path.

## Goals

1. Add `paramils-v0`, `tpe-v0`, `mcts-v0`, and `map-elites-v0` to the Python search strategies.
2. Expose all four through `ksmt_ml.tuning`, the durable offline runner, the external Python worker, and the JVM `Cvc5SearchAlgorithmConfig` API.
3. Preserve deterministic serial `ask/tell/reject/snapshot/restore` behavior for every new offline strategy.
4. Add worker protocol `cvc5-search-worker-v1` and offline manifest/state `v1` schemas for the expanded algorithm sets; retain `v0` readers and artifacts.
5. Cover each algorithm with synthetic unit tests, common lifecycle tests, schema tests, JVM tests, and the existing real cross-repository smoke path.
6. Update project documentation and `AGENTS.md` where they enumerate the available providers.

## Non-goals

- Claiming that any new provider improves cvc5 or TSA performance before a separate grouped multi-seed experiment.
- Adding multi-fidelity, per-check switching, LLM agents, reinforcement learning, or a Meta-Bandit in this change.
- Replacing the evaluator, changing cost/correctness semantics, or allowing a provider to choose an unobserved winner.
- Adding a Python dependency for TPE or the other new algorithms.
- Refactoring the existing SMAC persistence implementation.

## Anti-goals

- A provider bypasses parameter-space validation or invokes cvc5 itself.
- A provider returns a configuration that the host has not measured successfully.
- Resume changes the logical candidate sequence or loses a pending proposal.
- A new algorithm silently reuses Random Search or Evolution Search under a different name.
- Historical `v0` runs become unreadable.

## Constraints

- Python 3.12, standard-library `unittest`, and the dependencies already pinned in `requirements-search.txt`.
- Kotlin/JVM contracts remain owned by `ksmt-ml-tuner`; Java compatibility remains 8.
- `TrialRequest` and `TrialResult` remain the strategy-neutral boundary.
- External worker sessions remain fresh, serial, one whole-workload instance, and one repetition.
- Offline search remains serial and file-backed, with an immutable manifest, event stream, atomic checkpoint, and content-addressed evaluator cache.
- Every new strategy state has a distinct schema identifier and binds the seed, parameter-space hash, trial coordinates, algorithm parameters, and pending proposal.
- Every schema or semantic contract change receives a new identifier. Existing `v0` schema files are retained.
- Generated formulas, profiles, run shards, caches, and experiment history stay outside Git.
- No commits, pushes, merges, or publication without an explicit user request.

## Approaches Considered

### A. ParamILS + TPE + MCTS + MAP-Elites — selected

This gives four independent proposal mechanisms: local trajectories, density-ratio modeling, tree planning, and quality-diversity illumination. All fit the existing candidate-level `ask/tell` contract and can be compared without changing evaluator semantics.

### B. Design of Experiments + Bayesian Network EDA + Query by Committee

This emphasizes information gain and interaction discovery. It is a strong follow-up, but requires more decisions about noisy observations, partial observations, and interaction representations.

### C. LLM Agent + Coverage-Guided Fuzzing + Meta-Bandit

This is the most open-ended direction. It needs external agent integration, richer solver telemetry, and provider-level scheduling, so it belongs in separate designs.

## Architecture

Add focused Python modules beside `search.py`:

- `provider_common.py`: deterministic candidate construction, effective option values, dependency-aware option ordering, observation-cost conversion, and checkpoint helpers shared by the new providers.
- `paramils_search.py`: iterated local search.
- `tpe_search.py`: conditional factorized Tree-structured Parzen Estimator over the JSON parameter space.
- `mcts_search.py`: Monte Carlo Tree Search over dependency-ordered option assignments.
- `map_elites_search.py`: a quality-diversity archive with typed mutation.
- `provider_registry.py`: algorithm IDs, defaults, strategy construction, experiment contracts, and strategy-state validation for the generic offline runner.

`search.py` retains the evaluator and durable run loop. It delegates algorithm-specific construction and validation to the registry. Existing Random Search and Evolution Search classes and their candidate sequences remain compatible; shared helpers may be re-exported from their current locations for existing imports.

`tuning.py` adds CLI strategy names `paramils`, `tpe`, `mcts`, and `map-elites` and forwards their exact parameters. The external `worker.py` constructs the same classes. The tuner adds matching sealed Kotlin configuration types and serializes them into the `v1` protocol.

## Provider Contracts

### ParamILS `paramils-v0`

Parameters:

- `neighborhoodSamples = 32`: maximum sampled one-option neighbors per local-search phase.
- `perturbationSize = 2`: exact number of option edits after a phase without improvement.
- `restartProbability = 0.01`: probability of a default-centred random restart after local exhaustion.
- `failureCost = exp(5) * 10`: cost assigned to an ineligible result when no explicit timeout penalty is supplied.

Behavior:

1. The first proposal is the default configuration.
2. A local phase samples valid neighbors differing at exactly one raw option assignment from the current centre. Dependency normalization may consequently activate or deactivate other effective options.
3. An eligible result with strictly lower cost becomes the new centre immediately.
4. After `neighborhoodSamples` non-improving neighbors, perturb the best centre by exactly `perturbationSize` sequential raw edits, requiring every intermediate candidate to be valid. With probability `restartProbability`, restart from a default-centred random valid candidate instead.
5. Allow at most 100 attempts per perturbation edit. If no further distinct valid edit exists, keep the maximally perturbed valid candidate; if even the first edit is impossible, use a default-centred random restart. This defines behavior for tiny and highly constrained spaces.
6. The best eligible candidate remains in the strategy state; the outer host still independently chooses the result.

State includes the centre, best cost, phase counter, current phase kind, RNG proposal counter, and pending proposals.

### TPE `tpe-v0`

Parameters:

- `initialTrials = 8`: default-centred random proposals before density modeling.
- `gamma = 0.25`: fraction of lowest-cost observations in the good distribution; good count is `max(1, ceil(gamma * n))`.
- `candidateSamples = 64`: candidates scored per model-based proposal.
- `failureCost = exp(5) * 10`: cost for ineligible observations without an explicit timeout penalty.

Behavior:

1. Until both good and bad observations exist, use the existing default-centred sampling policy with mutation probability `0.05`.
2. Rank observations by `(cost, candidateId)` and split into good and bad groups using `gamma`.
3. For every option active in an observation, fit separate good and bad distributions in the parameter-space dependency tree:
   - Boolean and categorical values use add-one smoothed empirical probabilities over the full declared domain.
   - Uniform numeric values use one-dimensional Gaussian kernels in value space.
   - Log-uniform positive values use Gaussian kernels in natural-log space.
   - `log-uniform-or-zero` uses a smoothed zero/nonzero categorical model plus positive log-space kernels.
   - KDE bandwidth is `1.06 * sampleStdDev * n^(-1/5)`; for fewer than two samples or zero deviation, use 10% of the transformed domain width, with a small positive epsilon for a zero-width domain.
4. If an option has no active observations in one group, that group uses a domain-wide prior: uniform probabilities for Boolean/categorical values, uniform density in the declared transformed numeric domain, and a 50/50 zero/nonzero prior with uniform positive log density for `log-uniform-or-zero`. This prior is used for both sampling and scoring, so two missing groups contribute a zero log-density ratio.
5. Sample `candidateSamples` valid configurations from the good distribution and maximize `log p_good(configuration) - log p_bad(configuration)`. Inactive options contribute no density.
6. Integer values are clamped and rounded to their declared step grid. Numeric sampling outside the domain is retried; invalid complete configurations are resampled.

The snapshot stores every observation and pending proposal. Restore replays the stored history into identical model state. No external optimizer or RNG state is hidden outside JSON.

### MCTS `mcts-v0`

Parameters:

- `explorationWeight = sqrt(2)`: UCB exploration coefficient.
- `rolloutMutationProbability = 0.05`: default-versus-nondefault probability during random rollouts.
- `failureCost = exp(5) * 10`: terminal cost for ineligible observations without an explicit timeout penalty.

Behavior:

1. The first proposal is the default configuration.
2. Options are assigned in a deterministic topological order with every `activeWhen` parent before its children.
3. Each later real evaluation is one MCTS iteration: UCB selection through existing nodes, expansion of one new option/value node under progressive widening, then a default-centred random rollout for unassigned options.
4. Finite domains track untried values lazily. Numeric domains sample a fresh value on expansion. Invalid rollouts are resampled.
5. At a node with remaining untried values, expand when `childCount < max(1, ceil(sqrt(nodeVisits)))`; otherwise select an existing child by UCB. When no untried value remains, always select by UCB. This progressive-widening rule permits deeper descent past numeric nodes without starving their later expansions.
6. The real result becomes terminal reward `-log(max(cost, 1e-12))` and is backpropagated as visit count and total reward along the selected path.
7. UCB is `meanReward + explorationWeight * sqrt(log(parentVisits) / childVisits)`; an unvisited child has selection priority.

State stores the tree, lazy untried values, rollout counter, and pending path. A fixed option order prevents multiple paths for the same complete configuration.

### MAP-Elites `map-elites-v0`

Parameters:

- `initialPopulation = 8`: default-centred random proposals with mutation probability `0.05`.
- `mutationProbability = 0.10`: typed mutation rate for archive offspring.
- `descriptorOptions = ["decision", "solve-bv-as-int", "sat-solver"]`: options used for behavioral cells; names absent from a custom parameter space are ignored.
- `sparsityCap = 4`: maximum represented nondefault-option count bin.

Behavior:

1. The archive cell is `(min(activeNondefaultCount, sparsityCap), effectiveDescriptorValues)` in sorted descriptor-option order.
2. Each cell stores only the eligible candidate with the lowest cost, with candidate ID as the deterministic tie-breaker.
3. Initial proposals use default-centred sampling. Once the archive is nonempty after `initialPopulation` proposals, select a cell uniformly, select its incumbent, and mutate it in native domains.
4. If the archive remains empty, continue default-centred sampling.
5. Failed observations remain in history but do not replace a cell incumbent.

State stores the complete archive, observation counter, pending proposals, and descriptor configuration.

## Versioning and Compatibility

- Add `cvc5-search-worker-message-v1.schema.json`; set the current protocol to `cvc5-search-worker-v1`. Its algorithm variants contain the three existing and four new IDs.
- The new JVM host accepts `v1` and `v0` HELLO envelopes and selects the highest common version. New algorithm configs require `v1`; existing configs can use `v0`.
- Add `cvc5-search-manifest-v1` and `cvc5-search-state-v1` schemas. New offline runs write `v1`; existing `v0` runs resume through the old validators and strategy classes.
- Strategy snapshots use `cvc5-paramils-state-v0`, `cvc5-tpe-state-v0`, `cvc5-mcts-state-v0`, and `cvc5-map-elites-state-v0`.
- Existing algorithm IDs, defaults, candidate identity rules, evaluator identity, and scoring policies remain unchanged.

## Testing and Evidence

- Unit tests pin deterministic sequences, typed valid candidates, algorithm-specific state transitions, duplicate rejection, failure costs, and snapshot/restore equivalence including a pending proposal.
- Contract tests pin every new algorithm JSON variant, schema version, and JVM serialization branch.
- Existing RS/ES/SMAC tests remain green.
- `make check` covers Python hygiene, compile, unit tests, and JSON syntax.
- `../ksmt/gradlew -p . -PuseLocalKsmt=true test` with JDK 17 in `ksmt-ml-tuner` covers JVM worker contracts and lifecycle.
- The existing real worker smoke is extended to run all seven algorithms with the same eight-trial budget and fresh-TSA application checks.
- A future performance experiment uses frozen grouped workloads, equal wall-clock budgets, multiple configurator seeds, default/best-fixed/oracle baselines, and sealed confirmation. This implementation does not presuppose its outcome.

## Builder Decisions

- TPE is implemented locally over JSON history to avoid an additional optimizer dependency and opaque native checkpoint state.
- Builder call after review: an option missing from a TPE group uses the declared domain-wide prior rather than dropping its density term.
- Builder call after review: MCTS uses `ceil(sqrt(nodeVisits))` progressive widening so numeric nodes can both deepen and expand later.
- Builder call after review: ParamILS neighborhoods count raw assignments before dependency normalization, with a bounded fallback for constrained spaces.
- The first MAP-Elites descriptors are configuration-based and domain-specific to cvc5; richer runtime behavior descriptors are follow-up work.
- The Meta-Bandit is intentionally a separate follow-up design because SMAC has a distinct native persistence lifecycle.
- Documentation will list all seven providers and describe the four new mechanisms without claiming measured superiority.

## Follow-up Backlog

1. Meta-Bandit over providers, including an explicit SMAC native-checkpoint adapter.
2. Design of Experiments and group-testing provider.
3. Bayesian-network estimation-of-distribution provider.
4. Query-by-committee active search.
5. LLM agent using documentation, source, and persistent experiment records.
6. Coverage-guided configuration fuzzing with solver behavior telemetry.
7. Large Neighborhood Search, racing/irace, transfer search, SMT-about-SMT, Walsh–Hadamard analysis, world-model search, and provider evolution.
