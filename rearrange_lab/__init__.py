"""Pure-rearrangement verification lab built on PyPantograph.

The package checks the lecture's pure rearrangement step with
multiplicity-aware semantics. Entry points:

* ``python run_rearrange_batch.py`` -- the 200-sample local batch;
* ``python run_rearrange_consumer.py --target 7`` -- a fresh-session
  consumer of the persisted verified relations;
* ``python -m rearrange_lab.cli lean-check`` -- fresh ``lean`` compilation
  of the published guarantee and the generated batch declarations.
"""

__version__ = "1.0.0"

SCHEMA_VERSION = "rearrange-lab/verified-relations/1"
EVIDENCE_LIMIT_BYTES = 16 * 1024 * 1024
BATCH_SIZE = 200
BATCH_TIME_LIMIT_S = 12.0
