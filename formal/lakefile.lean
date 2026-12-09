import Lake

open Lake DSL

package uint8Sampling {
  version := v!"1.0.0"
}

@[default_target]
lean_lib Uint8SamplingWrap where
  globs := #[.one `Uint8SamplingWrap]
