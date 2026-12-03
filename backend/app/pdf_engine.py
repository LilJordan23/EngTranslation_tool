"""Pure CPU layout engine: geometry extraction → column and segment → mask → erase and backfill.

The implementation has been split into the `app.pdf` sub-package according to responsibilities; the original import path and `python -m app.pdf_engine` are retained here.
The self-check entry does not need to be modified by the caller.
"""

from __future__ import annotations

from .pdf import cli, extract, fonts, io, model, rewrite, tables

_MODULES = (model, fonts, tables, io, extract, rewrite, cli)


def __getattr__(name: str):
    for module in _MODULES:
        if name in vars(module):
            return vars(module)[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


from .pdf.cli import _main

if __name__ == "__main__":
    raise SystemExit(_main())
