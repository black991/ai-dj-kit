"""AI Natural Language DJ Brain — Real LLM (OpenAI-compatible) + Local Memory Fallback.

Security:
  - Optional API key is kept ONLY in process memory (or environment variables `DJ_LLM_API_KEY`).
  - NEVER written to disk, NEVER logged, and NEVER echoed back in API responses.

Capabilities:
  - Full multi-turn conversation aware of all library tracks (BPM/Key/LUFS/notes),
    live Deck 1/2 playback, queue, genre mode, last transition timestamp, and `dj/memory/`.
  - Can decide any of the 13 Club transitions, hot-swap/queue tracks, adjust cut points,
    switch 4-stem presets & live FX, toggle genre modes / pace / recording / emergency stop,
    and save new preference notes into `dj/memory/user_preferences.json`.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

from config import MEMORY_DIR, PREFS_JSON

# In-memory runtime LLM config (NEVER persisted to repo or logs!)
_LLM_RUNTIME: dict[str, str] = {
    "base_url": os.environ.get("DJ_LLM_BASE_URL", "https://api.deepseek.com/v1").rstrip("/"),
    "model": os.environ.get("DJ_LLM_MODEL", "deepseek-chat"),
    "api_key": os.environ.get("DJ_LLM_API_KEY") or os.environ.get("OPENAI_API_KEY") or "",
}

LLM_PRESETS = [
    {"id": "deepseek", "label": "DeepSeek (推荐·便宜聪明)", "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat"},
    {"id": "siliconflow", "label": "硅基流动 SiliconFlow", "base_url": "https://api.siliconflow.cn/v1", "model": "Qwen/Qwen2.5-7B-Instruct"},
    {"id": "qwen", "label": "通义千问 Qwen", "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "model": "qwen-plus"},
    {"id": "kimi", "label": "Moonshot Kimi", "base_url": "https://api.moonshot.cn/v1", "model": "moonshot-v1-8k"},
    {"id": "openai", "label": "OpenAI", "base_url": "https://api.openai.com/v1", "model": "gpt-4o-mini"},
    {"id": "ollama", "label": "本地 Ollama (免Key离线)", "base_url": "http://127.0.0.1:11434/v1", "model": "qwen2.5:7b"},
]

STYLE_LABELS = {
    "stem_acapella_bridge": "清唱叠新鼓 (Acapella Bridge)",
    "stem_drum_transplant": "鼓组移植 (Re-Drum)",
    "stem_drum_bass_swap": "4 轨鼓组瞬换 (Stem Swap)",
    "mashup_bed_drop": "4 轨现场 Mashup 叠轨 Drop",
    "reverb_freeze_drop": "混响冰冻洗白 (Reverb Freeze)",
    "vocal_throw_cut": "单字人声投掷 (Vocal Throw)",
    "fakeout_drop": "假 Drop 反转切歌 (Fakeout Drop)",
    "backspin_drop": "倒放甩盘 (UKG Backspin)",
    "transform_chop_drop": "韵律斩波 (Transform Chop)",
    "pitch_riser_drop": "音高爬升 (Pitch Riser)",
    "loop_roll_drop": "滚鼓加速炸场 (Loop Roll Drop)",
    "vinyl_brake_slam": "黑胶刹车硬切 (Vinyl Brake)",
    "echo_out_atmos": "静音人声回声淡出 (Echo Out)",
}

# Friendly aliases for all 31 library tracks (used by local fallback brain)
TRACK_ALIASES: list[tuple[list[str], str]] = [
    (["fe!n", "fein", "芬"], "FE!N"),
    (["sicko mode", "sicko"], "SICKO MODE"),
    (["highest in the room", "highest"], "HIGHEST IN THE ROOM"),
    (["squabble up", "squabble"], "squabble up"),
    (["dna"], "DNA."),
    (["tv off"], "tv off"),
    (["luther"], "luther"),
    (["humble"], "HUMBLE."),
    (["one dance"], "One Dance"),
    (["passionfruit", "百香果"], "Passionfruit"),
    (["shabang"], "Shabang"),
    (["janice"], "Janice STFU"),
    (["what did i miss"], "What Did I Miss?"),
    (["new bestie", "bestie"], "New Bestie"),
    (["no idea"], "No Idea"),
    (["no pole"], "No Pole"),
    (["atm"], "ATM"),
    (["let's rock", "lets rock", "kodak"], "Let's Rock"),
    (["vogue"], "VOGUE"),
    (["like that", "future", "metro"], "Like That"),
    (["open arms", "sza"], "Open Arms"),
    (["hotel lobby", "马思唯"], "Hotel Lobby"),
    (["嘻哈脑壳"], "嘻哈脑壳"),
    (["celebrate"], "Celebrate"),
    (["登录"], "登录"),
    (["根"], "根"),
    (["new jeans", "newjeans", "nj", "兔子"], "New Jeans"),
    (["quality control", "qc", "lil baby", "dababy", "baby"], "Baby"),
    (["truth or dare", "tyla", "泰拉"], "Truth or Dare"),
    (["doja", "woman", "豆荚"], "Woman"),
    (["travis", "ts"], "FE!N"),
    (["kendrick", "kdot", "喇叭"], "HUMBLE."),
    (["drake", "公鸭", "德雷克"], "One Dance"),
    (["don toliver", "托利弗"], "No Idea"),
    (["asen", "艾志恒"], "Celebrate"),
]


def get_llm_status() -> dict[str, Any]:
    key = _LLM_RUNTIME["api_key"]
    is_ollama = "127.0.0.1:11434" in _LLM_RUNTIME["base_url"] or "localhost:11434" in _LLM_RUNTIME["base_url"]
    configured = bool(key) or is_ollama
    hint = f"***{key[-4:]}" if len(key) >= 6 else ("(免Key)" if is_ollama else "")
    return {
        "configured": configured,
        "base_url": _LLM_RUNTIME["base_url"],
        "model": _LLM_RUNTIME["model"],
        "key_hint": hint,
        "presets": LLM_PRESETS,
    }


def configure_llm(base_url: str, model: str, api_key: str) -> dict[str, Any]:
    _LLM_RUNTIME["base_url"] = (base_url or _LLM_RUNTIME["base_url"]).strip().rstrip("/")
    _LLM_RUNTIME["model"] = (model or _LLM_RUNTIME["model"]).strip()
    if api_key is not None:
        cleaned = api_key.strip()
        if cleaned or "127.0.0.1:11434" in _LLM_RUNTIME["base_url"] or "localhost:11434" in _LLM_RUNTIME["base_url"]:
            _LLM_RUNTIME["api_key"] = cleaned
    return get_llm_status()


def clear_llm_key() -> dict[str, Any]:
    _LLM_RUNTIME["api_key"] = ""
    return get_llm_status()


def _call_chat_completions(messages: list[dict[str, str]], timeout: float = 18.0) -> str:
    base_url = _LLM_RUNTIME["base_url"]
    model = _LLM_RUNTIME["model"]
    api_key = _LLM_RUNTIME["api_key"] or "ollama"
    body = json.dumps(
        {
            "model": model,
            "messages": messages,
            "temperature": 0.45,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url}/chat/completions",
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data["choices"][0]["message"]["content"].strip()


def test_llm_connection() -> dict[str, Any]:
    st = get_llm_status()
    if not st["configured"]:
        return {"ok": False, "error": "请先填写 API Key（或选择本地 Ollama）"}
    try:
        out = _call_chat_completions(
            [{"role": "user", "content": "只回复两个字：就绪"}],
            timeout=12.0,
        )
        return {"ok": True, "reply": out[:40], "model": _LLM_RUNTIME["model"]}
    except urllib.error.HTTPError as exc:
        return {"ok": False, "error": f"HTTP {exc.code}: {exc.reason}"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:180]}


def _match_track(text_l: str, library: list[dict[str, Any]], exclude_title: str | None = None) -> dict[str, Any] | None:
    candidates: list[dict[str, Any]] = []
    for aliases, title_key in TRACK_ALIASES:
        if any(a in text_l for a in aliases):
            t = next((x for x in library if x["title"].lower() == title_key.lower()), None)
            if t and t not in candidates:
                candidates.append(t)
    for t in library:
        if t["title"].lower() in text_l or t["artist"].lower() in text_l:
            if t not in candidates:
                candidates.append(t)
    if not candidates:
        return None
    if exclude_title:
        non_cur = [c for c in candidates if c["title"].lower() != exclude_title.lower()]
        if non_cur:
            return non_cur[0]
    return candidates[0]


def _detect_explicit_style(text_l: str) -> tuple[str | None, str]:
    checks = [
        (["鼓组移植", "re-drum", "redrum", "换鼓", "移植鼓", "只换鼓"], "stem_drum_transplant", "你指定了鼓组移植 / Re-Drum"),
        (["混响冰冻", "冰冻", "云雾", "洗白", "freeze"], "reverb_freeze_drop", "你指定了混响冰冻洗白"),
        (["单字", "人声投掷", "甩人声", "vocal throw", "throw"], "vocal_throw_cut", "你指定了单字人声投掷"),
        (["假drop", "假 drop", "假高潮", "反转", "惊喜", "fakeout", "fake out"], "fakeout_drop", "你指定了假 Drop 反转"),
        (["倒放", "甩盘", "回拉", "rewind", "wheel up", "backspin"], "backspin_drop", "你指定了倒放甩盘"),
        (["斩波", "断续", "搓盘", "transform", "chop", "抖动"], "transform_chop_drop", "你指定了韵律斩波"),
        (["音高", "爬升", "升调", "变调", "riser", "pitch"], "pitch_riser_drop", "你指定了音高爬升 Riser"),
        (["滚鼓", "加速滚", "loop roll", "roll"], "loop_roll_drop", "你指定了滚鼓加速 Drop"),
        (["刹车", "黑胶急停", "brake", "急停切"], "vinyl_brake_slam", "你指定了黑胶刹车硬切"),
        (["清唱叠", "清唱过渡", "acapella bridge", "留人声接"], "stem_acapella_bridge", "你指定了清唱叠新鼓"),
        (["鼓组瞬换", "stem swap", "四轨瞬换", "4轨瞬换", "808瞬换"], "stem_drum_bass_swap", "你指定了 4 轨鼓组与 808 瞬换"),
        (["mashup", "混编", "叠轨"], "mashup_bed_drop", "你指定了 4 轨 Mashup 叠轨 Drop"),
        (["回声淡出", "echo out", "淡出进氛围", "安全淡出"], "echo_out_atmos", "你指定了静音人声回声淡出"),
    ]
    for kws, style, why in checks:
        if any(k in text_l for k in kws):
            return style, why
    return None, ""


def _decide_style_by_mood_and_context(
    text_l: str,
    cur_t: dict[str, Any] | None,
    nxt_t: dict[str, Any] | None,
    genre_mode: str,
    memory_rules: dict[str, Any],
) -> tuple[str, str]:
    explicit, ex_why = _detect_explicit_style(text_l)
    if explicit:
        return explicit, ex_why

    cur_bpm = float(cur_t["bpm"]) if cur_t else 120.0
    nxt_bpm = float(nxt_t["bpm"]) if nxt_t else 120.0
    bpm_diff = abs(cur_bpm - nxt_bpm)
    nxt_drop = float(nxt_t.get("first_drop_sec", 99.0)) if nxt_t else 10.0

    is_hype = any(k in text_l for k in ["炸", "燃", "蹦迪", "嗨", "高潮", "爽", "爆", "猛", "冲击", "hype", "hard"])
    is_smooth = any(k in text_l for k in ["丝滑", "顺", "柔", "舒服", "平滑", "自然", "无缝", "smooth", "clean", "gentle"])
    is_dreamy = any(k in text_l for k in ["空灵", "氛围", "仙", "飘", "放松", "慢", "治愈", "迷幻", "dreamy", "atmos", "chill"])
    is_groovy = any(k in text_l for k in ["律动", "摇", "弹", "groove", "afro", "非洲", "摇摆"])
    is_hiphop = any(k in text_l for k in ["嘻哈", "说唱", "街头", "帅", "酷", "trap", "hiphop", "hip-hop"])
    is_bridge = any(k in text_l for k in ["跨速", "提速", "加速", "太快", "差太多", "跳太大"])

    if is_hype:
        if bpm_diff <= 2.5:
            return "loop_roll_drop", f"你想要“炸一点”，且两曲速度几乎同步（差 {bpm_diff:.1f} BPM），滚鼓加速接第 1 拍最炸。"
        if bpm_diff >= 15.0:
            return "backspin_drop", f"你想要“炸一点”，且跨速较大（{cur_bpm:.0f}→{nxt_bpm:.0f} BPM），用 UKG 高速倒放甩盘重置能量最爽。"
        return "fakeout_drop", f"你想要“炸一点”，当前跨度 {bpm_diff:.1f} BPM，假 Drop 反转留半拍空气再砸进新歌最能炒热气氛。"
    if is_dreamy:
        if bpm_diff >= 12.0 or genre_mode == "ukg":
            return "reverb_freeze_drop", "你想要“空灵/氛围感”，混响冰冻把人声化作空间云雾后落地新歌最契合。"
        return "echo_out_atmos", "你想要“氛围/放松”，用静音人声回声淡出零打架地滑入下一首。"
    if is_smooth:
        if bpm_diff <= 6.0:
            return "stem_drum_transplant", f"你想要“丝滑无缝”，两曲差仅 {bpm_diff:.1f} BPM，先移植新歌鼓组再换旋律最自然。"
        if bpm_diff <= 11.0:
            return "stem_acapella_bridge", "你想要“丝滑无缝”，用 4 轨纯清唱叠新歌纯伴奏过渡，零人声打架且保留情绪。"
        return "pitch_riser_drop", f"你想要“丝滑”但速度跨度达 {bpm_diff:.1f} BPM，用音高爬升制造加速感桥接最顺耳。"
    if is_groovy:
        if bpm_diff <= 9.0:
            return "stem_drum_transplant", "你强调“律动感”，用 Afrobeats 招牌鼓组移植让身体提前踩进新节奏。"
        return "stem_acapella_bridge", "你强调“律动感”，保留旧歌人声的同时切换下方鼓组最抓耳。"
    if is_hiphop:
        if bpm_diff <= 3.0:
            return "transform_chop_drop", "你想要“嘻哈/街头味”，按拍速做韵律斩波再砸第 1 拍很有打碟范。"
        return "vocal_throw_cut", "你想要“嘻哈/酷炫感”，抽空伴奏只甩最后一句人声回声最经典。"
    if is_bridge:
        if bpm_diff >= 12.0:
            return "pitch_riser_drop", f"当前速度差 {bpm_diff:.1f} BPM，用音高爬升 Riser 平顺过渡到新速度。"
        return "reverb_freeze_drop", "用混响冰冻清场，避免强行拉速导致人声变调。"

    modes = memory_rules.get("genre_modes", {})
    mode_cfg = modes.get(genre_mode) or modes.get("auto") or {}
    for rule in mode_cfg.get("rules", []):
        if "if_bpm_diff_lte" in rule and bpm_diff > float(rule["if_bpm_diff_lte"]):
            continue
        if "if_bpm_diff_gt" in rule and bpm_diff <= float(rule["if_bpm_diff_gt"]):
            continue
        if "if_next_drop_lte" in rule and nxt_drop > float(rule["if_next_drop_lte"]):
            continue
        if "use" in rule:
            return str(rule["use"]), f"依据记忆库 [{mode_cfg.get('label', genre_mode)}] 规则：{rule.get('reason', '')}"
        if "default" in rule:
            return str(rule["default"]), f"依据记忆库 [{mode_cfg.get('label', genre_mode)}] 默认策略：{rule.get('reason', '')}"
    return "stem_acapella_bridge", "使用默认的零冲突清唱叠新鼓接法。"


def _try_llm_plan(
    prompt: str,
    context: dict[str, Any],
    chat_history: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    st = get_llm_status()
    if not st["configured"]:
        return None
    try:
        sys_prompt = (
            "你是一个专业、风趣、接地气的 Club 现场 AI DJ，正在实时操控用户的 4 轨分轨打碟台。"
            "你会自然理解用户的任何情绪、吐槽、反馈、闲聊和选歌想法（绝不生硬回复模板）。"
            "你必须只输出一段合法 JSON（不要 markdown 代码块），字段如下：\n"
            "{\n"
            '  "reply": "用自然的大白话中文回答用户，像真人 DJ 伙伴一样解释你的决定或回应吐槽",\n'
            '  "transition_style": null 或以下 13 种之一,\n'
            '  "trigger_now": true/false (用户说切歌/切下一首/现在切/来个XX切过去时设 true；仅提前设定下一首怎么接时设 false),\n'
            '  "target_track_title": null 或曲库中完全匹配的 title（设到备用碟/队首下一首）,\n'
            '  "add_track_title": null 或曲库中完全匹配的 title（追加到队列末尾）,\n'
            '  "load_deck": null 或 {"deck": 1或2, "title": "曲库中完全匹配的 title", "play": true/false},\n'
            '  "transport": null | "play" | "pause",\n'
            '  "auto_mix": null | true | false,\n'
            '  "stem_preset": null | "full" | "instrumental" | "acapella" | "no_drums" | "no_bass",\n'
            '  "fx_action": null | "hpf_up" | "lpf_down" | "filter_reset" | "echo_on" | "echo_off" | "reverb_freeze" | "reverb_unfreeze" | "backspin" | "brake" | "chop_8th" | "chop_16th" | "chop_off" | "loop4" | "loop8" | "loop_exit" | "drum_hpf" | "melody_hpf" | "vocal_hpf" | "stem_flt_reset",\n'
            '  "genre_mode": null | "auto" | "hiphop" | "afrobeats" | "ukg",\n'
            '  "pace": null | "quick_mix" | "full",\n'
            '  "recording": null | true | false,\n'
            '  "emergency_stop": false,\n'
            '  "adjust_full_out": null 或 {"title": "曲名", "full_out_sec": 数字},\n'
            '  "save_memory_note": null 或 "值得长期记住的用户偏好"\n'
            "}\n"
            f"可用 13 招接歌: {json.dumps(STYLE_LABELS, ensure_ascii=False)}\n"
            f"当前实时打碟台与曲库状态: {json.dumps(context, ensure_ascii=False)}"
        )
        msgs: list[dict[str, str]] = [{"role": "system", "content": sys_prompt}]
        for m in (chat_history or [])[-8:]:
            role = "user" if m.get("role") == "user" else "assistant"
            msgs.append({"role": role, "content": str(m.get("text", ""))[:400]})
        msgs.append({"role": "user", "content": prompt})

        raw = _call_chat_completions(msgs, timeout=18.0)
        raw = re.sub(r"^```(?:json)?|```$", "", raw, flags=re.MULTILINE).strip()
        m_obj = re.search(r"\{[\s\S]*\}", raw)
        if m_obj:
            raw = m_obj.group(0)
        parsed = json.loads(raw)
        if isinstance(parsed, dict) and "reply" in parsed:
            if parsed.get("save_memory_note"):
                save_user_preference_note(str(parsed["save_memory_note"]))
            if parsed.get("transition_style") not in STYLE_LABELS:
                parsed["transition_style"] = None
            parsed["engine_used"] = f"llm:{_LLM_RUNTIME['model']}"
            return parsed
    except Exception:
        return None
    return None


def save_user_preference_note(note: str) -> None:
    try:
        data = json.loads(PREFS_JSON.read_text(encoding="utf-8")) if PREFS_JSON.is_file() else {}
        notes = data.setdefault("chat_notes", [])
        notes.append({"at": datetime.now().strftime("%Y-%m-%d %H:%M"), "note": note})
        data["updated_at"] = datetime.now().strftime("%Y-%m-%d")
        PREFS_JSON.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def plan_dj_command(
    message: str,
    *,
    library: list[dict[str, Any]],
    active_track: dict[str, Any] | None,
    idle_track: dict[str, Any] | None,
    genre_mode: str,
    memory_rules: dict[str, Any],
    running: bool,
    last_transition: dict[str, Any] | None = None,
    chat_history: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    msg = message.strip()
    tl = msg.lower()

    # Try real LLM brain first when configured!
    lib_compact = [
        {"title": t["title"], "artist": t["artist"], "bpm": t["bpm"], "key": t.get("camelot", ""), "dur": t.get("duration_sec", 0)}
        for t in library
    ]
    prefs = {}
    if PREFS_JSON.is_file():
        try:
            prefs = json.loads(PREFS_JSON.read_text(encoding="utf-8"))
        except Exception:
            pass

    ctx = {
        "running": running,
        "active": f"{active_track['artist']} - {active_track['title']}" if active_track else None,
        "active_bpm": active_track["bpm"] if active_track else None,
        "idle": f"{idle_track['artist']} - {idle_track['title']}" if idle_track else None,
        "idle_bpm": idle_track["bpm"] if idle_track else None,
        "genre_mode": genre_mode,
        "last_transition": last_transition,
        "user_preferences": prefs.get("chat_notes", [])[-5:],
        "library": lib_compact,
    }
    llm_plan = _try_llm_plan(msg, ctx, chat_history)
    if llm_plan is not None:
        return {
            "reply": str(llm_plan.get("reply", "已按你的要求处理。")),
            "actions": llm_plan,
            "chosen_style": llm_plan.get("transition_style"),
            "engine_used": llm_plan.get("engine_used", "llm"),
        }

    # --- Local Rule Fallback (when no LLM API Key is configured yet) ---
    actions: dict[str, Any] = {}
    notes: list[str] = []
    chosen_style: str | None = None

    if tl == "滚" or any(k in tl for k in ["操你", "傻逼", "你真笨", "太垃圾", "弱智", "滚蛋", "滚开"]):
        return {
            "reply": "抱歉刚才误判了你的话。点对话框右上角「⚙️ 接入大模型」填一个 DeepSeek / Qwen / Ollama 接口，我就能真正像真人 DJ 一样跟你自由聊；目前本地模式也可以直接说“切早了/切晚了/现在放什么/下一首换XX”。",
            "actions": {},
            "chosen_style": None,
            "engine_used": "local_memory_brain",
        }

    if any(k in tl for k in ["切早了", "太早了", "没放完", "没播完", "提前切", "掐掉"]):
        if last_transition:
            dur_s = float(last_transition["from_dur_sec"])
            out_s = float(last_transition["from_out_sec"])
            new_out = min(max(out_s + 4.0, round(dur_s - 2.0, 1)), round(dur_s - 0.8, 1))
            actions["adjust_full_out"] = {"title": last_transition["from_title"], "full_out_sec": new_out}
            save_user_preference_note(f"《{last_transition['from_label']}》上次在 {out_s:.1f}s/{dur_s:.1f}s 切出偏早，已改到 {new_out:.1f}s。")
            return {
                "reply": (
                    f"确实切早了：上一首《{last_transition['from_label']}》在 {out_s:.1f}s / {dur_s:.1f}s 就切走了（少放了 {dur_s - out_s:.1f} 秒）。"
                    f"已把它在「完整播放」模式下的切出点推迟到 {new_out:.1f}s 并记入 dj/memory/track_notes.json。"
                ),
                "actions": actions,
                "chosen_style": None,
                "engine_used": "local_memory_brain",
            }
        return {
            "reply": "记住了，现在「完整播放」模式会放到接近真正曲尾（结束前约 2.2 秒）再切，不再提前掐掉尾奏。",
            "actions": {},
            "chosen_style": None,
            "engine_used": "local_memory_brain",
        }

    if any(k in tl for k in ["切晚了", "太晚了", "拖太久", "太长了"]):
        if last_transition:
            out_s = float(last_transition["from_out_sec"])
            new_out = max(30.0, round(out_s - 8.0, 1))
            actions["adjust_full_out"] = {"title": last_transition["from_title"], "full_out_sec": new_out}
            return {
                "reply": f"收到！已把《{last_transition['from_label']}》的切出点提前到 {new_out:.1f}s 并写入曲目记忆。",
                "actions": actions,
                "chosen_style": None,
                "engine_used": "local_memory_brain",
            }

    if any(k in tl for k in ["刚刚怎么接", "上一首", "怎么回事", "出错", "接错", "切错", "太生硬", "不好听", "难听"]):
        if last_transition:
            sname = STYLE_LABELS.get(last_transition["style"], last_transition["style"])
            return {
                "reply": (
                    f"刚才是 {last_transition['at']} 用【{sname}】把《{last_transition['from_label']}》（{last_transition['from_out_sec']:.1f}s / {last_transition['from_dur_sec']:.1f}s）切到了《{last_transition['to_label']}》。"
                    "如果切早了请说“切早了”；如果想换接法，直接说“下一首丝滑一点”或指定具体技法。"
                ),
                "actions": {},
                "chosen_style": None,
                "engine_used": "local_memory_brain",
            }
        return {
            "reply": "本次开机后还没有发生自动切歌记录。你可以说“现在放什么”或点名想播的歌。",
            "actions": {},
            "chosen_style": None,
            "engine_used": "local_memory_brain",
        }

    if any(k in tl for k in ["现在放什么", "当前放", "什么歌", "下一首是什么", "下首是什么"]):
        a_txt = f"《{active_track['label']}》（{active_track['bpm']} BPM）" if active_track else "未播放"
        i_txt = f"《{idle_track['label']}》（{idle_track['bpm']} BPM）" if idle_track else "暂无"
        return {
            "reply": f"当前主碟：{a_txt}；备用碟下一首：{i_txt}。",
            "actions": {},
            "chosen_style": None,
            "engine_used": "local_memory_brain",
        }

    if any(k in tl for k in ["记住", "以后都", "记下来", "偏好"]):
        save_user_preference_note(msg)
        notes.append("已写入长期记忆 `dj/memory/user_preferences.json`")

    if any(k in tl for k in ["急停", "全部停", "停止播放", "闭嘴", "关掉声音", "stop all"]):
        actions["emergency_stop"] = True
        return {"reply": "收到，已立即急停所有碟片与录音，交还给你人工接管。", "actions": actions, "chosen_style": None, "engine_used": "local_memory_brain"}

    if any(k in tl for k in ["关闭自动接歌", "关掉自动接歌", "停掉自动接歌", "手动模式", "手动打碟"]):
        actions["auto_mix"] = False
        notes.append("已关闭 AI 自动接歌（交给你手动或按按钮切歌）")
    elif any(k in tl for k in ["开启自动接歌", "打开自动接歌", "自动接歌", "自动打碟", "ai自动"]):
        actions["auto_mix"] = True
        notes.append("已开启 AI 自动接歌（到切出点会自动预载下一首并执行 4 轨混音）")

    if tl in ("暂停", "停", "pause", "停一下", "先暂停"):
        actions["transport"] = "pause"
        return {"reply": "已暂停当前主碟播放。", "actions": actions, "chosen_style": None, "engine_used": "local_memory_brain"}
    if tl in ("播放", "开始", "play", "继续", "继续播", "开始播放", "开播", "放歌"):
        actions["transport"] = "play"
        return {"reply": "已启动当前主碟播放！", "actions": actions, "chosen_style": None, "engine_used": "local_memory_brain"}

    if any(k in tl for k in ["开始录音", "开录", "录下来", "录制"]):
        actions["recording"] = True
        notes.append("已开始现场无损 WAV 录音")
    elif any(k in tl for k in ["停止录音", "停录", "结束录音"]):
        actions["recording"] = False
        notes.append("已停止录音并保存 WAV")

    if any(k in tl for k in ["完整版", "播完整", "放完整"]):
        actions["pace"] = "full"
        notes.append("播放节奏切为「完整播放」")
    elif any(k in tl for k in ["快切", "夜店节奏", "quick mix", "quick-mix"]):
        actions["pace"] = "quick_mix"
        notes.append("播放节奏切为「夜店快切 (Quick-Mix)」")

    if any(k in tl for k in ["ukg", "garage", "2-step", "2step", "车库"]):
        actions["genre_mode"] = "ukg"
        genre_mode = "ukg"
        notes.append("专场模式切到「UK Garage / 2-Step」")
    elif any(k in tl for k in ["afro", "amapiano", "非洲", "木鼓"]):
        actions["genre_mode"] = "afrobeats"
        genre_mode = "afrobeats"
        notes.append("专场模式切到「Afrobeats / Amapiano」")
    elif any(k in tl for k in ["hiphop 专场", "hip-hop 专场", "嘻哈专场", "trap专场", "trap 专场", "切到嘻哈", "切到hiphop"]):
        actions["genre_mode"] = "hiphop"
        genre_mode = "hiphop"
        notes.append("专场模式切到「Hip-Hop / Trap」")
    elif any(k in tl for k in ["智能混搭", "混搭模式", "open-format", "自动模式"]):
        actions["genre_mode"] = "auto"
        genre_mode = "auto"
        notes.append("专场模式切回「智能混搭」")

    if any(k in tl for k in ["消人声", "消掉人声", "去人声", "去掉人声", "纯伴奏", "只留伴奏", "只要伴奏", "instrumental", "不要人声", "关人声", "关掉人声"]):
        actions["stem_preset"] = "instrumental"
        notes.append("当前主碟切到「消人声纯伴奏」")
    elif any(k in tl for k in ["纯清唱", "只要人声", "只留人声", "acapella", "清唱模式"]) and not any(k in tl for k in ["接", "切到", "下一首", "过渡", "换成"]):
        actions["stem_preset"] = "acapella"
        notes.append("当前主碟切到「纯清唱 (Acapella)」")
    elif any(k in tl for k in ["抽鼓", "去鼓", "不要鼓", "关掉鼓", "去掉鼓"]):
        actions["stem_preset"] = "no_drums"
        notes.append("当前主碟已抽掉鼓组")
    elif any(k in tl for k in ["去贝斯", "去低音", "切掉808", "切808", "不要低音", "关贝斯"]):
        actions["stem_preset"] = "no_bass"
        notes.append("当前主碟已切掉贝斯 / 808")
    elif any(k in tl for k in ["恢复全部", "全开", "恢复4轨", "恢复音轨", "全部打开"]):
        actions["stem_preset"] = "full"
        notes.append("当前主碟已恢复全部 4 轨")

    fx_checks = [
        (["解冻混响", "解除冰冻", "unfreeze"], "reverb_unfreeze", "已解除混响冰冻"),
        (["鼓高通", "鼓滤波"], "drum_hpf", "已给鼓组挂高通滤波（低音保留）"),
        (["旋律高通", "旋律滤波"], "melody_hpf", "已给旋律挂高通滤波"),
        (["人声高通", "人声滤波"], "vocal_hpf", "已给人声挂高通滤波"),
        (["分轨滤波归位", "取消分轨滤波"], "stem_flt_reset", "已重置分轨独立滤波"),
        (["1/16", "十六分"], "chop_16th", "已开启 1/16 韵律斩波"),
        (["1/8", "八分", "开斩波"], "chop_8th", "已开启 1/8 韵律斩波"),
        (["停斩", "关斩波"], "chop_off", "已关闭斩波"),
        (["4拍loop", "4拍循环", "锁4拍"], "loop4", "已锁定 4 拍 Loop"),
        (["8拍loop", "8拍循环", "锁8拍"], "loop8", "已锁定 8 拍 Loop"),
        (["退出loop", "退loop", "解除循环", "关循环"], "loop_exit", "已退出 Loop"),
        (["低通", "闷一点", "潜水"], "lpf_down", "已拉下低通滤波"),
        (["高通", "薄一点"], "hpf_up", "已扫起高通滤波"),
        (["滤波归位", "关滤波"], "filter_reset", "已归位整曲滤波"),
        (["关回声", "回声off"], "echo_off", "已关闭回声"),
        (["开回声", "回声on", "加回声"], "echo_on", "已开启人声回声甩尾"),
    ]
    if "切" not in tl and "接" not in tl and "换" not in tl:
        for kws, fx_act, desc in fx_checks:
            if any(k in tl for k in kws):
                actions["fx_action"] = fx_act
                notes.append(desc)
                break

    wants_queue_add = any(k in tl for k in ["加到队列", "加入队列", "排在后面", "排到最后", "待会儿放"])
    wants_transition_intent = any(
        k in tl for k in ["切", "接", "换", "过渡", "下一首", "播", "放", "炸", "丝滑", "反转", "甩盘", "冰冻", "斩波", "爬升", "移植", "清唱叠", "投掷", "滚鼓", "刹车", "回声", "mashup"]
    )
    matched_track = _match_track(tl, library, exclude_title=(active_track["title"] if active_track else None))

    # Direct deck load intent: e.g. "把 FE!N 载入 D1" / "D2 装 NewJeans"
    explicit_d1 = any(k in tl for k in ["d1", "deck 1", "deck1", "1号碟", "左碟", "一碟"])
    explicit_d2 = any(k in tl for k in ["d2", "deck 2", "deck2", "2号碟", "右碟", "二碟"])
    if matched_track and (explicit_d1 or explicit_d2):
        target_dk = 1 if explicit_d1 else 2
        auto_p = any(k in tl for k in ["直接播", "并播放", "开播", "马上播"])
        actions["load_deck"] = {"deck": target_dk, "track_id": matched_track["id"], "play": auto_p}
        notes.append(f"已将《{matched_track['label']}》直接载入 Mixxx Deck {target_dk}" + (" 并开始播放" if auto_p else ""))
        return {
            "reply": "；".join(notes),
            "actions": actions,
            "chosen_style": None,
            "engine_used": "local_memory_brain",
        }

    if matched_track and wants_queue_add:
        actions["add_track_id"] = matched_track["id"]
        notes.append(f"已把《{matched_track['label']}》加入待播队列末尾")
    elif matched_track or wants_transition_intent:
        genre_switch_only = bool(actions.get("genre_mode")) and not any(
            k in tl for k in ["接法", "过渡", "下一首", "怎么接", "接过去", "甩盘", "刹车", "滚鼓", "冰冻", "反转", "斩波", "爬升", "移植", "切歌"]
        )
        only_meta = bool(notes) and not matched_track and (
            genre_switch_only
            or not any(k in tl for k in ["切歌", "切过去", "切下一首", "换下一首", "换歌", "接歌", "怎么接", "接法", "过渡", "下一首", "现在切", "马上切", "来个"])
        )
        if not only_meta:
            target_next = matched_track or idle_track
            if matched_track:
                if not running and any(k in tl for k in ["播放", "放", "播", "听"]):
                    actions["play_track_now_id"] = matched_track["id"]
                    notes.append(f"已将《{matched_track['label']}》载入主碟并立即开始播放")
                    return {
                        "reply": "；".join(notes),
                        "actions": actions,
                        "chosen_style": None,
                        "engine_used": "local_memory_brain",
                    }
                actions["hot_swap_track_id"] = matched_track["id"]
                notes.append(f"已将下一首设为《{matched_track['label']}》（BPM {matched_track['bpm']}）并预载到备用碟")

            style, why = _decide_style_by_mood_and_context(tl, active_track, target_next, genre_mode, memory_rules)
            chosen_style = style
            actions["transition_style"] = style
            style_name = STYLE_LABELS.get(style, style)

            is_future_only = any(k in tl for k in ["下一首", "下首", "待会", "等会", "一会儿"]) and not any(
                k in tl for k in ["切下一首", "换下一首", "现在", "马上", "立刻"]
            )
            wants_now = (not is_future_only) and any(
                k in tl for k in ["现在", "马上", "立刻", "直接切", "切过去", "切歌", "切下一首", "换下一首", "换歌", "来个", "触发", "炸过去", "接过去"]
            )
            if wants_now:
                actions["trigger_now"] = True
                notes.append(f"立刻在 Mixxx 中执行 4 轨现场切歌【{style_name}】")
            else:
                notes.append(f"已将下一首接歌方式设为【{style_name}】")
            notes.append(f"理由：{why}")

    if not notes:
        notes.append(
            "我现在还没接大模型，只能处理明确的打碟指令。点右上角「⚙️ 接入大模型」填入 DeepSeek / 硅基流动 / 通义千问 / Kimi / Ollama 接口后，我就能像真人 DJ 一样跟你自由对话、理解吐槽并自主决定怎么接歌！"
        )

    return {
        "reply": "；".join(notes),
        "actions": actions,
        "chosen_style": chosen_style,
        "engine_used": "local_memory_brain",
    }
