# Search worker provider contract

## Ownership

`ksmt-ml-tuner` owns the public JVM search API and the canonical
`cvc5-search-worker-v0` message schema. `ksmt-ml` provides a Python worker
for fresh serial sessions. TSA or another application implements the JVM
trial evaluator and owns the workload, correctness oracle, and produced
artifacts.

No Python class or module in this repository is a cross-repository API.

## Process boundary

The tuner host starts one local worker process per search session. Standard
input and output carry newline-delimited JSON protocol messages only. Worker
diagnostics use standard error. The host validates every envelope, sequence,
proposal, configuration patch, observation, and checkpoint descriptor. A
worker proposal is an untrusted `Cvc5ConfigurationPatch`; only the host may
convert it to `Cvc5ValidatedConfigurationPatch` before invoking the evaluator.

The worker owns algorithm-native proposal selection and serializable optimizer
state. It must not execute TSA, construct a solver, decide correctness, extend
the budget, or treat local files as host-approved artifacts.

## Algorithms

The worker exposes the tuner-owned identifiers
`random-search-v0`, `evolution-search-v0`, and `smac3-v0`. Algorithm-specific
configuration arrives in the `INITIALIZE` payload; adding a new algorithm or
changing configuration meaning requires a protocol-compatible extension or a
new protocol version.

## Packaging and compatibility

A released worker must include an executable entry point, dependency lock,
supported protocol versions, build identity, license inventory, and protocol
conformance results. Host and worker negotiate an exact protocol version during
`HELLO`; an unsupported version fails closed before any trial is launched.

Checkpoint payloads remain backend-owned. The host stores only the descriptor
and checksum and may resume it only with a compatible worker build and
algorithm configuration.

## Current state

Run the source-tree worker with `python -m ksmt_ml.worker <session-id>`.
The initial host and worker support one whole-workload instance, one
repetition, and a finite trial limit. The [TSA smoke](../README.md#cross-repository-smoke)
runs all three algorithms against real profiles and verifies application in a
fresh JVM. Packaging a standalone worker and supporting checkpoint/resume
remain future work.
