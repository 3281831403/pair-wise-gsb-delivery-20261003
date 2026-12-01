"""Module entry point for ``python -m diagnostics``."""

from .callback_timeline import main, parse_args

raise SystemExit(main(parse_args().output_dir))
