"""Use aiogram's real keyboards with local, in-memory student conversations."""

from dataclasses import replace
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from helpers import StoreTestCase, add_real
from homs_bot import handlers, keyboards
from homs_bot.catalog import Labeled, load_catalog
from homs_bot.models import AskResult, Button, StudentContext
from homs_bot.pipeline import ask


def click(data, user_id=42):
    return SimpleNamespace(
        data=data, from_user=SimpleNamespace(id=user_id), answer=AsyncMock(),
        message=SimpleNamespace(edit_text=AsyncMock(), answer=AsyncMock()),
    )


def first(markup):
    return markup.inline_keyboard[0][0]


class TelegramTest(StoreTestCase, IsolatedAsyncioTestCase):
    def assert_fits(self, markup):
        for row in markup.inline_keyboard:
            for button in row:
                size = len(button.callback_data.encode("utf-8"))
                self.assertIn(size, range(1, 65), button.text)
                self.assertTrue(button.callback_data.isascii())

    def test_existing_catalog_and_menus_fit(self):
        for prefix in ("onb", "edit"):
            for page in range(4):
                self.assert_fits(keyboards.faculty_keyboard(prefix, page))
            self.assert_fits(keyboards.year_keyboard(prefix))
            self.assert_fits(keyboards.system_keyboard(prefix))
            self.assert_fits(keyboards.specialization_keyboard(prefix, "informatics"))
        self.assert_fits(keyboards.edit_menu_keyboard())
        self.assert_fits(keyboards.delete_confirm_keyboard())

    def test_long_label_does_not_change_short_callback(self):
        title = "عنوان عربي طويل " * 5
        result = AskResult("confirm", "", interaction_id=7,
                           buttons=[Button("confirm", title, intent_id="fees")])
        button = first(keyboards.result_keyboard(result))
        self.assertEqual(button.text, title)
        self.assertEqual(button.callback_data, "ok:7:fees")

    def test_exact_telegram_limit_and_one_byte_over(self):
        for size in (64, 65):
            value = "a" * (size - len("ok:7:"))
            result = AskResult("confirm", "", interaction_id=7,
                               buttons=[Button("confirm", "تأكيد", intent_id=value)])
            menu = keyboards.result_keyboard(result)
            data = first(menu).callback_data
            self.assert_fits(menu)
            self.assertEqual(data == f"ok:7:{value}", size == 64)

    def test_largest_interaction_with_long_codes(self):
        value = "هندسة البرمجيات والذكاء الاصطناعي"
        result = AskResult("need_context", "", interaction_id=2**63 - 1, buttons=[
            Button("context", "اختصاص", field="specialization_code", value=value),
            Button("clarify", "خيار", intent_id="x" * 150),
            Button("confirm", "تأكيد", intent_id=value),
        ])
        self.assert_fits(keyboards.result_keyboard(result))

    async def test_onboarding_and_edit_work_with_long_catalog_code(self):
        code = "كلية_تجريبية_" * 5
        item = Labeled(code, "كلية تجريبية")
        catalog = replace(load_catalog(), faculties=(item,))
        with patch.object(keyboards, "load_catalog", return_value=catalog), \
                patch.object(handlers, "load_catalog", return_value=catalog):
            menu = keyboards.faculty_keyboard("onb", 0)
            self.assert_fits(menu)
            callback = click(first(menu).callback_data)
            await handlers.onboarding(callback, self.store)
            self.assertEqual(self.store.get_context(42).faculty_code, code)
            callback.answer.assert_awaited_once()
            await handlers.edit_context(click("edit:year:3"), self.store)
            self.assertEqual(self.store.get_context(42).academic_year, "3")

    async def test_missing_field_round_trip_and_stale_click(self):
        code = "هندسة البرمجيات والذكاء الاصطناعي"
        add_real(self.store, specialization_code=code, body="جواب الاختصاص")
        self.store.save_context(StudentContext(42, faculty_code="informatics"))
        result = ask(self.store, self.settings, telegram_user_id=42, text="كيف أقدم الطلب الرسمي")
        menu = keyboards.result_keyboard(result)
        self.assert_fits(menu)
        data = first(menu).callback_data
        other = click(data, user_id=43)
        await handlers.fill_needed_context(other, self.store, self.settings)
        self.assertIsNone(self.store.get_context(43))
        other.message.edit_text.assert_not_awaited()
        callback = click(data)
        await handlers.fill_needed_context(callback, self.store, self.settings)
        callback.answer.assert_awaited_once()
        self.assertIn("جواب الاختصاص", callback.message.edit_text.await_args.args[0])
        self.assertEqual(self.store.get_context(42).specialization_code, code)
        await handlers.fill_needed_context(click(data), self.store, self.settings)
        self.assertEqual(len(self.store.list_recent_interactions(42)), 2)

    async def test_unavailable_choice_leaves_context_unchanged(self):
        add_real(self.store, study_system="regular")
        result = ask(self.store, self.settings, telegram_user_id=42, text="كيف أقدم الطلب الرسمي")
        data = first(keyboards.result_keyboard(result)).callback_data
        self.store.set_answer_status("ans_rule", "retired")
        await handlers.fill_needed_context(click(data), self.store, self.settings)
        self.assertIsNone(self.store.get_context(42))

    async def test_confirmation_only_accepts_the_offered_intent(self):
        code = "وثائق_التسجيل" * 5
        add_real(self.store, code=code, body="الجواب المقصود")
        add_real(self.store, code="different", wording="سؤال مختلف")
        scores = SimpleNamespace(score=lambda query, candidate: 0.7 if "الطلب" in candidate else 0)
        result = ask(self.store, self.settings, telegram_user_id=42, text="الطلب", similarity=scores)
        self.assertEqual(result.outcome, "confirm")
        invalid = click(f"ok:{result.interaction_id}:different")
        await handlers.choose_intent(invalid, self.store, self.settings)
        self.assertEqual(len(self.store.list_recent_interactions(42)), 1)
        menu = keyboards.result_keyboard(result)
        self.assert_fits(menu)
        callback = click(first(menu).callback_data)
        await handlers.choose_intent(callback, self.store, self.settings)
        self.assertIn("الجواب المقصود", callback.message.edit_text.await_args.args[0])
        self.assertEqual(self.store.list_recent_interactions(42)[0].intent_id, f"intent_{code}")

    async def test_unrecognized_fields_or_pages_do_not_save_context(self):
        for data in ("onb:fac:unknown", "onb:year:3:extra", "onb:facpage:-1",
                     "edit:facpage", "edit:facpage:999", "edit:facpage:text",
                     "edit:spec:software", "edit:sys:unknown"):
            with self.subTest(data=data):
                callback = click(data)
                handler = handlers.onboarding if data.startswith("onb:") else handlers.edit_context
                await handler(callback, self.store)
                callback.answer.assert_awaited_once()
                self.assertIsNone(self.store.get_context(42))
                callback.message.edit_text.assert_not_awaited()

    async def test_obsolete_or_incomplete_action_is_acknowledged(self):
        for handler, data, args in (
            (handlers.fill_needed_context, "need:23", (self.settings,)),
            (handlers.choose_intent, "pick:xx:docs", (self.settings,)),
            (handlers.reject_intent, "no:missing", ()),
            (handlers.feedback, "fb:9223372036854775808:helpful", ()),
            (handlers.feedback, "fb:42", ()),
        ):
            with self.subTest(data=data):
                callback = click(data)
                await handler(callback, self.store, *args)
                callback.answer.assert_awaited_once()
                callback.message.edit_text.assert_not_awaited()
        self.assertEqual(self.store.list_recent_interactions(42), [])

    async def test_real_router_from_question_to_answer_and_feedback(self):
        from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage
        from aiogram.types import CallbackQuery, Message

        add_real(self.store, wording="كيف بقدم الطلب", study_system="regular", body="نص تجريبي")
        bot = AsyncMock()
        bot.id = 99
        user = {"id": 42, "first_name": "اختبار", "is_bot": False}
        message = {"message_id": 1, "date": 1775000000, "from": user,
                   "chat": {"id": 42, "type": "private"}, "text": "كيف بقدم الطلب"}
        dependencies = dict(store=self.store, settings=self.settings, bot=bot)
        event = Message.model_validate(message, context={"bot": bot})
        await handlers.router.propagate_event("message", event, **dependencies)
        sent = bot.await_args.args[0]
        self.assertIsInstance(sent, SendMessage)
        self.assertEqual(first(sent.reply_markup).text, "تعليم نظامي")

        async def press(button):
            bot.reset_mock()
            event = CallbackQuery.model_validate(
                {"id": "test", "from": user, "message": message,
                 "chat_instance": "local", "data": button.callback_data},
                context={"bot": bot},
            )
            await handlers.router.propagate_event("callback_query", event, **dependencies)
            self.assertEqual(bot.await_count, 2)
            self.assertIsInstance(bot.await_args_list[0].args[0], AnswerCallbackQuery)
            edited = bot.await_args.args[0]
            self.assertIsInstance(edited, EditMessageText)
            return edited

        answer = await press(first(sent.reply_markup))
        self.assertIn("نص تجريبي", answer.text)
        self.assertIn("مصدر اختبار", answer.text)
        await press(first(answer.reply_markup))
        self.assertEqual(self.store.list_recent_feedback(42)[0].verdict, "helpful")

    async def test_clarify_and_reject_do_not_record_two_decisions(self):
        add_real(self.store, code="a", wording="الأول")
        add_real(self.store, code="b", wording="الثاني")
        scores = SimpleNamespace(score=lambda query, candidate: 0.75)
        for choose in (True, False):
            result = ask(self.store, self.settings, telegram_user_id=42, text="استفسار",
                         similarity=scores)
            menu = keyboards.result_keyboard(result).inline_keyboard
            if choose:
                await handlers.choose_intent(click(menu[0][0].callback_data), self.store, self.settings)
            await handlers.reject_intent(click(menu[-1][0].callback_data), self.store)
            recorded = self.conn.execute(
                "SELECT chosen_intent_id FROM clarification_choices WHERE interaction_id = ?",
                (result.interaction_id,),
            ).fetchall()
            self.assertEqual(len(recorded), 1)
            self.assertEqual(recorded[0][0] is not None, choose)

    async def test_page_navigation_and_edit_menu(self):
        for data, expected in (("edit:yearpage", "edit:year:prep"),
                               ("edit:syspage", "edit:sys:regular"),
                               ("edit:facpage:1", "edit:fac:agriculture")):
            callback = click(data)
            await handlers.edit_context(callback, self.store)
            menu = callback.message.edit_text.await_args.kwargs["reply_markup"]
            self.assertEqual(first(menu).callback_data, expected)

    async def test_short_arabic_choice_from_older_keyboard_is_accepted(self):
        add_real(self.store, study_system="نظامي")
        result = ask(self.store, self.settings, telegram_user_id=42, text="كيف أقدم الطلب الرسمي")
        callback = click(f"need:{result.interaction_id}:study_system:نظامي")
        await handlers.fill_needed_context(callback, self.store, self.settings)
        self.assertEqual(self.store.get_context(42).study_system, "نظامي")
