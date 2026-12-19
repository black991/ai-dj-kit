# Hip-Hop / Trap / R&B 专场接歌技巧记忆

更新日期：2026-12-19  
代表曲目参考：`Drake - New Bestie`、`Don Toliver - VOGUE`、`Kodak Black / Don Toliver - Let's Rock`、`Quality Control - Baby`

## 1. 曲风特征与最大坑点
- **典型速度**：R&B/Boom-Bap 70–108 BPM；Trap 125–155 BPM（半速体感 62–78 BPM，军鼓在第 3 拍）。
- **最大坑点**：① 人声极密，长叠必打架；② **带音高的长 808 滑音低频** 互相撞调会严重浑浊；③ 慢歌强行拉速到 135 BPM 会变“花栗鼠”。

## 2. 专场核心 6 招
1. **Quick Mix + Drop on the "1"（第 1 拍快切）**：
   - 不拖泥带水，每首放最抓耳段落，数准 4/8 小节边界在第 1 拍干净砸入下一首。
2. **Vocal Throw（单字人声投掷）**：
   - 抓住上一首最后一句或最后一个重音单词甩出立体声乒乓回声，同时干脆切断伴奏，下一拍砸出新歌重鼓。
3. **Transform Chop（韵律斩波）+ Baby Scratch（刮盘模拟）**：
   - 对短循环做八分/十六分音符快速开关推子斩波（`transform_chop_drop`），或在进歌第 1 拍前做轻巧的前后搓盘抖动（模拟 Scratch In），嘻哈质感拉满。
4. **Vinyl Brake / Backspin（黑胶急停 / 倒放甩盘）**：
   - Trap 与 Rap 最经典的标点符号：刹车（轻挂高通防轰头）或高速倒转清场，留半拍空气后再砸新 808。
5. **Fakeout Drop（假 Drop 反转切歌）**：
   - 沿上一首高潮前蓄力拉满情绪，第 1 拍突然切断并砸进完全意想不到的另一首重拍/副歌。
6. **半速 / 倍速数学桥接 + Pitch Riser**：
   - 70 BPM Trap ↔ 140 BPM UKG/Jersey Club 视为 **2 倍速关系**；非倍速大跨度用 `pitch_riser_drop` 音高爬升或 `reverb_freeze_drop` 混响冰冻过渡。

## 3. 在本机引擎里的首选接法映射
- 同速 / 近速 Trap & Hip-Hop：`loop_roll_drop`、`fakeout_drop`、`stem_drum_bass_swap`
- 招牌嘻哈花活：`vocal_throw_cut`、`transform_chop_drop`、`vinyl_brake_slam`
- 跨速 / 氛围桥接：`mashup_bed_drop`、`reverb_freeze_drop`、`pitch_riser_drop`
