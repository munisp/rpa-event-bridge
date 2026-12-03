"""Create and preview a governed event-action rule.

Set BRIDGE_URL and BRIDGE_API_KEY. Activation is a separate explicit operation:
BRIDGE_APPROVER=release-owner python examples/sdk_actions.py --activate
The approver must differ from the rule's created_by actor.
"""

import argparse
import json
import os
from pathlib import Path

from legacy_bridge import LegacyBridgeClient


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--activate", action="store_true", help="Activate the new draft after preview")
    args = parser.parse_args()
    rule = json.loads(Path(__file__).with_name("action_rule.json").read_text())
    with LegacyBridgeClient(os.environ["BRIDGE_URL"], os.environ["BRIDGE_API_KEY"]) as client:
        draft = client.save_action_rule(rule)
        preview = client.preview_actions("document.analyzed", {
            "client_id": "acme", "document_type": "invoice", "document_id": "preview-invoice",
            "fields": {"invoice_number": "INV-PREVIEW", "total": 100},
        })
        print({"rule_id": draft["rule_id"], "version": draft["version"],
               "status": draft["status"], "preview_matches": preview["matched"]})
        if args.activate:
            approver = os.environ.get("BRIDGE_APPROVER", "")
            if not approver:
                raise SystemExit("Set BRIDGE_APPROVER to a different actor before activation")
            activated = client.activate_action_rule(
                draft["rule_id"], version=draft["version"], actor=approver,
            )
            print({"rule_id": activated["rule_id"], "version": activated["version"],
                   "status": activated["status"]})


if __name__ == "__main__":
    main()
