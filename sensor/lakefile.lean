import Lake
open Lake DSL

package Sensor where
  -- No external dependencies: the library only relies on the Lean core
  -- library (`Init`), so it can be re-checked offline in a fresh workspace.

@[default_target]
lean_lib Sensor where
  globs := #[.andSubmodules `Sensor]
