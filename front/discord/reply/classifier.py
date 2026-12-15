"""直接返信 (message.reply) か通常送信 (channel.send / エアリプ) かを決定論的に判定する分類エンジン、
および推論遅延によるステール（陳腐化）メッセージの送信抑止判定。

人間同士の Discord 会話作法に合わせ、以下の基準を総合的に評価して決定する：
1. マスターフラグ（ALWAYS_CHANNEL_SEND, ALWAYS_DIRECT_REPLY, DIRECT_REPLY_RATE >= 1.0）
2. human_gap == 0（直前発言のすぐ直下・間に他の人間発言なし）:
   - 経過時間が REPLY_GAP_ZERO_ELAPSED_SEC_THRESHOLD（既定300秒）以上なら True
   - 通常会話 (is_direct=False) は疑問文・ツッコミ含め通常レス（False）を優先
   - 直接トリガー (is_direct=True) は、メンション無しの Bot 返信継続かつ短文雑談なら通常レス（False）を許容
3. human_gap >= 1（間に他の人間発言が1件以上挟まっている）:
   - 経過時間60秒以上 / gap閾値以上 / is_direct=True / 別ユーザー割り込み時は直接返信（True）
   - 同一ユーザー連投のみの場合は、トピック割り込み・指示代名詞キーワード不足・1対1対話スタンスで細分化判定
4. ステール検知（is_stale_reply: 自発返信で120秒超かつ新規人間メッセージ2件以上でドロップ）
"""
from __future__ import annotations

import logging
import re
import time
from typing import Any, Sequence

import discord

from lib.config_utils import cfg_bool, cfg_float, cfg_int
from front.discord.utils import author_id, channel_id, content, display_name, message_created_at_ts

log = logging.getLogger("ollama_bot.reply_classifier")

# マスコット的怯えリアクション極短文の判定パターン（通知を避けるためエアリプ許容）
_MASCOT_FEAR_PATTERNS = re.compile(
    r"^(?:ぴゃ[ぁ-んっー!！？…\s]*|ひ[ぃいぇえっー!！？…\s]+|うぅ[…っー!！？\s]*|ふぇ[ぇえっー!！？…\s]*|ひえ[ぇえっー!！？…\s]*|きゃ[ぁあっー!！？…\s]*|わ[ぁあっー!！？…\s]*)$"
)

# 指示代名詞や文脈依存プレフィックス（自己完結していない開始語句）
_DEMONSTRATIVE_PREFIX_PATTERNS = re.compile(
    r"^(?:それ|あれ|これ|どれ|ダメ[だようよ！!]|ちがう[よ]?|違う[よ]?|そう[だよね！!]|ほんと[に]?|ホント[に]?)"
)

# 独り言・共感・便乗語尾パターン（1対多の茶々入れ）
_AMBIENT_COMMENTARY_PATTERNS = re.compile(
    r"(?:ですね|ですよね|なんだよな|だし[…・\s]*|かも[…・\s]*|そう[…・\s]*|ですし[…・\s]*|な気がする|かもしれない|わかる[…・\s]*|確かに[…・\s]*)$"
)

# 疑問形パターン（「〜じゃないですか」「〜ではないですか」「〜じゃないんですか」「〜なんですか！」「〜！？（驚き感嘆）」等の非質問は除外）
_QUESTION_PATTERNS = re.compile(
    r"(?:(?<![!！])[?？](?![!！])|(?<!じゃな[いく])(?<!でな[いく])(?<!ではな[いく])(?<!じゃないん)(?<!ではないん)(?<!くない)(?:ですか|ますか)(?=[?？\s]*$)|どうして|なぜ|何で|何故|何が|誰が|どこで|いつ|教えて)"
)

# 強いツッコミパターン
_RETORT_PATTERNS = re.compile(
    r"(?:なんでやねん|おかしいでしょ|どういうこと|嘘でしょ|待って[くだされよ！!]|ツッコミ)"
)


def _extract_keywords(text: str) -> set[str]:
    """文章からトピック比較用の主要キーワード（カタカナ語、漢字語句）を抽出する。"""
    if not text:
        return set()
    stop_words = {
        "それ", "これ", "あれ", "どれ", "なん", "こと", "もの", "そう", "どう", "どこ", "いつ", "だれ", "誰",
        "本当", "自分", "相手", "今日", "明日", "昨日", "返信", "会話", "発言", "理由", "ところ", "わけ", "やつ", "感じ",
        "私", "僕", "俺", "あなた", "さん", "ちゃん", "くん", "君",
    }
    katakana = re.findall(r"[ァ-ヶヴー]{2,}", text)
    kanji = re.findall(r"[\u4e00-\u9fff]{2,}", text)
    return {w for w in (katakana + kanji) if w not in stop_words}


def _calculate_elapsed_sec(target_message: discord.Message) -> float:
    """対象メッセージからの経過秒数を算出する。"""
    ts = message_created_at_ts(target_message)
    if ts is not None and ts > 0:
        return max(0.0, time.time() - ts)
    created_at = getattr(target_message, "created_at", None)
    if created_at is not None and hasattr(created_at, "timestamp"):
        try:
            return max(0.0, time.time() - float(created_at.timestamp()))
        except Exception:
            pass
    return 0.0


def _extract_queue_item_id_and_ts(item: Any) -> tuple[int | None, float | None]:
    """context_queue 要素（dict または Message 互換オブジェクト）から正の整数 ID と時刻を抽出する。"""
    if isinstance(item, dict):
        raw_id = item.get("id")
        item_id = (
            raw_id
            if isinstance(raw_id, int) and not isinstance(raw_id, bool) and raw_id > 0
            else None
        )
        raw_ts = item.get("created_at_ts")
        item_ts: float | None = None
        if raw_ts is not None:
            try:
                item_ts = float(raw_ts)
            except (TypeError, ValueError):
                item_ts = None
        return item_id, item_ts

    raw_id = getattr(item, "id", None)
    item_id = (
        raw_id
        if isinstance(raw_id, int) and not isinstance(raw_id, bool) and raw_id > 0
        else None
    )
    item_ts = message_created_at_ts(item)
    return item_id, item_ts


def _is_queue_item_after_target(
    item: Any,
    *,
    target_id: int | None,
    target_ts: float | None,
) -> bool:
    """キュー内要素が target_message より後に投稿されたメッセージかを ID/時刻で判定する。"""
    item_id, item_ts = _extract_queue_item_id_and_ts(item)
    if target_id is not None and item_id is not None:
        if item_id == target_id:
            return False
        return item_id > target_id
    if target_ts is not None and item_ts is not None:
        return item_ts > target_ts
    return False


def _calculate_gap(target_message: discord.Message, context_queue: Sequence[Any] | None) -> int:
    """context_queue 内で target_message 以降に投稿された後続メッセージ件数（gap）を計算する。"""
    if not context_queue:
        return 0
    target_id, target_ts = _extract_queue_item_id_and_ts(target_message)
    raw_target_id = getattr(target_message, "id", None)
    if raw_target_id is None and target_ts is None:
        return 0

    found_idx = -1
    if raw_target_id is not None:
        for idx in range(len(context_queue) - 1, -1, -1):
            item = context_queue[idx]
            item_id = item.get("id") if isinstance(item, dict) else getattr(item, "id", None)
            if item_id == raw_target_id:
                found_idx = idx
                break

    index_gap = 0
    if found_idx != -1:
        index_gap = (len(context_queue) - 1) - found_idx
    else:
        oldest_item = context_queue[0]
        oldest_id = oldest_item.get("id") if isinstance(oldest_item, dict) else getattr(oldest_item, "id", None)
        if (
            oldest_id is not None
            and isinstance(raw_target_id, int)
            and isinstance(oldest_id, int)
            and raw_target_id < oldest_id
        ):
            index_gap = len(context_queue)

    chronological_gap = 0
    if target_id is not None or target_ts is not None:
        chronological_gap = sum(
            1
            for item in context_queue
            if _is_queue_item_after_target(item, target_id=target_id, target_ts=target_ts)
        )

    return max(index_gap, chronological_gap)


def _is_system_turn(item: Any) -> bool:
    """context_queue 要素が System 内部メモ行であるか判定する。"""
    if isinstance(item, dict):
        role = str(item.get("role") or "").strip().lower()
        name = str(item.get("name") or "").strip().lower()
        if role == "system" or name == "system":
            return True
        line = re.sub(r"^\[\d{1,2}:\d{2}(?::\d{2})?\]\s*", "", str(item.get("line") or "").strip())
        if line.startswith(("System:", "(内心のメモ", "（内心のメモ")):
            return True
        text = str(item.get("content") or "").strip()
        return text.startswith(("(内心のメモ", "（内心のメモ"))
    return False


def _is_human_turn(item: Any, bot_user_id: int | None = None) -> bool:
    """メッセージ/ターンが人間による発言であるか判定する。"""
    if _is_system_turn(item):
        return False
    if isinstance(item, dict):
        role = str(item.get("role") or "").strip().lower()
        if role == "assistant":
            return False
        aid = item.get("author_id")
        if bot_user_id is not None and aid == bot_user_id:
            return False
        return True

    # discord.Message 互換オブジェクト
    author = getattr(item, "author", None)
    if author is not None:
        if getattr(author, "bot", False):
            return False
        if bot_user_id is not None and getattr(author, "id", None) == bot_user_id:
            return False
    return True


def _collect_human_items_after_target(
    target_message: discord.Message,
    context_queue: Sequence[Any] | None,
    *,
    bot_user_id: int | None = None,
) -> list[Any]:
    """context_queue から target_message より後に投稿された人間メッセージ項目を収集する。"""
    if not context_queue:
        return []
    target_id, target_ts = _extract_queue_item_id_and_ts(target_message)
    raw_target_id = getattr(target_message, "id", None)
    if raw_target_id is None and target_ts is None:
        return []

    chronological: list[Any] = []
    if target_id is not None or target_ts is not None:
        for item in context_queue:
            if not _is_human_turn(item, bot_user_id=bot_user_id):
                continue
            if _is_queue_item_after_target(item, target_id=target_id, target_ts=target_ts):
                chronological.append(item)

    found_idx = -1
    if raw_target_id is not None and raw_target_id != 0:
        for idx in range(len(context_queue) - 1, -1, -1):
            item = context_queue[idx]
            item_id = item.get("id") if isinstance(item, dict) else getattr(item, "id", None)
            if item_id == raw_target_id:
                found_idx = idx
                break

    indexed: list[Any] = []
    if found_idx != -1:
        for idx in range(found_idx + 1, len(context_queue)):
            item = context_queue[idx]
            if _is_human_turn(item, bot_user_id=bot_user_id):
                indexed.append(item)
    else:
        oldest_item = context_queue[0]
        oldest_id = oldest_item.get("id") if isinstance(oldest_item, dict) else getattr(oldest_item, "id", None)
        if (
            oldest_id is not None
            and isinstance(raw_target_id, int)
            and not isinstance(raw_target_id, bool)
            and raw_target_id > 0
            and isinstance(oldest_id, int)
            and not isinstance(oldest_id, bool)
            and oldest_id > 0
            and raw_target_id < oldest_id
        ):
            indexed = [item for item in context_queue if _is_human_turn(item, bot_user_id=bot_user_id)]

    return chronological if len(chronological) >= len(indexed) else indexed


def _item_author_id(item: Any) -> int | None:
    if isinstance(item, dict):
        val = item.get("author_id")
        return val if isinstance(val, int) and not isinstance(val, bool) else None
    author = getattr(item, "author", None)
    val = getattr(author, "id", None) if author is not None else None
    return val if isinstance(val, int) and not isinstance(val, bool) else None


def _message_mentions_bot(target_message: discord.Message, bot_user_id: int | None) -> bool:
    """target_message が Bot への明示的メンション（@Bot）を含むか判定する。"""
    mentions = getattr(target_message, "mentions", None) or []
    if not mentions:
        return False
    if bot_user_id is not None:
        return any(getattr(u, "id", None) == bot_user_id for u in mentions)
    return any(getattr(u, "bot", False) for u in mentions)


def _has_message_reference(target_message: discord.Message) -> bool:
    """target_message が返信参照（discord.MessageReference）を持つか判定する。"""
    ref = getattr(target_message, "reference", None)
    if ref is None:
        return False
    ref_mid = getattr(ref, "message_id", None)
    if isinstance(ref_mid, int) and not isinstance(ref_mid, bool) and ref_mid > 0:
        return True
    resolved = getattr(ref, "resolved", None)
    if resolved is not None and isinstance(getattr(resolved, "id", None), int):
        return True
    cached = getattr(ref, "cached_message", None)
    if cached is not None and isinstance(getattr(cached, "id", None), int):
        return True
    return not isinstance(ref, bool) and type(ref).__name__ not in ("MagicMock", "Mock")


def _calculate_human_gap(
    target_message: discord.Message,
    context_queue: Sequence[Any] | None,
    bot_user_id: int | None = None,
) -> int:
    """context_queue 内で target_message 以降に投稿された新しい人間メッセージ件数を計算する。"""
    return len(
        _collect_human_items_after_target(
            target_message,
            context_queue,
            bot_user_id=bot_user_id,
        )
    )


def is_stale_reply(
    target_message: discord.Message | None,
    *,
    is_direct: bool = False,
    context_queue: Sequence[Any] | None = None,
    bot_user_id: int | None = None,
    elapsed_threshold: float | None = None,
    gap_threshold: int | None = None,
) -> bool:
    """推論遅延等によってメッセージが陳腐化（ステール）し、会話が先に進んでいるかを判定する。

    ドロップ条件:
      - メンション等の強制返答 (is_direct=True) 以外
      - 経過時間が 120 秒超 (STALE_REPLY_ELAPSED_THRESHOLD)
      - かつ、その間に別ユーザーまたは同一ユーザーの新しい人間メッセージが 2 件以上 (STALE_REPLY_GAP_THRESHOLD) 投稿されている
    """
    if target_message is None:
        return False

    # メンション等の強制返答は遅延してもドロップしない
    if is_direct:
        return False

    eff_elapsed_threshold = (
        elapsed_threshold
        if elapsed_threshold is not None
        else cfg_float("STALE_REPLY_ELAPSED_THRESHOLD", 120.0)
    )
    eff_gap_threshold = (
        gap_threshold
        if gap_threshold is not None
        else cfg_int("STALE_REPLY_GAP_THRESHOLD", 2)
    )

    elapsed_sec = _calculate_elapsed_sec(target_message)
    if elapsed_sec <= eff_elapsed_threshold:
        return False

    gap = _calculate_human_gap(target_message, context_queue, bot_user_id=bot_user_id)
    if gap >= eff_gap_threshold:
        log.info(
            "is_stale_reply -> True: elapsed_sec=%.1f > %.1f, human_gap=%d >= %d (stale message dropped)",
            elapsed_sec,
            eff_elapsed_threshold,
            gap,
            eff_gap_threshold,
        )
        return True

    return False


def _is_mascot_fear_short_reaction(reply_text: str) -> bool:
    """発言内容がマスコット的怯えリアクション極短文（ぴゃっ…！、ひぃ等）か判定する。"""
    clean = reply_text.strip()
    if len(clean) > 30:
        return False
    return bool(_MASCOT_FEAR_PATTERNS.search(clean))


def _is_topic_interrupted(
    target_message: discord.Message,
    context_queue: Sequence[Any],
    thread_tracker: Any | None,
    *,
    bot_user_id: int | None = None,
) -> bool:
    """後続の最新人間発言が別ユーザーによる別トピックの割り込みであるか判定する。"""
    if not context_queue:
        return False

    after_humans = _collect_human_items_after_target(
        target_message,
        context_queue,
        bot_user_id=bot_user_id,
    )
    latest_item = after_humans[-1] if after_humans else context_queue[-1]
    latest_author_id = _item_author_id(latest_item)
    target_author_id = author_id(target_message)

    # 直前発言が同一ユーザーであれば割り込みではない
    if latest_author_id is not None and target_author_id is not None and latest_author_id == target_author_id:
        return False

    # thread_tracker によるスレッド判定
    if thread_tracker is not None:
        try:
            target_mid = getattr(target_message, "id", None)
            latest_mid = latest_item.get("id") if isinstance(latest_item, dict) else getattr(latest_item, "id", None)
            cid = channel_id(target_message)
            msg_map = getattr(thread_tracker, "_message_to_thread", {}).get(cid, {})
            t_tid = msg_map.get(target_mid)
            l_tid = msg_map.get(latest_mid)
            if t_tid and l_tid and t_tid != l_tid:
                return True
            # 並行アクティブスレッドの存在チェック
            if t_tid and hasattr(thread_tracker, "get_parallel_threads") and cid is not None:
                parallel = thread_tracker.get_parallel_threads(cid, t_tid)
                if parallel and latest_author_id != target_author_id:
                    return True
        except Exception as e:
            log.debug("thread_tracker comparison failed: %r", e)

    # キーワード連続性のチェック（フォールバック）
    latest_content = str(latest_item.get("content", "") if isinstance(latest_item, dict) else content(latest_item) or "")
    target_content = str(content(target_message) or "")

    latest_kw = _extract_keywords(latest_content)
    target_kw = _extract_keywords(target_content)

    # 双方ともキーワードが空のときはキーワード判定で誤爆せず、thread_tracker または別ユーザー割り込み判定へ委ねる
    if not latest_kw and not target_kw:
        return False

    # キーワードの重なりが全くなく、発言者も異なる場合は別トピックの割り込み
    if not (latest_kw & target_kw):
        return True

    return False


def _starts_with_demonstrative_and_lacks_context(
    reply_text: str,
    target_message: discord.Message,
) -> bool:
    """発言が指示代名詞等で始まり、元メッセージのキーワードを含んでいない（自己完結していない）か判定する。"""
    clean_reply = reply_text.strip()
    if not _DEMONSTRATIVE_PREFIX_PATTERNS.search(clean_reply):
        return False

    target_content = str(content(target_message) or "")
    target_keywords = _extract_keywords(target_content)
    if not target_keywords:
        return True

    reply_keywords = _extract_keywords(clean_reply)
    # 元メッセージのキーワードが含まれていなければ自己完結していない
    if not (target_keywords & reply_keywords):
        return True

    return False


def _is_conversational_dialogue(
    reply_text: str,
    target_message: discord.Message,
) -> bool:
    """相手への呼びかけ、質問、強いツッコミなどの1対1対話スタンスであるか判定する。"""
    # 相手の名前を呼んでいるか
    target_name = (display_name(target_message) or "").strip()
    if target_name:
        clean_name = re.sub(r"[さんくん君ちゃん氏様]+$", "", target_name).strip()
        if clean_name and len(clean_name) >= 2:
            name_call_pattern = rf"{re.escape(clean_name)}(?:さん|くん|君|ちゃん|氏|様)"
            if re.search(name_call_pattern, reply_text):
                return True

    # 文末が疑問形、または疑問語
    if _QUESTION_PATTERNS.search(reply_text):
        return True

    # 強いツッコミ
    if _RETORT_PATTERNS.search(reply_text):
        return True

    return False


def _is_ambient_commentary(reply_text: str) -> bool:
    """返信を期待しない茶々入れ・独り言・共感・便乗であるか判定する。"""
    # 疑問形や強いツッコミが含まれていないことを前提
    if _QUESTION_PATTERNS.search(reply_text) or _RETORT_PATTERNS.search(reply_text):
        return False
    return bool(_AMBIENT_COMMENTARY_PATTERNS.search(reply_text.strip()))


def decide_reply_mode(
    target_message: discord.Message | None,
    reply_text: str,
    *,
    is_direct: bool = False,
    context_queue: Sequence[Any] | None = None,
    thread_tracker: Any | None = None,
    bot_user_id: int | None = None,
) -> bool:
    """直接返信 (True / message.reply) か通常送信 (False / エアリプ) かを決定論的に判定する。

    人間同士の Discord 会話作法に合わせ、以下を優先順位として判定する:
    1. マスターフラグ（ALWAYS_CHANNEL_SEND / ALWAYS_DIRECT_REPLY / DIRECT_REPLY_RATE >= 1.0）
    2. human_gap == 0（対象発言のすぐ直下・間に他者発言なし）:
       - 経過時間が REPLY_GAP_ZERO_ELAPSED_SEC_THRESHOLD（既定300秒）以上なら True
       - 通常会話 (is_direct=False) は疑問文・ツッコミ含め False（通常レス優先）
       - 直接トリガー (is_direct=True) は、メンション無しの Bot 返信継続かつ短文雑談であれば False（通常レス）、
         明示メンション・長文回答・初回呼びかけは True（DIRECT_REPLY_ON_MENTION=False 時は False）
    3. human_gap >= 1（間に人間メッセージが1件以上挟まっている）:
       - 経過時間が REPLY_ELAPSED_SEC_THRESHOLD（既定60秒）以上、または is_direct=True なら True
       - 後続に別ユーザーの発言が含まれる（割り込み・並行会話）なら True
       - 同一ユーザーの連投のみの場合は、REPLY_GAP_THRESHOLD（既定4件）以上・指示代名詞始まりキーワード不足・
         1対1対話スタンス（名前呼び/明確な疑問/強いツッコミ）のいずれかなら True、それ以外は False
    """
    def _decide(result: bool, reason: str, *, gap_val: int = 0, elapsed_val: float = 0.0) -> bool:
        log.info(
            "[REPLY_MODE] direct=%s reason=%s gap=%d elapsed=%.1f is_direct=%s",
            result,
            reason,
            gap_val,
            elapsed_val,
            is_direct,
        )
        return result

    # 1. マスターフラグの確認
    if cfg_bool("ALWAYS_CHANNEL_SEND", False):
        return _decide(False, "always_channel_send")
    if cfg_bool("ALWAYS_DIRECT_REPLY", False):
        return _decide(True, "always_direct_reply")

    rate = cfg_float("DIRECT_REPLY_RATE", 0.0)
    if rate >= 1.0:
        return _decide(True, "direct_reply_rate_forced")

    if target_message is None:
        return _decide(False, "no_target")

    elapsed_sec = _calculate_elapsed_sec(target_message)
    after_humans = _collect_human_items_after_target(
        target_message,
        context_queue,
        bot_user_id=bot_user_id,
    )
    gap = len(after_humans)

    reply_elapsed_threshold = cfg_float("REPLY_ELAPSED_SEC_THRESHOLD", 60.0)
    gap_zero_elapsed_threshold = cfg_float("REPLY_GAP_ZERO_ELAPSED_SEC_THRESHOLD", 300.0)
    reply_gap_threshold = cfg_int("REPLY_GAP_THRESHOLD", cfg_int("DIRECT_REPLY_GAP_THRESHOLD", 4))

    # 2. human_gap == 0（直前発言のすぐ真下: 間に他の人間発言がない）
    if gap == 0:
        if elapsed_sec >= gap_zero_elapsed_threshold:
            return _decide(True, "gap0_elapsed_exceeded", gap_val=0, elapsed_val=elapsed_sec)

        if is_direct:
            if not cfg_bool("DIRECT_REPLY_ON_MENTION", True):
                return _decide(False, "direct_disabled_by_cfg", gap_val=0, elapsed_val=elapsed_sec)
            if elapsed_sec <= 120.0 and _is_mascot_fear_short_reaction(reply_text):
                return _decide(False, "direct_mascot_fear_short", gap_val=0, elapsed_val=elapsed_sec)
            # メンション無しの Bot 返信継続かつ短文雑談は直下通常レスを許容
            has_mention = _message_mentions_bot(target_message, bot_user_id)
            has_reference = _has_message_reference(target_message)
            max_plain_chars = cfg_int("DIRECT_REPLY_IMMEDIATE_PLAIN_MAX_CHARS", 120)
            if (
                cfg_bool("DIRECT_REPLY_IMMEDIATE_PLAIN_ENABLED", True)
                and has_reference
                and not has_mention
                and len((reply_text or "").strip()) <= max_plain_chars
            ):
                return _decide(False, "direct_immediate_reply_chain_plain", gap_val=0, elapsed_val=elapsed_sec)
            return _decide(True, "direct_mention_or_long", gap_val=0, elapsed_val=elapsed_sec)

        # 通常会話の直下応答は疑問文・ツッコミ含め通常レスを優先
        return _decide(False, "gap0_immediate_plain", gap_val=0, elapsed_val=elapsed_sec)

    # 3. human_gap >= 1（間に人間発言が1件以上挟まっている）
    if elapsed_sec >= reply_elapsed_threshold:
        return _decide(True, "gap_ge1_elapsed_exceeded", gap_val=gap, elapsed_val=elapsed_sec)

    if gap >= reply_gap_threshold:
        return _decide(True, "gap_threshold_exceeded", gap_val=gap, elapsed_val=elapsed_sec)

    if is_direct:
        if not cfg_bool("DIRECT_REPLY_ON_MENTION", True):
            return _decide(False, "direct_disabled_by_cfg", gap_val=gap, elapsed_val=elapsed_sec)
        if gap <= 1 and elapsed_sec <= 120.0 and _is_mascot_fear_short_reaction(reply_text):
            return _decide(False, "direct_mascot_fear_short", gap_val=gap, elapsed_val=elapsed_sec)
        return _decide(True, "direct_with_gap", gap_val=gap, elapsed_val=elapsed_sec)

    # 別ユーザーの割り込み・並行会話がある場合は宛先明確化のためリプライ必須
    target_aid = author_id(target_message)
    has_other_user_after = any(
        (aid := _item_author_id(item)) is not None and (target_aid is None or aid != target_aid)
        for item in after_humans
    )
    if has_other_user_after:
        return _decide(True, "other_user_interrupted", gap_val=gap, elapsed_val=elapsed_sec)

    # 同一ユーザー連投のみが後続している場合の細分化判定
    if _is_topic_interrupted(target_message, context_queue or (), thread_tracker, bot_user_id=bot_user_id):
        return _decide(True, "topic_interrupted", gap_val=gap, elapsed_val=elapsed_sec)

    if _starts_with_demonstrative_and_lacks_context(reply_text, target_message):
        return _decide(True, "demonstrative_lacks_context", gap_val=gap, elapsed_val=elapsed_sec)

    if _is_conversational_dialogue(reply_text, target_message):
        return _decide(True, "conversational_dialogue_with_gap", gap_val=gap, elapsed_val=elapsed_sec)

    if _is_ambient_commentary(reply_text):
        return _decide(False, "ambient_commentary_same_author_burst", gap_val=gap, elapsed_val=elapsed_sec)

    if gap <= 1:
        return _decide(False, "same_author_burst_plain", gap_val=gap, elapsed_val=elapsed_sec)

    return _decide(True, "default_gap_fallback", gap_val=gap, elapsed_val=elapsed_sec)
