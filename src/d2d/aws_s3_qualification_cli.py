"""Argument parser for the optional real-AWS S3 qualification command."""

from __future__ import annotations

import argparse
from pathlib import Path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Qualify a real AWS S3 archive account and exact-version runtime restore."
    )
    parser.add_argument("--bucket", required=True)
    parser.add_argument("--prefix", required=True)
    parser.add_argument("--region", required=True)
    parser.add_argument("--guard-account-id", required=True)
    parser.add_argument("--admin-profile", required=True)
    parser.add_argument("--workload-profile", required=True)
    parser.add_argument("--workload-admin-profile", required=True)
    parser.add_argument("--workload-role-arn", required=True)
    parser.add_argument("--cloudtrail-trail-arn", required=True)
    parser.add_argument(
        "--object-lock-mode",
        choices=("GOVERNANCE", "COMPLIANCE", "none"),
        required=True,
    )
    parser.add_argument("--object-lock-days", type=int, default=0)
    parser.add_argument("--age-recipient", required=True)
    parser.add_argument("--age-identity-file", type=Path, required=True)
    parser.add_argument("--restore-output", type=Path, required=True)
    parser.add_argument("--report-output", type=Path, required=True)
    return parser
