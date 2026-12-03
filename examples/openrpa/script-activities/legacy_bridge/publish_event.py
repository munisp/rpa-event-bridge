"""OpenRPA input: source, event_type, record_id, version, payload, idempotency_key."""
import bridge_activity

args = rpa_args if isinstance(rpa_args, dict) else {}
body = {
    "source": args["source"],
    "event_type": args["event_type"],
    "record_id": args["record_id"],
    "version": str(args["version"]),
    "payload": args.get("payload", {}),
}
rpa_result = bridge_activity.call(
    "/api/v1/events", "POST", body, args.get("idempotency_key")
)
