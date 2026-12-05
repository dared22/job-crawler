"""Minimal Stage 1 Typer CLI stub replaced by cli-ui worker in Stage 2."""

from __future__ import annotations

import typer

app = typer.Typer(
    name="job-crawler",
    help="PashasJobAgent — standalone early-career job discovery and digest CLI.",
    no_args_is_help=True,
)


@app.callback()
def _root() -> None:
    """PashasJobAgent command group."""


def main() -> None:
    """Console script entrypoint."""
    app()
