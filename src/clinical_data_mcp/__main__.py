"""Minimal executable entry point: ``python -m clinical_data_mcp``."""

from clinical_data_mcp import __version__


def main() -> int:
    print(f"clinical-data-mcp {__version__}")
    print("M0 scaffold: no dataset, tools, security layer or model integration yet.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
