"""Complete a claimed job as successful, retry, or failed."""
import bridge_activity

args = rpa_args if isinstance(rpa_args, dict) else {}
job_id = args["job_id"]
body = {
    "robot_id": args["robot_id"],
    "status": args["status"],
    "receipt": args.get("receipt", {}),
    "error": args.get("error", ""),
}
if args.get("target_record_id"):
    body["target_record_id"] = args["target_record_id"]
if args.get("target_version"):
    body["target_version"] = args["target_version"]
rpa_result = bridge_activity.call(
    "/api/v1/openrpa/jobs/" + job_id + "/complete", "POST", body
)
