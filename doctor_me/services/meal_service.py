from doctor_me.repositories import meal_repository, profile_repository


def save_meal(user_id, meal_type, food, quantity, unit, nutrition,
              tags=(), tags_source="ai", detected_by_ai=False, detection_id=None, skipped=False):
    """Store a canonical meal entry at meals/{uid}/entries/{id}; returns the entry id."""
    entry = meal_repository.build_entry(
        meal_type, food, quantity, unit, nutrition,
        profile_repository.get_timezone(user_id),
        detected_by_ai=detected_by_ai,
    )
    # tagsSource is always set for tagged entries: an empty list then means
    # "checked, no tags", not "unknown" (legacy/pre-Phase-3 entries lack the key).
    entry.update({"tags": list(tags), "tagsSource": None if skipped else tags_source, "skipped": skipped})
    if detection_id:
        entry["detectionId"] = detection_id
    if skipped:
        entry.update({"food": None, "quantity": 0, "unit": None})
    return meal_repository.add_entry(user_id, entry)
