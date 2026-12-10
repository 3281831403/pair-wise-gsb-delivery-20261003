/-
# Axiom audit

`#print axioms` confirms the public theorems do not depend on `sorryAx` or any
custom axiom. They reduce to the standard Lean core axioms only, so a fresh
workspace can re-check them without a leftover interactive session.
-/

import Sensor.Domain
import Sensor.Transform
import Sensor.Batch
import Sensor.Properties
import Sensor.Bench

namespace Sensor

#print axioms flatten_zero_is_some
#print axioms status_zero_is_ok
#print axioms flatten_some_iff
#print axioms flatten_none_iff
#print axioms flattenNone_iff
#print axioms missingReason
#print axioms map_flatten
#print axioms map_preserves_missing_reason
#print axioms map_independent_success
#print axioms public_collision_still_success
#print axioms public_constant_transform
#print axioms public_missing_reason_from_source
#print axioms resolve_spec
#print axioms batchReadings_spec
#print axioms confirmedReadings_backed
#print axioms bench_resolve_length
#print axioms bench_confirmed_backed

end Sensor
