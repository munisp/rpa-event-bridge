"""Process and annotate one Training Studio sample through the SDK.

Usage: BRIDGE_URL=... BRIDGE_API_KEY=... python examples/sdk_training.py \
  DOCUMENT ANNOTATION_JSON CLIENT_ID DOCUMENT_TYPE SCHEMA_ID PROFILE_ID

ANNOTATION_JSON contains expected_fields plus optional accepted_aliases,
rejected_aliases, and absent_fields. Set BRIDGE_SAMPLE_SPLIT=evaluation to score
that held-out sample. No policy is activated by this example.
"""

import json
import os
from pathlib import Path
import sys

from legacy_bridge import LegacyBridgeClient


def main() -> None:
    if len(sys.argv) != 7:
        raise SystemExit(
            "Usage: python examples/sdk_training.py DOCUMENT ANNOTATION_JSON "
            "CLIENT_ID DOCUMENT_TYPE SCHEMA_ID PROFILE_ID"
        )
    document = Path(sys.argv[1])
    annotation = json.loads(Path(sys.argv[2]).read_text())
    options = {}
    if os.environ.get("BRIDGE_SCHEMA_VERSION"):
        options["schema_version"] = int(os.environ["BRIDGE_SCHEMA_VERSION"])
    if os.environ.get("BRIDGE_PROFILE_VERSION"):
        options["profile_version"] = int(os.environ["BRIDGE_PROFILE_VERSION"])
    split = os.environ.get("BRIDGE_SAMPLE_SPLIT", "training")
    actor = os.environ.get("BRIDGE_ACTOR", "sdk-reviewer")
    with LegacyBridgeClient(
        os.environ["BRIDGE_URL"], os.environ["BRIDGE_API_KEY"], timeout=120,
    ) as client:
        sample = client.create_training_sample(
            document, client_id=sys.argv[3], document_type=sys.argv[4],
            schema_id=sys.argv[5], profile_id=sys.argv[6], split=split, **options,
        )
        annotated = client.annotate_training_sample(
            sample["sample_id"], annotation["expected_fields"],
            accepted_aliases=annotation.get("accepted_aliases", {}),
            rejected_aliases=annotation.get("rejected_aliases", {}),
            absent_fields=annotation.get("absent_fields", []), actor=actor,
        )
        print({"sample_id": sample["sample_id"], "status": annotated["status"],
               "split": annotated["split"],
               "expected_fields": len(annotated["expected_fields"]),
               "absent_fields": len(annotated["absent_fields"])})
        if split == "evaluation":
            evaluation = client.evaluate_training_policy({
                "name": os.environ.get("BRIDGE_EVALUATION_NAME", "SDK held-out evaluation"),
                "schema_id": sample["schema_id"], "schema_version": sample["schema_version"],
                "profile_id": sample["profile_id"], "profile_version": sample["profile_version"],
                "sample_ids": [sample["sample_id"]], "actor": actor,
            })
            print({"evaluation_id": evaluation["evaluation_id"],
                   "field_accuracy": evaluation["field_accuracy"],
                   "exact_match_rate": evaluation["exact_match_rate"],
                   "required_completion_rate": evaluation["required_completion_rate"],
                   "validation_pass_rate": evaluation["validation_pass_rate"],
                   "human_review_rate": evaluation["human_review_rate"]})
        elif annotation["expected_fields"]:
            revision = client.build_training_revision(sample["sample_id"], actor=actor)
            profile = revision["profile"]
            print({"profile_id": profile["profile_id"], "version": profile["version"],
                   "status": profile["status"], "activation": "requires a separate approver"})


if __name__ == "__main__":
    main()
