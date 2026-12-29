# Comparing pytest runs

Install forge-platform with the performance API in the same quality interpreter
to enable platform discovery and live pytest process-tree samples. Standalone
allocation remains available without it. No graphics or Renegade runtime is needed.

Validation and release use the same pytest scheduler. Automatic allocation
considers affinity, quota, cores, load, memory, pressure and mobile limits.
Explicit --workers 8 bypasses history while retaining configured, CPU, load,
memory, pressure, thermal and mobile limits. --serial selects one. The existing manual
FORGE_FIXED_THERMAL_READING override selects standalone discovery.

| Environment setting | Default | Effect |
| --- | --- | --- |
| FORGE_THERMAL_LIMIT_C | 85 | Serialize at or above this temperature |
| FORGE_MEMORY_RESERVE_MIB | 512 | Keep this much available before allocating workers |
| FORGE_SAMPLE_SECONDS | 5 | Positive integer sampling interval |
| FORGE_TELEMETRY | 1 | Set to 0 to disable live and peak telemetry |

Limits govern allocation. Live warnings leave running tests intact.
Tree CPU can exceed 100% across cores. Peaks are sampled, with no retained history.

For the 35.82 s vs 78.38 s comparison, use the same checkout, interpreter,
suite and --workers 8 with --force on both paths. Exclude CACHED PASS receipts.
Compare the allocation line with Forge pytest requested, allocated, workers,
distribution, selected and executed_calls. Check incremental reuse, worker
startup, collection, first test, worker duration imbalance, teardown and shutdown.
Phase and worker seconds overlap across workers. Compare stage wall time with
pytest elapsed time and Forge peaks for pressure, temperature and CPU changes.
