# UK Garage (UKG) / 2-Step 专场接歌技巧记忆

更新日期：2026-12-19  
代表曲目参考：`NewJeans - New Jeans`（136.36 BPM，典型 2-Step / UKG 弹跳感）

## 1. 曲风特征与最大坑点
- **典型速度**：130–136 BPM（带摇摆 Swing 的碎拍踩镲与错位底鼓）。
- **最大坑点**：两首 2-Step 歌曲直接长叠会导致 **复杂碎拍踩镲打架（polyrhythmic clash）**，以及两股厚重温暖的 UKG sub-bass 相位抵消、发浑。

## 2. 专场核心 5 招
1. **严格卡 4 / 8 / 16 小节乐句 + 干净循环前奏**：
   - 不要把两首完整碎拍鼓组长叠 32 小节；先锁住下一首干净的 4/8 拍前奏 Loop（或仅放 `Other` 旋律/铺底），在 8 小节边界切入。
2. **Bass Swap（精准低频瞬换）**：
   - 进歌时彻底静音/切死新歌低音（`Bass = 0`），只在第 1 拍（Drop 或新 8 小节起点）瞬间互换低音，保证低频弹跳始终紧实有力。
3. **Wheel Up / Rewind / Backspin（倒放甩盘起飞）**：
   - 继承自英国 Sound System 文化：高潮前或跨速切换时高速倒转甩盘（`backspin_drop`），配合短暂留白再从第 1 拍炸出，极具现场张力。
4. **Dub Siren / 空间感回声与混响**：
   - UKG 与雷鬼/Dub 血脉相连：在过渡、起势或 breakdown 时用带高通阻尼的乒乓回声 + 扩散混响（`reverb_freeze_drop`）或轻微 **Dub Siren** 扫频，给舞池一个明确“要换招/要炸了”的信号。
5. **Quick Cut / 1 小节预告挑逗（Teaser）**：
   - 像 DJ EZ 一样节奏紧凑，善用 `drum_transplant` 或 1 拍硬切提前露出下一首鼓点，制造快节奏惊喜感。

## 3. 在本机引擎里的首选接法映射
- 同速 / 近速 UKG 衔接：`stem_drum_bass_swap`、`stem_drum_transplant`
- 跨风格 / 跨速炸进 UKG：`backspin_drop`、`pitch_riser_drop`、`reverb_freeze_drop`
- 制造高潮尖叫：`fakeout_drop`、`loop_roll_drop`
