# Releases

## Unreleased

  - `Controller#close` now counts constructors which are still running as part of the closing generation. The pool waits for them to settle, retires the resulting resources exactly once, and raises `Controller::ClosedError` from acquisitions made after closing. A constructor which fails while the pool is closing re-raises that failure from `close` instead of reporting a successful physical close.

## v0.12.0

  - Use identity-based tracking for pooled resources and preserve insertion order when selecting available resources.

## v0.11.2
