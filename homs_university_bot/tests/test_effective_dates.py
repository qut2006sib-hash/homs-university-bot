"""Date boundaries and superseded editions, with no live university data."""

from datetime import date, datetime, timezone
from unittest.mock import patch

from helpers import StoreTestCase, add_real
from homs_bot.pipeline import ask


class EffectiveDatesTest(StoreTestCase):
    def setUp(self):
        super().setUp()
        add_real(self.store, wording="ما النص الساري", body="النص الأول")

    def replace(self, n=2, **fields):
        self.store.add_answer(
            id=f"v{n}", intent_id="intent_rule", version=n,
            supersedes_answer_id="ans_rule" if n == 2 else f"v{n - 1}",
            body_ar=f"النص رقم {n}", status=fields.pop("status", "approved"),
            source_id=fields.pop("source_id", "src_rule"), **fields,
        )

    def query(self, day=None):
        return ask(self.store, self.settings, telegram_user_id=1,
                   text="ما النص الساري", today=date.fromisoformat(day) if day else None)

    def test_expired_middle_edition_does_not_conflict_with_latest(self):
        self.replace(effective_from="2026-03-01", effective_to="2026-06-30")
        self.replace(3, effective_from="2026-08-01")
        self.assertEqual(self.query("2026-02-28").answer_id, "ans_rule")
        self.assertEqual(self.query("2026-03-01").answer_id, "v2")
        self.assertEqual(self.query("2026-06-30").answer_id, "v2")
        self.assertEqual(self.query("2026-08-01").answer_id, "v3")

    def test_gap_requires_review_instead_of_resurrecting_old_text(self):
        self.replace(effective_from="2026-03-01", effective_to="2026-06-30")
        self.replace(3, effective_from="2026-08-01")
        gap = self.query("2026-07-01")
        self.assertEqual(gap.outcome, "no_verified_answer")
        self.assertTrue(gap.needs_review)
        self.assertNotIn("النص الأول", gap.text)

    def test_active_successor_supersedes_through_retired_link(self):
        self.replace(status="retired")
        self.replace(3, effective_from="2026-08-01")
        self.assertEqual(self.query("2026-08-01").answer_id, "v3")

    def test_source_controls_both_boundaries(self):
        self.store.add_source(id="later", title="تجربة", issuer="اختبار",
                              review_status="approved", effective_from="2026-04-02",
                              effective_to="2026-04-30")
        self.replace(source_id="later", effective_from="2026-03-01")
        self.assertEqual(self.query("2026-04-01").answer_id, "ans_rule")
        self.assertEqual(self.query("2026-04-02").answer_id, "v2")
        self.assertEqual(self.query("2026-04-30").answer_id, "v2")
        self.assertEqual(self.query("2026-05-01").outcome, "no_verified_answer")

    def test_no_overlap_or_invalid_date_cannot_displace_old_text(self):
        self.store.add_source(id="past", title="تجربة", issuer="اختبار",
                              review_status="approved", effective_to="2026-02-28")
        self.replace(source_id="past", effective_from="2026-03-01")
        self.assertEqual(self.query("2026-04-01").answer_id, "ans_rule")
        self.replace(effective_from="2026-02-30")
        self.assertEqual(self.query("2026-04-01").answer_id, "ans_rule")

    def test_switch_at_damascus_midnight_even_on_a_utc_host(self):
        self.replace(effective_from="2026-04-02")
        for hour, minute, expected in [(20, 59, "ans_rule"), (21, 0, "v2")]:
            instant = datetime(2026, 4, 1, hour, minute, tzinfo=timezone.utc)
            with self.subTest(instant=instant), patch("homs_bot.pipeline.datetime", create=True) as clock, \
                    patch("homs_bot.pipeline.date") as host:
                host.today.return_value = instant.date()
                clock.now.side_effect = lambda tz: instant.astimezone(tz)
                self.assertEqual(self.query().answer_id, expected)
                self.assertEqual(self.query("2026-04-01").answer_id, "ans_rule")

    def test_unapproved_source_or_demo_cannot_suppress_current_answer(self):
        self.store.add_source(id="draft", title="تجربة", issuer="اختبار", review_status="draft")
        self.replace(source_id="draft", effective_from="2026-03-01")
        self.assertEqual(self.query("2026-04-01").answer_id, "ans_rule")
        self.replace(is_synthetic=True, effective_from="2026-03-01")
        self.assertEqual(self.query("2026-04-01").answer_id, "ans_rule")
