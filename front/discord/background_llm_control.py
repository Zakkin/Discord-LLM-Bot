"""背景 LLM タスク（受動メンテナンス・受動記憶抽出等）の登録・優先中断（プリエンプション）ヘルパー。

ユーザー返信キュー投入時や /bot_next_reply 実行時に進行中の背景 LLM タスクを確実に中断し、
単一スロット GPU / llama-gateway での詰まり・ステール落ちを防ぐ。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Coroutine

log = logging.getLogger("ollama_bot.ollama_chat")

CANCELLABLE_BG_TASKS_ATTR = "_cancellable_background_llm_tasks"
PREEMPTED_BG_TASKS_ATTR = "_preempted_background_llm_tasks"


def _get_task_set(cog: Any, attr_name: str) -> set[asyncio.Task[Any]]:
    if cog is None:
        return set()
    tasks = getattr(cog, attr_name, None)
    if tasks is None or not isinstance(tasks, set):
        tasks = set()
        try:
            setattr(cog, attr_name, tasks)
        except Exception:
            pass
    return tasks


def register_cancellable_background_task(cog: Any, task: asyncio.Task[Any]) -> None:
    """実行中の背景 LLM タスクをプリエンプション対象として登録する。"""
    if cog is None or task is None:
        return
    _get_task_set(cog, CANCELLABLE_BG_TASKS_ATTR).add(task)
    current = getattr(cog, "_current_background_llm_task", None)
    if current is None or (hasattr(current, "done") and current.done()):
        try:
            setattr(cog, "_current_background_llm_task", task)
        except Exception:
            pass


def unregister_cancellable_background_task(cog: Any, task: asyncio.Task[Any]) -> None:
    """完了・中断された背景 LLM タスクの登録を解除する。"""
    if cog is None or task is None:
        return
    _get_task_set(cog, CANCELLABLE_BG_TASKS_ATTR).discard(task)
    _get_task_set(cog, PREEMPTED_BG_TASKS_ATTR).discard(task)
    if getattr(cog, "_current_background_llm_task", None) is task:
        try:
            setattr(cog, "_current_background_llm_task", None)
        except Exception:
            pass


def is_task_preempted(cog: Any, task: asyncio.Task[Any]) -> bool:
    """指定タスクが優先中断（preempt_background_llm_tasks）によりキャンセルされたか返す。"""
    if cog is None or task is None:
        return False
    try:
        return task in _get_task_set(cog, PREEMPTED_BG_TASKS_ATTR)
    except TypeError:
        return False


def preempt_background_llm_tasks(cog: Any, *, reason: str = "") -> int:
    """現在進行中の全背景 LLM タスク（単一スロット＋登録済み集合）を中断する。"""
    if cog is None:
        return 0
    candidates: list[Any] = []
    seen_ids: set[int] = set()

    current = getattr(cog, "_current_background_llm_task", None)
    if current is not None:
        candidates.append(current)
        seen_ids.add(id(current))

    tracked = getattr(cog, CANCELLABLE_BG_TASKS_ATTR, None)
    if isinstance(tracked, set):
        for task in list(tracked):
            if task is not None and id(task) not in seen_ids:
                candidates.append(task)
                seen_ids.add(id(task))

    preempted_set = _get_task_set(cog, PREEMPTED_BG_TASKS_ATTR)
    cancelled_count = 0
    for task in candidates:
        done_fn = getattr(task, "done", None)
        cancel_fn = getattr(task, "cancel", None)
        if callable(done_fn) and not done_fn() and callable(cancel_fn):
            try:
                preempted_set.add(task)
            except TypeError:
                pass
            cancel_fn()
            cancelled_count += 1

    if cancelled_count > 0:
        log.info(
            "TRACE background_llm: preempted %d background LLM task(s) reason=%s",
            cancelled_count,
            reason or "user_priority",
        )
    return cancelled_count


async def run_preemptible_background_llm_task(
    cog: Any,
    coro: Coroutine[Any, Any, Any],
    *,
    label: str = "",
) -> bool:
    """背景 LLM コルーチンをプリエンプション可能な子タスクとして実行する。

    戻り値:
      - True: 正常完了
      - False: ユーザー返信または /bot_next_reply による優先中断（外側のループは継続可能）
    外側のループタスク自体がキャンセルされた場合は CancelledError を再送出する。
    """
    task: asyncio.Task[Any] = asyncio.create_task(coro)
    register_cancellable_background_task(cog, task)
    try:
        await task
        return True
    except asyncio.CancelledError:
        outer = asyncio.current_task()
        outer_cancelling = bool(
            outer is not None
            and hasattr(outer, "cancelling")
            and outer.cancelling() > 0
        )
        if not outer_cancelling and (is_task_preempted(cog, task) or task.cancelled()):
            log.info(
                "TRACE background_llm: task preempted cleanly label=%s",
                label or "background",
            )
            return False
        if not task.done():
            task.cancel()
        raise
    finally:
        unregister_cancellable_background_task(cog, task)


__all__ = [
    "CANCELLABLE_BG_TASKS_ATTR",
    "PREEMPTED_BG_TASKS_ATTR",
    "is_task_preempted",
    "preempt_background_llm_tasks",
    "register_cancellable_background_task",
    "run_preemptible_background_llm_task",
    "unregister_cancellable_background_task",
]
