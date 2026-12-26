"""Telegram conversation: context buttons, answers, clarification, and feedback."""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, ErrorEvent, Message

from homs_bot.answering import select_answer
from homs_bot.callbacks import MAX_BYTES, decimal_id, resolve_choice
from homs_bot.catalog import load_catalog
from homs_bot.config import Settings
from homs_bot.context_flow import (
    apply_context_field,
    context_summary,
    load_context,
    next_onboarding_field,
)
from homs_bot.db import Store
from homs_bot.keyboards import (
    PAGE_SIZE,
    delete_confirm_keyboard,
    edit_menu_keyboard,
    faculty_keyboard,
    result_keyboard,
    specialization_keyboard,
    system_keyboard,
    year_keyboard,
)
from homs_bot.models import Interaction, StudentContext
from homs_bot.pipeline import ask, record_feedback, reject_clarification, university_today

logger = logging.getLogger(__name__)
router = Router()

WELCOME = (
    "أهلاً بك في بوت جامعة حمص.\n"
    "بجاوب فقط من إجابات راجعها مختص واعتمدها. "
    "ما بخترع نظاماً أو موعداً أو رقم مادة.\n\n"
    "اختر كليتك. فيك تغيّر البيانات لاحقاً بالأمر /context، "
    "وتحذفها بالأمر /delete_my_data. ما بنخزّن اسمك."
)

FIELD_PROMPTS = {
    "faculty_code": "اختر الكلية.",
    "academic_year": "اختر السنة الدراسية.",
    "study_system": "اختر نظام الدراسة.",
    "specialization_code": "اختر الاختصاص. إذا ما انطبق، اختر «لم أحدد».",
}


def _welcome(settings: Settings) -> str:
    if not settings.allow_synthetic:
        return WELCOME
    return (
        WELCOME
        + "\n\nوضع التجربة شغال: إذا ظهر جواب مصطنع فرح يكون مكتوب عليه أنه ليس نظام الجامعة."
    )


async def _show(callback: CallbackQuery, text: str, markup=None) -> None:
    message = callback.message
    if message is not None:
        try:
            await message.edit_text(text, reply_markup=markup)
            return
        except Exception:
            logger.debug("edit failed; sending a new message")
    if message is not None:
        await message.answer(text, reply_markup=markup)


def _prompt_for(field: str, ctx: StudentContext, prefix: str):
    if field == "faculty_code":
        return FIELD_PROMPTS[field], faculty_keyboard(prefix, 0)
    if field == "academic_year":
        return FIELD_PROMPTS[field], year_keyboard(prefix)
    if field == "study_system":
        return FIELD_PROMPTS[field], system_keyboard(prefix)
    markup = specialization_keyboard(prefix, ctx.faculty_code or "")
    if markup is None:
        return "ما في اختصاصات محفوظة لهالكلية ضمن النموذج الحالي.", edit_menu_keyboard()
    return FIELD_PROMPTS[field], markup


def _ready_text(ctx: StudentContext) -> str:
    catalog = load_catalog()
    return "تمام، سجّلت السياق. اكتب سؤالك بصياغتك.\n\n" + context_summary(catalog, ctx)


@router.message(CommandStart())
async def start(message: Message, store: Store, settings: Settings) -> None:
    if message.from_user is None:
        return
    ctx = load_context(store, message.from_user.id)
    field = next_onboarding_field(load_catalog(), ctx)
    if field is None and store.get_context(message.from_user.id) is not None:
        await message.answer(_ready_text(ctx), reply_markup=edit_menu_keyboard())
        return
    await message.answer(_welcome(settings), reply_markup=faculty_keyboard("onb", 0))


@router.message(Command("help"))
async def help_command(message: Message) -> None:
    await message.answer(
        "اكتب سؤالك كما تقوله لزميل.\n"
        "/context يعرض بياناتك الدراسية ويتيح تعديلها.\n"
        "/delete_my_data يحذف السياق وسجل أسئلتك على هذا البوت.\n"
        "إذا ما في جواب معتمد، البوت بيقول ذلك وما بيؤلّف قاعدة."
    )


@router.message(Command("context"))
async def show_context(message: Message, store: Store) -> None:
    if message.from_user is None:
        return
    ctx = load_context(store, message.from_user.id)
    catalog = load_catalog()
    await message.answer(context_summary(catalog, ctx), reply_markup=edit_menu_keyboard())


@router.message(Command("delete_my_data"))
async def delete_request(message: Message) -> None:
    await message.answer(
        "رح ينحذف سياق الدراسة وسجل الأسئلة المرتبط بحساب تيليغرام هذا على البوت. المتابعة؟",
        reply_markup=delete_confirm_keyboard(),
    )


@router.message(Command("admin"))
async def admin_hint(message: Message, settings: Settings) -> None:
    user = message.from_user
    if user is None or not settings.is_telegram_admin(user.id):
        await message.answer("هذا الأمر مخصص للإدارة، وحسابك غير مخوّل.")
        return
    await message.answer(
        "إدارة المحتوى تتم من واجهة الأوامر على الجهاز الذي يشغّل البوت، وليس من المحادثة. "
        "ملاحظة الطالب ما بتنشر جواباً جديداً لحاله."
    )


@router.message(F.text)
async def on_text(message: Message, store: Store, settings: Settings) -> None:
    if message.from_user is None or not message.text or message.text.startswith("/"):
        return
    result = ask(
        store,
        settings,
        telegram_user_id=message.from_user.id,
        text=message.text,
    )
    await message.answer(result.text, reply_markup=result_keyboard(result))


STALE_CHOICE = "هالخيار ما عاد متاح. افتح /context أو أعد إرسال سؤالك."
CONTEXT_FIELDS = {
    "fac": "faculty_code",
    "year": "academic_year",
    "sys": "study_system",
    "spec": "specialization_code",
}


@router.callback_query(F.data.startswith("onb:"))
async def onboarding(callback: CallbackQuery, store: Store) -> None:
    await _context_click(callback, store, "onb")


@router.callback_query(F.data.startswith("edit:"))
async def edit_context(callback: CallbackQuery, store: Store) -> None:
    await _context_click(callback, store, "edit")


async def _context_click(callback: CallbackQuery, store: Store, prefix: str) -> None:
    data = callback.data or ""
    if not callback.from_user or len(data.encode("utf-8")) > MAX_BYTES:
        await callback.answer(STALE_CHOICE)
        return
    user_id = callback.from_user.id
    catalog = load_catalog()
    ctx = load_context(store, user_id)
    parts = data.split(":", 2)
    if prefix == "edit" and data in {"edit:yearpage", "edit:syspage", "edit:specpage"}:
        field = CONTEXT_FIELDS[parts[1].removesuffix("page")]
        await callback.answer()
        await _show(callback, *_prompt_for(field, ctx, prefix))
        return
    if len(parts) != 3 or parts[0] != prefix:
        await callback.answer(STALE_CHOICE)
        return
    _, action, token = parts
    if action == "facpage":
        page = decimal_id(token)
        if page is None or page * PAGE_SIZE >= len(catalog.faculties):
            await callback.answer(STALE_CHOICE)
            return
        await callback.answer()
        title = "اختر الكلية الجديدة." if prefix == "edit" else "اختر الكلية."
        await _show(callback, title, faculty_keyboard(prefix, page))
        return

    field = CONTEXT_FIELDS.get(action)
    if field is None:
        await callback.answer(STALE_CHOICE)
        return
    choices = catalog.choices(field, ctx.faculty_code)
    value = resolve_choice(data, f"{prefix}:{action}", (item.code for item in choices))
    if value is None:
        await callback.answer(STALE_CHOICE)
        return
    updated = apply_context_field(store, catalog, user_id, field, value)
    await callback.answer()
    if prefix == "edit":
        text = "تحدّث السياق.\n\n" + context_summary(catalog, updated)
        await _show(callback, text, edit_menu_keyboard())
        return
    nxt = next_onboarding_field(catalog, updated)
    if nxt is None:
        await _show(callback, _ready_text(updated), edit_menu_keyboard())
    else:
        await _show(callback, *_prompt_for(nxt, updated, prefix))


@router.callback_query(F.data.startswith("del:"))
async def delete_context(callback: CallbackQuery, store: Store) -> None:
    await callback.answer()
    if callback.from_user is None or callback.data is None:
        return
    if callback.data == "del:ask":
        await _show(
            callback,
            "رح ينحذف سياق الدراسة وسجل الأسئلة المرتبط بهذا الحساب. المتابعة؟",
            delete_confirm_keyboard(),
        )
        return
    if callback.data == "del:no":
        ctx = load_context(store, callback.from_user.id)
        await _show(callback, context_summary(load_catalog(), ctx), edit_menu_keyboard())
        return
    if callback.data == "del:yes":
        store.delete_student(callback.from_user.id)
        await _show(
            callback,
            "انحذفت بيانات السياق وسجل الأسئلة. اختر كليتك من جديد إذا بدك تكمل.",
            faculty_keyboard("onb", 0),
        )


def _question(callback: CallbackQuery, store: Store, *outcomes: str) -> Interaction | None:
    data = callback.data or ""
    if not callback.from_user or len(data.encode("utf-8")) > MAX_BYTES:
        return None
    raw_id = data.partition(":")[2].partition(":")[0]
    row_id = decimal_id(raw_id)
    if not row_id:
        return None
    row = store.get_interaction(row_id)
    if row and row.telegram_user_id == callback.from_user.id and row.outcome in outcomes:
        return row
    return None


@router.callback_query(F.data.startswith("need:"))
async def fill_needed_context(callback: CallbackQuery, store: Store, settings: Settings) -> None:
    row = _question(callback, store, "need_context")
    if row is None or not row.intent_id:
        await callback.answer(STALE_CHOICE)
        return
    intent = store.get_intent(row.intent_id)
    if not intent or intent.status != "approved" or (intent.is_synthetic and not settings.allow_synthetic):
        await callback.answer(STALE_CHOICE)
        return
    # A student may have edited their context or a rule may have changed
    # since Telegram displayed the keyboard. Re-evaluate without logging a query.
    user_id = callback.from_user.id
    today = university_today()
    selection = select_answer(
        store.list_answers_with_sources(row.intent_id),
        load_context(store, user_id), today, settings.allow_synthetic,
    )
    field = selection.field_name
    if selection.kind != "need_context" or not field:
        await callback.answer(STALE_CHOICE)
        return
    value = resolve_choice(callback.data or "", f"need:{row.id}:{field}", selection.options)
    if value is None:
        await callback.answer(STALE_CHOICE)
        return
    apply_context_field(store, load_catalog(), user_id, field, value)
    result = ask(
        store, settings, telegram_user_id=user_id, text=row.original_text, today=today,
        chosen_intent_id=row.intent_id, parent_interaction_id=row.id,
    )
    await callback.answer()
    await _show(callback, result.text, result_keyboard(result))


@router.callback_query(F.data.startswith("pick:") | F.data.startswith("ok:"))
async def choose_intent(callback: CallbackQuery, store: Store, settings: Settings) -> None:
    row = _question(callback, store, "clarification", "confirm")
    if not row or not row.candidate_intent_ids or row.review_status != "pending":
        await callback.answer(STALE_CHOICE)
        return
    action = "pick" if row.outcome == "clarification" else "ok"
    offered = {}
    for candidate_id in row.candidate_intent_ids.split(","):
        intent = store.get_intent(candidate_id)
        if intent and intent.status == "approved" and (settings.allow_synthetic or not intent.is_synthetic):
            offered[intent.code] = intent.id
    code = resolve_choice(callback.data or "", f"{action}:{row.id}", offered)
    if code is None:
        await callback.answer(STALE_CHOICE)
        return
    result = ask(
        store, settings, telegram_user_id=callback.from_user.id, text=row.original_text,
        chosen_intent_id=offered[code], parent_interaction_id=row.id, link_clarification=True,
    )
    await callback.answer()
    await _show(callback, result.text, result_keyboard(result))


@router.callback_query(F.data.startswith("no:"))
async def reject_intent(callback: CallbackQuery, store: Store) -> None:
    row = _question(callback, store, "clarification", "confirm")
    if not row or callback.data != f"no:{row.id}" or row.review_status != "pending":
        await callback.answer(STALE_CHOICE)
        return
    result = reject_clarification(
        store, telegram_user_id=callback.from_user.id, interaction_id=row.id,
    )
    await callback.answer()
    await _show(callback, result.text)


@router.callback_query(F.data.startswith("fb:"))
async def feedback(callback: CallbackQuery, store: Store) -> None:
    row = _question(callback, store, "answered")
    if not row or callback.data not in {f"fb:{row.id}:helpful", f"fb:{row.id}:incorrect"}:
        await callback.answer(STALE_CHOICE)
        return
    note = record_feedback(
        store, telegram_user_id=callback.from_user.id, interaction_id=row.id,
        verdict=callback.data.rsplit(":", 1)[1],
    )
    await callback.answer()
    await _show(callback, note)


@router.error()
async def on_error(event: ErrorEvent) -> None:
    logger.exception("handler failed")
    message = None
    if event.update.message is not None:
        message = event.update.message
    elif event.update.callback_query is not None:
        message = event.update.callback_query.message
    if message is not None:
        try:
            await message.answer("صار خلل مؤقت وما قدرت أكمّل الطلب. جرّب مرة ثانية.")
        except Exception:
            logger.exception("failed to notify the student")
