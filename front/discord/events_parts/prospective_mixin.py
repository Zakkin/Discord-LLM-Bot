"""Prospective Memory に基づく定期フォローアップ自発発話ループを担当するイベント Mixin。"""
from __future__ import annotations

import asyncio
import inspect
import logging
from typing import Any

from ollama_bot.common.config_helpers import cfg, cfg_bool, cfg_persona_namespace
from ollama_bot.common.ollama_helpers import (
    looks_like_abnormal_assistant_reply,
    sanitize_generated_reply,
)
from lib.dispatch_utils import get_public_attr
try:
    import harness.agent.memory_manager.logic as _memory_logic
    mark_prospective_triggered = getattr(_memory_logic, "mark_prospective_triggered", None)
    list_due_prospective_memories = getattr(_memory_logic, "list_due_prospective_memories", None)
except ImportError:
    mark_prospective_triggered = None
    list_due_prospective_memories = None
from front.discord.reply.reply_core_sending import run_semantic_send_gate
from front.discord.reply.feedback_mining import record_bot_sent_message

from front.discord.events_parts.base import _EventsPartsBase, report_error

log = logging.getLogger("ollama_bot.ollama_chat_.events")

_PUBLIC_REPLY_MODULE = "front.discord.reply.reply"


def _public_attr(name: str, default: Any = None) -> Any:
    return get_public_attr(_PUBLIC_REPLY_MODULE, name, default)


class _EventsProspectiveMixin(_EventsPartsBase):
    async def _prospective_followup_loop(self) -> None:
        await self.bot.wait_until_ready()
        interval_sec = max(float(cfg("PROSPECTIVE_FOLLOWUP_INTERVAL_SEC", 900.0) or 900.0), 60.0)
        while not self.bot.is_closed():
            await asyncio.sleep(interval_sec)
            try:
                if not cfg_bool("PROSPECTIVE_FOLLOWUP_ENABLED", True):
                    continue

                # 1. ビジー状態の確認と譲歩
                is_busy_fn = getattr(self, "_is_user_reply_busy", None)
                if callable(is_busy_fn) and is_busy_fn():
                    log.info("_prospective_followup_loop: user reply is busy; yielding to next turn")
                    continue

                yield_fn = getattr(self, "_yield_to_user_replies", None)
                if callable(yield_fn):
                    await yield_fn()

                store = getattr(self, "memory_store", None)
                if store is None:
                    continue

                # 2. 期日到来レコードの取得
                persona = cfg_persona_namespace(custom_cfg=cfg) if callable(cfg_persona_namespace) else str(cfg("OLLAMA_BOT_PERSONA", "default") or "default")
                from datetime import datetime, timezone, timedelta
                now_iso = datetime.now(timezone(timedelta(hours=9))).isoformat()

                due_records: list[dict[str, Any]] = []
                list_due_fn = _public_attr("list_due_prospective_memories", list_due_prospective_memories)
                due_res = None
                if hasattr(store, "list_due_prospective_memories"):
                    due_res = store.list_due_prospective_memories(persona=persona, now_iso=now_iso, limit=20)
                elif callable(list_due_fn):
                    try:
                        due_res = list_due_fn(store, persona=persona, now_iso=now_iso, limit=20)
                    except TypeError:
                        due_res = list_due_fn(persona=persona, now_iso=now_iso, limit=20)

                if inspect.isawaitable(due_res):
                    due_records = (await due_res) or []
                elif isinstance(due_res, list):
                    due_records = due_res
                else:
                    due_records = []

                if not due_records:
                    continue

                # 3. チャンネルごとに1件
                channel_records: dict[int, dict[str, Any]] = {}
                for rec in due_records:
                    cid = rec.get("channel_id")
                    if cid and cid not in channel_records:
                        channel_records[cid] = rec

                for cid, record in channel_records.items():
                    if callable(is_busy_fn) and is_busy_fn():
                        log.info("_prospective_followup_loop: user reply became busy; aborting remaining channels")
                        break

                    channel = self.bot.get_channel(cid)
                    if channel is None:
                        try:
                            channel = await self.bot.fetch_channel(cid)
                        except Exception as e:
                            log.warning("_prospective_followup_loop: fetch_channel(%s) failed: %r", cid, e)
                            continue

                    if not hasattr(channel, "send"):
                        continue

                    record_id = record.get("id")
                    target_user_id = record.get("target_user_id")
                    intent = str(record.get("intent") or "")
                    cue_topic_tag = str(record.get("cue_topic_tag") or "")

                    user_display = "ユーザー"
                    if target_user_id and hasattr(self.bot, "get_user"):
                        u = self.bot.get_user(target_user_id)
                        if u:
                            user_display = str(getattr(u, "display_name", None) or getattr(u, "name", "ユーザー") or "ユーザー")

                    # 4. 人格システムプロンプトを用いて自発発話（フォローアップ、応援、労い、リマインド等）を生成
                    sys_prompt = self._reply_system_prompt() if hasattr(self, "_reply_system_prompt") else ""
                    prompt = (
                        f"【自発的な声掛け・フォローアップ発話の作成】\n"
                        f"{user_display}さんとの以前の会話や予定を踏まえ、自発的に話しかけるメッセージを1つ作成してください。\n"
                        f"・対象トピック: {cue_topic_tag or intent}\n"
                        f"・発話の目的・意図: {intent}\n\n"
                        f"【絶対遵守ルール】\n"
                        f"- 上記の「発話の目的・意図」や「対象トピック」の文面そのものを復唱・引用しないでください。\n"
                        f"- 発話の目的・意図（例: 結果を尋ねる、当日の応援、労い、リマインド、約束の話題など）に沿って、自然で親しみやすい会話文（1〜2文程度）にしてください。\n"
                        f"- 唐突感を和らげるため、「そういえば〜」「今日って〜」「この前の〜」など自然な前置きを適宜用いてください。\n"
                        f"- あなた自身のキャラクター設定と口調を厳格に維持してください。\n"
                    )

                    call_model_fn = getattr(self, "_call_model", None)
                    speech_text: str = ""
                    if callable(call_model_fn):
                        speech_text = await call_model_fn(prompt, system_prompt=sys_prompt)
                    else:
                        from ollama_bot.ollama_chat_.ollama_chat_helpers import call_ollama
                        model_name = str(cfg("OLLAMA_MODEL", "") or "").strip()
                        speech_text = await call_ollama(
                            prompt,
                            system_prompt=sys_prompt,
                            model=model_name,
                            think=False,
                            temperature=float(cfg("OLLAMA_REPLY_TEMPERATURE", 0.4) or 0.4),
                        )

                    speech_text = sanitize_generated_reply(speech_text)
                    if looks_like_abnormal_assistant_reply(speech_text) or not speech_text.strip():
                        log.warning("_prospective_followup_loop: generated abnormal reply for record %s", record_id)
                        continue

                    prospective_context_lines: list[str] = []
                    prospective_bot_prev = ""
                    ctx_cache = getattr(self, "channel_context_cache", None)
                    if isinstance(ctx_cache, dict) and cid in ctx_cache:
                        recent_items = list(ctx_cache[cid])[-10:]
                        prospective_context_lines = [
                            str(item.get("line", ""))
                            for item in recent_items
                            if isinstance(item, dict) and item.get("line")
                        ]
                        for item in reversed(recent_items):
                            if isinstance(item, dict) and (item.get("role") == "assistant" or item.get("name") == "Assistant"):
                                prospective_bot_prev = str(item.get("content") or item.get("line") or "").strip()
                                break

                    speech_text, _ = await run_semantic_send_gate(
                        owner=self,
                        path="prospective",
                        reply=speech_text,
                        user_text=intent or cue_topic_tag,
                        bot_previous_text=prospective_bot_prev,
                        context_lines=prospective_context_lines,
                        regenerate_fn=None,
                        on_violation="adopt",
                        current_speaker=user_display,
                        channel_id=cid,
                    )

                    # 5. 送信成功後に mark_prospective_triggered(record_id) を実行。失敗時は最大3回まで再試行。
                    send_success = False
                    for attempt in range(1, 4):
                        try:
                            sent_prospective = await channel.send(speech_text)
                            record_bot_sent_message(
                                cid,
                                sent_prospective,
                                kind="post",
                                overwrite_same_id=True,
                                text=speech_text,
                            )
                            send_success = True
                            break
                        except Exception as e:
                            log.warning("_prospective_followup_loop: channel.send failed (attempt %d/3) for record %s: %r", attempt, record_id, e)
                            if attempt < 3:
                                await asyncio.sleep(1.0 * attempt)

                    if send_success and record_id is not None:
                        mark_fn = _public_attr("mark_prospective_triggered", mark_prospective_triggered)
                        mark_res = None
                        if callable(mark_fn):
                            try:
                                mark_res = mark_fn(record_id)
                            except TypeError:
                                mark_res = mark_fn(store, record_id)
                        elif hasattr(store, "mark_prospective_triggered"):
                            mark_res = store.mark_prospective_triggered(record_id)
                        if inspect.isawaitable(mark_res):
                            await mark_res
                        log.info("_prospective_followup_loop: successfully sent followup and marked triggered for record %s in channel %s", record_id, cid)

            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.exception("_prospective_followup_loop error: %r", e)
                report_error("events._prospective_followup_loop", e)
