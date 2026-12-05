# Kind 2 developer settings vs cvc5 defaults

The model list, two budgets, six repetitions and allowed option changes in protocol.json were fixed before measuring. Workloads come from the tagged Kind 2 source tree. [Kind 2’s cvc5 driver](https://github.com/kind2-mc/kind2/blob/1a05ebc42c5161b72030e69496b48e3483139ce4/src/smt/CVC5Driver.ml#L32-L76) sets three search flags and conditionally adds eager bit-blasting. The measured executable reports defaults of `off`, `false`, `false` and `lazy` for these settings, in protocol order. Scope: incremental cvc5 solver-process time, including startup, parsing and output. Kind 2 runs its native analysis engines during capture; replay keeps the subsequent queries fixed. No tuner participates.

Capture each model with Kind 2's native cvc5 driver. Admit a solver stream if the parent returned a model-checking result (0, 30 or 40), every submitted check has a recorded response, at least two checks were submitted, the SMT stream is balanced, and the shipped binary reproduces the answers without diagnostics within the common replay budget. The tracer waits for the application's process tree. After validating the captured streams, store each exact (SMT bytes, backend arguments) pair once and keep its source model associations. Exclude probes, idle, partial and duplicate streams from the timing workload. Admission is conditioned on a successful shipped replay; keep all subsequent default and shipped timing outcomes, including failures.

The default arm removes only the enumerated native search flags that the driver actually passed. Both arms use the same binary and SMT input. Required features, emitted SMT commands and limits stay fixed. For every admitted stream run six alternating pairs on the same core with a deterministically randomized starting arm. Per-model timing uses the geometric mean of session median paired ratios on sessions matching all captured answers in both arms in all repetitions. Weight represented models equally for the overall ratio; report coverage, UNKNOWN, disagreements and censored runs separately. The percentages describe these upstream examples. They do not measure Kind 2 end-to-end speed.

On Linux, use the parent folder's wire.py and dataset.py together with this directory. The capture requires strace; binaries and the upstream checkout are supplied by the caller.

```sh
python3 bench.py --kind2 "$KIND2" --solver "$CVC5" --source "$KIND2_SOURCE" --out "$OUTPUT" --cpus 8 9 10 11
```

The [versioned release](https://github.com/ksmt-ml/ksmt-ml/releases/tag/kind2-cvc5-v1) contains the evaluator archive with admitted inputs, source and binary digests, captured answers, all paired observations and the separate follow-up. The tuner archive contains inputs, grouping IDs, required arguments and the replay limit. Give the tuner only its assigned training groups. The SMT symbols can still reveal the producer. Keep all sessions from a group in the same split. The corpus comes from upstream examples and regression tests; its groups do not establish independence between related model families.

For the follow-up, take every session with an answer change in the paired benchmark, try every subset of its original search flags and repeat three times. This checks which flags are sufficient on those sessions. It is exploratory and has no timing endpoint. The original measurements ran on an Intel Core i7-1260P under Linux. From the parent pipeline directory:

```sh
python3 kind2/ablate.py "$OUTPUT" "$CVC5"
cp "$KIND2_SOURCE/LICENSE.rst" "$OUTPUT/LICENSE.kind2.rst"
python3 -m kind2.summarize "$OUTPUT" "$OUTPUT/summary.json"
python3 -m kind2.export "$OUTPUT" "$ARCHIVES"
```

To audit the published data, unpack kind2-reference.tar.gz in an empty directory and run the summarizer against it. Its output should equal the included summary.json. The HTML renderer uses the new summary under data/kind2 if available and otherwise uses the checked-in publication summary.

To verify the archive digests, run the following in a fresh directory, with PIPELINE pointing to research/solver-defaults:

```sh
gh release download kind2-cvc5-v1 -R ksmt-ml/ksmt-ml -p '*.tar.gz'
sha256sum -c "$PIPELINE/kind2/SHA256SUMS"
mkdir reference
tar -xzf kind2-reference.tar.gz -C reference
PYTHONPATH="$PIPELINE" python3 -m kind2.summarize reference summary.json
cmp reference/summary.json summary.json
```
