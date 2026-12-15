"""Retention clean-up (FutureImplementation.md §22, §27).

  * ai_analysis_logs older than config.LOG_RETENTION_DAYS
  * food_detections past their expiresAt (24 h AI cache)
  * expired per-user rate-limit windows

Dry run (default, read-only):  python -m maintenance.purge
Delete:                        python -m maintenance.purge --apply

Not scheduled automatically (no scheduler in V1); run it periodically, e.g. a
daily cron / Cloud Scheduler job once the backend is deployed (§43 Q3).
"""
import argparse
from datetime import timedelta

from doctor_me import config
from doctor_me.core import timeutil


def plan(db, now=None):
    now = now or timeutil.utcnow()
    cutoff = now - timedelta(days=config.LOG_RETENTION_DAYS)
    targets = {"ai_analysis_logs": [], "food_detections": [], "rate_limits": []}
    for user in db.collection("ai_analysis_logs").list_documents():
        for d in user.collection("logs").stream():
            created = timeutil.as_utc((d.to_dict() or {}).get("createdAt"))
            if created and created < cutoff:
                targets["ai_analysis_logs"].append(d.reference)
    for user in db.collection("food_detections").list_documents():
        for d in user.collection("items").stream():
            expires = timeutil.as_utc((d.to_dict() or {}).get("expiresAt"))
            if expires and expires < now:
                targets["food_detections"].append(d.reference)
    for user in db.collection("rate_limits").list_documents():
        for d in user.collection("windows").stream():
            window = (d.to_dict() or {}).get("window")
            if isinstance(window, int):
                cutoff_window = int((now.timestamp() - config.AI_RATE_LIMIT_WINDOW_SECONDS) //
                                    config.AI_RATE_LIMIT_WINDOW_SECONDS)
                if window < cutoff_window:
                    targets["rate_limits"].append(d.reference)
    return targets


def run(db, apply=False, out=print):
    targets = plan(db)
    for name, refs in targets.items():
        out(f"{name}: {len(refs)} document(s) {'deleted' if apply else 'would be deleted'}")
        if apply:
            for ref in refs:
                ref.delete()
    return {k: len(v) for k, v in targets.items()}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="delete (default: dry run)")
    args = parser.parse_args(argv)
    from doctor_me.integrations.firebase import get_db
    print(f"Retention: logs {config.LOG_RETENTION_DAYS} days | {'APPLY' if args.apply else 'DRY RUN (no deletes)'}")
    run(get_db(), apply=args.apply)


if __name__ == "__main__":
    main()
