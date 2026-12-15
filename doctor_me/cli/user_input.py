
NUMERIC_HINTS = {
    "Sleep Duration (hours)": float,
    "Morning Mood (1-5)": int,
    "Morning Energy (1-5)": int,
    "Afternoon Mood (1-5)": int,
    "Afternoon Energy (1-5)": int,
    "Evening Mood (1-5)": int,
    "Evening Energy (1-5)": int,
    "Screen Time After Dinner (min)": int,
    "Overall Stress (1-5)": int,
    "Overall Productivity (1-5)": int,
    "Overall Health (1-5)": int
}


CSV_COLUMNS = [
    "Date",
    "Wake-up Time",
    "Sleep Duration (hours)",
    "Bath Type",
    "Oral Care Method",
    "First Intake After Wake",
    "Exercise Done",
    "Exercise Type & Duration",
    "Breakfast",
    "Morning Beverage",
    "Morning Mood (1-5)",
    "Morning Energy (1-5)",
    "Morning Health Issues",
    "Lunch",
    "Afternoon Snacks",
    "Afternoon Mood (1-5)",
    "Afternoon Energy (1-5)",
    "Afternoon Health Issues",
    "Evening Activity",
    "Evening Snacks",
    "Evening Mood (1-5)",
    "Evening Energy (1-5)",
    "Dinner",
    "Screen Time After Dinner (min)",
    "Sleep Time",
    "Overall Stress (1-5)",
    "Overall Productivity (1-5)",
    "Overall Health (1-5)",
    "Additional Notes"
]


def take_user_input():
    data = {}

    print("\nEnter today's health data:\n")

    for col in CSV_COLUMNS:
        if col == "Additional Notes":
            continue

        while True:
            try:
                if col in NUMERIC_HINTS:
                    data[col] = NUMERIC_HINTS[col](input(f"{col}: "))
                else:
                    data[col] = input(f"{col}: ")
                break
            except ValueError:
                print("Invalid input. Try again.")

    return data
