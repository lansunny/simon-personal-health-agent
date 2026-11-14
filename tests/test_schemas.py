import unittest

from pydantic import ValidationError

from app.schemas import DailyRecordInput, UserProfileInput


class InputContractTests(unittest.TestCase):
    def profile(self, **changes):
        values = dict(
            age=25, height_cm=170, baseline_weight_kg=70,
            baseline_date="2026-09-28", goal="build_habits",
            available_activity_days=3, minutes_per_session=30,
        )
        return UserProfileInput(**(values | changes))

    def test_missing_activity_is_not_zero(self):
        missing = DailyRecordInput(record_date="2026-09-30")
        zero = DailyRecordInput(record_date="2026-09-30", activity_minutes=0)
        self.assertIsNone(missing.activity_minutes)
        self.assertEqual(zero.activity_minutes, 0)
        self.assertNotEqual(missing.model_dump(), zero.model_dump())

    def test_nonpositive_and_nonfinite_weight_rejected(self):
        for value in (-1, 0, float("nan"), float("inf")):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                DailyRecordInput(record_date="2026-09-30", weight_kg=value)

    def test_impossible_daily_durations_rejected(self):
        for change in ({"sleep_hours": 25}, {"activity_minutes": -1}, {"activity_minutes": 1441}):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                DailyRecordInput(record_date="2026-09-30", **change)

    def test_profile_outside_adult_scope_rejected(self):
        with self.assertRaises(ValidationError):
            self.profile(age=17)

    def test_unknown_fields_do_not_silently_disappear(self):
        with self.assertRaises(ValidationError):
            DailyRecordInput(record_date="2026-09-30", weight=70)

    def test_user_identity_is_not_accepted_from_profile_payload(self):
        with self.assertRaises(ValidationError):
            self.profile(user_id="someone-else")

    def test_weekly_days_out_of_range_rejected(self):
        with self.assertRaises(ValidationError):
            self.profile(available_activity_days=8)

    def test_unknown_support_need_stays_unknown(self):
        self.assertIsNone(self.profile().needs_professional_support)

    def test_json_roundtrip_preserves_contract(self):
        original = self.profile()
        restored = UserProfileInput.model_validate_json(original.model_dump_json())
        self.assertEqual(restored, original)

    def test_blank_notes_rejected(self):
        with self.assertRaises(ValidationError):
            DailyRecordInput(record_date="2026-09-30", meal_notes="   ")


if __name__ == "__main__":
    unittest.main()
