"""Resolve sources from the checkout and save artifacts under an ignored run directory."""
import os
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent
REPO = PACKAGE.parents[2]
BUILD_CHECKOUT = Path(os.environ.get("BUILD_CHECKOUT", REPO)).resolve()
DATA_CHECKOUT = Path(os.environ.get("MINILM_DATA_CHECKOUT", REPO)).resolve()
RUNS = Path(os.environ.get("MINILM_RUNS", REPO / "runs/minilm-tuning")).resolve()
TOKEN_OUTPUT = RUNS / "token-sort"
INTRA_OUTPUT = RUNS / "intra-op"
DIAG_OUTPUT = RUNS / "diagnosis"
