"""Terminal daily-entry tool (pre-app prototype; not part of the API).

    pip install -r requirements-cli.txt
    python -m doctor_me.cli.daily_entry
"""
import pandas as pd

from doctor_me.cli.daily_entry_storage import get_last_n_entries, save_daily_entry
from doctor_me.cli.user_input import take_user_input
from doctor_me.cli.weekly_report import generate_weekly_report_from_df
from doctor_me.services.daily_note_service import generate_daily_note

USER_ID = "demo_user_001"  # later replace with Firebase Auth UID

def main():
    print("\n=== AI Health Tracker ===\n")

    new_row = take_user_input()

    new_row["Additional Notes"] = generate_daily_note(new_row)

    save_daily_entry(USER_ID, new_row)

    print("\n✅ Daily entry saved!\n")
    print("Today's Note:\n", new_row["Additional Notes"])

    last_7 = get_last_n_entries(USER_ID, 7)

    if last_7:
        df = pd.DataFrame(last_7)
        print("\n===== WEEKLY HEALTH SUMMARY =====\n")
        print(generate_weekly_report_from_df(df))


if __name__ == "__main__":
    main()