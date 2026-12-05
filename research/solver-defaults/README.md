# Solver defaults and settings shipped by applications

The expanded dataset contains 958 distinct incremental sessions from 172 source examples across nine applications (840 new sessions). See the [Russian report](report.html), [expanded acquisition and analysis instructions](expansion/README.md), [release downloads](https://github.com/ksmt-ml/ksmt-ml/releases/tag/solver-settings-v2) and [checksums](expansion/SHA256SUMS). Regenerate the current report with `python3 expansion/render.py expansion/summary.json report.html`. The two v1 releases below are the original measurements; `report.py` reproduces their report.

## Kind 2 and cvc5

Kind 2 v3.0.0 supplied nondefault cvc5 search settings in 57 distinct incremental sessions from ten models. The [pipeline and reproduction instructions](kind2/README.md) cover the primary comparison and a follow-up on changed answers. [Download the reference data or the separate tuner inputs](https://github.com/ksmt-ml/ksmt-ml/releases/tag/kind2-cvc5-v1).

## Z3 dataset v1

The two archives are attached to the [versioned release](https://github.com/ksmt-ml/ksmt-ml/releases/tag/solver-defaults-v1). The branch stores their [SHA-256 checksums](SHA256SUMS). Use Python 3.10+ and the standard library. Run the following in a scratch directory with this folder as $PIPELINE:

```sh
gh release download solver-defaults-v1 -R ksmt-ml/ksmt-ml -p '*.tar.gz'
sha256sum -c "$PIPELINE/SHA256SUMS"
tar -xzf reference-dataset.tar.gz
sha256sum -c SHA256SUMS
python3 "$PIPELINE/report.py" --data data --output report.html
```

- **Reference archive.** Join data/sessions.json to data/observations.json or data/blocks by session ID. The manifest contains the original and default input hashes, solver version, executable hash, original arguments, recorded answers and the explicit search settings. The input files are gzip-compressed SMT-LIB streams; hashes refer to the uncompressed bytes. Some SMT symbols contain source locations. data/capture-cases.json contains the original application launch recipes; `{campaign}` denotes the root of the acquisition workspace. Tool versions and available upstream revisions are in data/provenance.json. The solver executables and Java runtime are external dependencies.
- **Tuner archive.** Extract separately. manifest.json identifies workloads, exact solver builds and connected groups for splitting. Share only the assigned training groups with the tuner. Keep shipped search settings, reference answers and held-out timings on the evaluator side. The source symbols and solver versions can still identify a producer.
- **Reproduction scope.** Fixed-input replay exercises real solver state across checks. It holds the captured commands constant even when a different model might change a live application’s next action. Timing runs used fresh processes pinned to a single core, with a 90-second outer limit. data/tsa/rows.json separately records end-to-end CLI, coverage, findings and native backend observations for the TSA panel.

## Capture and replay

1. Install the application and its solver. Use the application's shipped options and the normal limit for the workload. Point the application to a shim using its solver-path option, or let it find the shim as `z3` on PATH. The example uses installed Dafny. Replace the example revision, paths and source file with actual values. The last argument of the collector is the **application** command. The collector replaces a literal `{solver}` argument with the shim path.

   ```sh
   python3 "$PIPELINE/capture.py" --bundle capture --app Dafny --revision "$REVISION" \
     --solver "$Z3" --source Example.dfy -- dafny verify --solver-path '{solver}' Example.dfy
   python3 "$PIPELINE/dataset.py" --data prepared prepare capture
   ```

   The shim records both streams from a real solver process. The collector checks successful process and client exits and verifies the recorded answers by replay. This entry point admits sessions with at least two recorded answers. The archived acquisition additionally contains selected clients with expected nonzero analysis outcomes, verified at collection time. Preparation removes only classified search options, including after resets, and rejects unclassified options/arguments for inspection. Sessions that only restate the solver's printed defaults are excluded.

2. Create a JSON object mapping executable SHA-256 digests from the session manifest to local executable paths. On Linux, select CPUs available to the process. Use an empty results directory for a fresh measurement. The command writes four pairs per selected session under data/fresh-blocks. Omit `--session` to run the full panel. To run on a new capture, replace `data` with `prepared`.

   ```sh
   python3 "$PIPELINE/dataset.py" --data data replay solvers.json --cpus 8 --session "$SESSION_ID"
   ```

3. After measuring the full comparison panel, run `python3 "$PIPELINE/report.py" --data data --blocks data/fresh-blocks`. For the archived measurements omit `--blocks`. The table gives equal weight to source workloads within each application and separates answer changes from timing. The experimental protocol is in [protocol.md](protocol.md).

4. To repeat the supplemental TSA comparison, use the TSA v0.5.3 source tree and release CLI JAR, Java 21, kotlinc with JVM 17 bytecode support, and Linux taskset. The runner checks source/JAR/fixture hashes, builds both solver components, and runs unchanged routing on the eight distributed BOCs:

   ```sh
   python3 "$PIPELINE/tsa.py" --fixtures data/tsa --source "$TSA_SOURCE" --jar "$TSA_JAR" --out tsa-repeat --cpus 8 9 10 11
   ```

`release.py` exports the two archives from a completed measurement directory. See the accompanying notices and revisions for upstream workloads.
