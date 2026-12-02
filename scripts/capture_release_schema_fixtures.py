"""Run the installed package's first-release schema fixture capture."""

if __name__ == "__main__":
    raise SystemExit(__import__("d2d.release_fixtures", fromlist=["main"]).main())
