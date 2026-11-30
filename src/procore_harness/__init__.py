"""An agent harness that opens and closes Procore tickets."""


def main() -> None:
    """The `procore-harness` console script: run the CLI and exit with its code."""
    from procore_harness.cli import main as run

    raise SystemExit(run())
