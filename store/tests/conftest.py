import os
import sys
import tempfile
from pathlib import Path

# Tests always run against a throwaway SQLite file and never export telemetry.
_db_file = Path(tempfile.mkdtemp()) / "test.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_db_file}"
os.environ.pop("OTEL_EXPORTER_OTLP_ENDPOINT", None)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
