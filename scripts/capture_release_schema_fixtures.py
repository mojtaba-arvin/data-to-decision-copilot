"""Run the installed package's first-release schema fixture capture."""

import runpy


if __name__ == "__main__":
    runpy.run_module("d2d.release_fixtures", run_name="__main__")
