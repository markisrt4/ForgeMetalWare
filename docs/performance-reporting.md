# Performance reporting

Forge DevCore 0.12.8 optionally uses forge-platform for resource observations.
Standalone resource discovery remains available without this dependency.

## Installation

In the Forge DevCore checkout, select the performance extra using the existing
dependency reconciliation mechanism:

```sh
.venv-quality/bin/python -I -m forge_ci.revisions sync --extra performance --environment quality
.venv-quality/bin/python -I -m forge_ci.revisions check --extra performance --environment quality
```

The extra pins an immutable forge-platform Git revision. An installed compatible
backend can also be discovered without selecting the extra. Missing or
incompatible APIs fall back to standalone capacity discovery.

## Measurements

Stage monitoring defaults to five-second sampling. FORGE_SAMPLE_SECONDS changes
the interval; FORGE_TELEMETRY=0 disables stage sampling. Resource discovery for
existing scheduling policy is separate from this switch.

Live observations include CPU, memory and thermal information when available.
Execution history stores command reports, stage summaries and execution summaries
in the existing SQLite payload. No database migration is required.

CPU averages are weighted by observed duration. Process and tree utilization
can exceed 100 percent. Summed tree RSS is not unique physical memory. Extrema
are sampled, not guaranteed instantaneous peaks. Short commands may have no
samples or no measurable CPU interval. Missing values are not zero. Cumulative
observation duration is not execution wall-clock time.

Reports include backend version and Git revision when installation metadata
provides them. Schema version 1 is supported. Provenance is descriptive and
does not independently certify source integrity.

## Qualification

Verify the regression suite with and without the optional backend installed.
Exercise Python and native stages, plain and interactive rendering, cancellation,
short commands, and history persistence on Linux and Termux. Confirm that
telemetry failures do not change validation results. Sampling shutdown has a
bounded wait; a blocked backend thread cannot be forcibly terminated.

Performance observations are diagnostic information, not release qualification
evidence. This release does not introduce adaptive worker allocation, resource
enforcement or automatic benchmarking.
