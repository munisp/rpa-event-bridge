"""Queue one document through the asynchronous control-plane intake.

BRIDGE_URL and BRIDGE_API_KEY are required. Optional BRIDGE_SCHEMA_ID and
BRIDGE_PROFILE_ID pin active policy IDs; otherwise the server resolves them.
"""

import os
from pathlib import Path
import sys

from legacy_bridge import LegacyBridgeClient


def main() -> None:
    if len(sys.argv) != 5:
        raise SystemExit("Usage: python examples/sdk_documents.py DOCUMENT RECORD_ID CLIENT_ID DOCUMENT_TYPE")
    path = Path(sys.argv[1])
    options = {
        "source": "custom_app",
        "client_id": sys.argv[3],
        "document_type": sys.argv[4],
    }
    if os.environ.get("BRIDGE_SCHEMA_ID"):
        options["schema_id"] = os.environ["BRIDGE_SCHEMA_ID"]
    if os.environ.get("BRIDGE_PROFILE_ID"):
        options["profile_id"] = os.environ["BRIDGE_PROFILE_ID"]
    with LegacyBridgeClient(
        os.environ["BRIDGE_URL"], os.environ["BRIDGE_API_KEY"], timeout=60,
    ) as client:
        job = client.submit_document(path, sys.argv[2], **options)
        # IDs/status are safe to print; extracted values and content stay in the control plane.
        print({"job_id": job["job_id"], "status": job["status"]})


if __name__ == "__main__":
    main()
