"""Allow `python -m shelfsignal ...` execution with zero runpy RuntimeWarning."""

from shelfsignal.cli.main import cli

if __name__ == "__main__":
    cli()
