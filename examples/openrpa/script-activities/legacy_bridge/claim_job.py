"""Claim the next durable UI job. Returns None when no work is available."""
import bridge_activity

args = rpa_args if isinstance(rpa_args, dict) else {}
rpa_result = bridge_activity.call("/api/v1/openrpa/jobs/claim", "POST", {
    "robot_id": args["robot_id"],
    "target_system": args["target_system"],
    "lease_seconds": int(args.get("lease_seconds", 180)),
}).get("job")
