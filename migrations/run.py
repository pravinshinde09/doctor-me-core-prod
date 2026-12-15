"""Run data migrations (FutureImplementation.md §38).

Dry run (default, read-only):
    python -m migrations.run all
    python -m migrations.run 001 --uid <uid>

Apply (writes!). Take a Firestore export/backup first:
    python -m migrations.run 001 --apply --project <firebase-project-id>

Migrations are idempotent: re-running skips documents already migrated.
Nothing is ever deleted. UIDs are masked in the output.
"""
import argparse
import json
import sys
from collections import Counter

from migrations import m001_daily_report_dates, m002_meal_entries, m003_profile_codes

MIGRATIONS = {"001": m001_daily_report_dates, "002": m002_meal_entries, "003": m003_profile_codes}
BATCH_SIZE = 400  # Firestore limit is 500 writes per batch


def mask(uid):
    return uid[:4] + "…" if len(uid) > 4 else "…"


def apply_writes(db, writes):
    batch, pending = db.batch(), 0
    for op, path, data in writes:
        ref = db.document(path) if hasattr(db, "document") else _ref(db, path)
        if op == "create":
            batch.set(ref, data)
        else:  # 'mark' / 'update'
            batch.update(ref, data)
        pending += 1
        if pending == BATCH_SIZE:
            batch.commit()
            batch, pending = db.batch(), 0
    if pending:
        batch.commit()


def _ref(db, path):
    parts = path.split("/")
    ref = db.collection(parts[0]).document(parts[1])
    for i in range(2, len(parts), 2):
        ref = ref.collection(parts[i]).document(parts[i + 1])
    return ref


def run(db, keys, apply=False, only_uid=None, out=print):
    summary = {}
    for key in keys:
        module = MIGRATIONS[key]
        uids = [only_uid] if only_uid else module.users(db)
        ops, totals, per_user = Counter(), Counter(), []
        for uid in uids:
            writes, stats = module.plan(db, uid)
            ops.update(op for op, _, _ in writes)
            for k, v in stats.items():
                if isinstance(v, int):
                    totals[k] += v
            if writes:
                per_user.append({"user": mask(uid), "writes": len(writes),
                                 **{k: v for k, v in stats.items() if v}})
            if apply and writes:
                apply_writes(db, writes)
        summary[module.NAME] = {"mode": "APPLIED" if apply else "DRY RUN", "users_scanned": len(uids),
                                "users_with_changes": len(per_user), "writes": dict(ops),
                                "totals": dict(totals), "users": per_user[:20]}
        out(json.dumps({module.NAME: summary[module.NAME]}, indent=2, ensure_ascii=False, default=str))
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("migration", choices=[*MIGRATIONS, "all"])
    parser.add_argument("--apply", action="store_true", help="write changes (default: dry run)")
    parser.add_argument("--project", help="required with --apply; must match the service account's project")
    parser.add_argument("--uid", help="limit to one user")
    args = parser.parse_args(argv)

    from doctor_me.integrations.firebase import get_app, get_db
    project = get_app().project_id
    if args.apply and args.project != project:
        sys.exit(f"Refusing to write: pass --project {project} to confirm the target project.")

    keys = list(MIGRATIONS) if args.migration == "all" else [args.migration]
    print(f"Project: {project} | {'APPLY' if args.apply else 'DRY RUN (no writes)'}")
    run(get_db(), keys, apply=args.apply, only_uid=args.uid)


if __name__ == "__main__":
    main()
