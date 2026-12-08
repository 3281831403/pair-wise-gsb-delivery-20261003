"""
tls_sampling
============

Offline analysis of thread-local storage (TLS) using controlled samples.

The ELF template of a shared object only explains the *initial* image of its
PT_TLS segment.  The value a thread actually observes at a stop point is a
runtime fact that must be captured externally.  This package combines:

* :mod:`tls_sampling.elf_template` - ELF PT_TLS / STT_TLS metadata via
  pyelftools (initial values only, read straight from the file).
* :mod:`tls_sampling.samples` - streaming access to JSONL sample logs holding
  load (image) and register/memory records captured by a live debugger.
* :mod:`tls_sampling.analyzer` - per-thread, per-variable reports that join the
  two, keeping a sample id on every value so each result can be traced back to
  the exact sample it came from.

Everything here is strictly read-only: the observed process is never touched.
"""
from .analyzer import TlsAnalyzer
from .elf_template import TlsTemplate, TlsTemplateError
from .model import (
    InstanceState,
    TlsSymbolInfo,
    VariableRef,
)
from .samples import SampleLog, SampleRecord

__all__ = [
    'InstanceState',
    'SampleLog',
    'SampleRecord',
    'TlsAnalyzer',
    'TlsSymbolInfo',
    'TlsTemplate',
    'TlsTemplateError',
    'VariableRef',
]
