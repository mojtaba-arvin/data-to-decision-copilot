"""Run the installed package's real AWS S3 archive qualification."""

if __name__ == "__main__":
    raise SystemExit(__import__("d2d.aws_s3_qualification", fromlist=["main"]).main())
