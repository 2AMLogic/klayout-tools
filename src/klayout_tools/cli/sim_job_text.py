"""Text rendering of ``klt sim --job-status`` and of a sharded
``--submit-only`` receipt (split out of sim_cmd.py for the file-size
ratchet, issues #5036 and #9904)."""


def print_job_status_text(status: dict) -> None:
    print(f"job: {status['job_id']}  state: {status['state']}")
    for key in ("detail", "elapsed_seconds", "updated_at"):
        if key in status:
            print(f"{key}: {status[key]}")
    instance = status.get("instance") or {}
    if instance:
        kind = instance.get("instance_type", "-")
        where = instance.get("region", "-")
        print(f"instance: {kind} ({instance.get('lifecycle', '-')}, {where})")


def print_sharded_submitted_text(report: dict) -> None:
    """The sharded ``--submit-only`` receipt: one line per shard, then the
    shard map a later ``--attach`` collects (issue #9904)."""
    print(f"submitted: {len(report['shards'])} shards  units: {report['unit_count']}")
    for shard in report["shards"]:
        state = shard.get("state")
        note = f"  state: {state}" if state not in (None, "launched") else ""
        print(
            f"  shard {shard['index']}: {shard['job_id']}  "
            f"units: {shard['unit_count']}  job: {shard['job_uri']}{note}"
        )
    print(f"shard map: {report['manifest_path']}")
    print(f"collect with: klt sim <request> --attach {report['manifest_path']}")
