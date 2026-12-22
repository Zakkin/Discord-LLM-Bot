"""events 分割パーツ共通の基底クラス・フォールバック・定数・純粋補助関数。"""
from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

try:
    from lib.error_report import report_error
except ImportError:
    def report_error(site: str, exc: BaseException) -> None: pass

if TYPE_CHECKING:
    import discord
    from ollama_bot.ollama_chat_.ollama_chat_types import OllamaChatProtocol

    class _EventsPartsBase(OllamaChatProtocol):
        """分割された各イベント Mixin 間で参照し合うメソッド・属性の静的型宣言。"""

        _emotion_score_counters: Any
        _emotion_score_carryover: Any

        def _ensure_background_tasks_started(self) -> None: ...
        async def _process_queued_message(
            self,
            message: discord.Message,
            *,
            force_response: bool = False,
        ) -> None: ...
        def _passive_memory_queue(self) -> Any: ...
        async def _run_passive_memory_update(
            self,
            message: discord.Message,
            cid: int,
            *,
            user_text: str,
            should_update_summary: bool = False,
        ) -> None: ...
        async def _prospective_followup_loop(self) -> None: ...
        def _emotion_prereply_timeout_sec(self) -> float: ...
        def _emotion_presence_sync_timeout_sec(self) -> float: ...
        def _emotion_update_timeout_sec(self, *, needs_scoring: bool) -> float: ...
else:
    _EventsPartsBase = object


NO_SEND_CHANNEL_TTL_SEC = 6 * 3600  # 送信不可チャンネルの一時記録保持期間（6時間）

_PASSIVE_MEMORY_CUE_PATTERNS = re.compile(
    r'(?:'
    r'食べ(?:たい|よう|た|てる|ます|る|行(?:く|こう|った))|'
    r'飲(?:みたい|もう|んだ|んでる)|'
    r'飯|ごはん|昼飯|夕飯|朝飯|ステーキ|ラーメン|寿司|お刺身|刺身|そば|蕎麦|うどん|カレー|パン|パスタ|肉|魚|ピザ|スイーツ|お菓子|デザート|晩酌|酒|'
    r'今日(?:は|も)|明日(?:は|も)|今から|これから|後で|あとで|'
    r'買っ(?:た|てきた|ちゃった|たよ)|買おう|'
    r'行く(?:か|予定|つもり|ぞ)?|行っ(?:てくる|てきた|た)|出かけ(?:る|てくる)|帰っ(?:た|てきた|てる)|'
    r'見(?:た|てくる|てる)|観(?:た|てくる|てる)|遊(?:んだ|んでる)|'
    r'始め(?:た|る)|終わっ(?:た|たよ)|作っ(?:た|てる)|やっ(?:た|てる)|'
    r'して(?:る|きた|おく|みよう)|しようかな|することにした|決めた|'
    r'好(?:き|物)|嫌い|苦手|欲しい|ハマっ(?:てる|た)|推し|気になっ(?:てる|た)|予定|計画'
    r')'
)

TIER_GAME_START_PATTERNS = (
    "ティア表",
    "ティアメーカー",
    "ティアリスト",
    "tier表",
    "tier list",
    "tierlist",
    "tiergame",
    "tier_game",
    "tier",
)

TIER_GAME_START_INTENT_PATTERNS = (
    "しよう",
    "やろう",
    "やる",
    "遊ぼう",
    "遊ぶ",
    "開始",
    "スタート",
    "start",
    "募集",
    "やりたい",
    "プレイ",
)

def _normalize_channel_id(cid: Any) -> int | None:
    if cid is None or isinstance(cid, bool):
        return None
    if isinstance(cid, int):
        return cid
    if isinstance(cid, str):
        try:
            return int(cid)
        except ValueError:
            return None
    return None


def _looks_like_passive_memory_cue(text: str) -> bool:
    clean = re.sub(r"<@!?\d+>", "", str(text or "")).strip()
    clean = re.sub(r"https?://\S+", "", clean).strip()
    clean = re.sub(r"<a?:\w+:\d+>", "", clean).strip()
    meaningful = re.sub(r"[\s\[\]【】、。！？!?,.〜～…「」『』\"\'“”\(\)（）\-_/\\#@:;~wW草笑]+", "", clean)
    if len(meaningful) < 4:
        return False
    return bool(_PASSIVE_MEMORY_CUE_PATTERNS.search(clean))


def _looks_like_tier_game_start_text(text: str) -> bool:
    lowered = str(text or "").lower()
    cleaned = re.sub(r"^[!！\s]+", "", lowered)
    compact = re.sub(r"\s+", "", cleaned)
    if not any(pattern in lowered for pattern in TIER_GAME_START_PATTERNS):
        return False
    if compact in TIER_GAME_START_PATTERNS or compact in (
        "ティア表ゲーム",
        "ティアゲーム",
        "tier表ゲーム",
        "tiergame",
        "tier_game",
    ):
        return True
    return any(pattern in lowered for pattern in TIER_GAME_START_INTENT_PATTERNS)
