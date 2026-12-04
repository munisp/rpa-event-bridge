"""Draft and dry-run the PDF → healthcare rules → RPA action chain.

Set BRIDGE_URL and BRIDGE_API_KEY. This example has no clinical or RPA side effects.
Activation is deliberately separate:
BRIDGE_APPROVER=release-owner python examples/sdk_healthcare_workflow.py --activate

The external service owns clinical rules. Provision HEALTHCARE_RULES_URL and its
OAuth2 credentials only in the isolated action workers' secrets manager.
"""

import argparse
import json
import os
from pathlib import Path

from legacy_bridge import LegacyBridgeClient


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--activate", action="store_true", help="Activate after preview with a separate approver")
    args = parser.parse_args()
    rule = json.loads(Path(__file__).with_name("healthcare_decision_rule.json").read_text())
    with LegacyBridgeClient(os.environ["BRIDGE_URL"], os.environ["BRIDGE_API_KEY"]) as client:
        draft = client.save_action_rule(rule)
        preview = client.preview_actions("record.changed", {
            "client_id": "acme", "document_type": "clinical_stay", "document_id": "stay-preview",
            "document_ref": "a" * 64, "schema_id": "healthcare-stay", "schema_version": 1,
            "profile_id": "acme-clinical-stay", "profile_version": 1,
            "internal_note": "excluded by the payload allowlist",
        })
        print({
            "rule_id": draft["rule_id"], "version": draft["version"], "status": draft["status"],
            "preview_matches": preview["matched"], "side_effects": 0,
        })
        if args.activate:
            approver = os.environ.get("BRIDGE_APPROVER", "")
            if not approver:
                raise SystemExit("Set BRIDGE_APPROVER to a different actor before activation")
            activated = client.activate_action_rule(
                draft["rule_id"], version=draft["version"], actor=approver,
            )
            print({"rule_id": activated["rule_id"], "version": activated["version"], "status": activated["status"]})


if __name__ == "__main__":
    main()
