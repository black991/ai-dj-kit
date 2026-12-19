# Afrobeats / Amapiano 专场接歌技巧记忆

更新日期：2026-12-19  
代表曲目参考：`Tyla - Truth or Dare`（115.38 BPM，Amapiano/Afro）、`Doja Cat - Woman`（107.14 BPM，Afrobeats）

## 1. 曲风特征与最大坑点
- **典型速度**：Afrobeats 100–115 BPM（弹跳切分），Amapiano 110–115 BPM（稳定 16 分音符 Shaker + 重型木鼓 Log Drum）。
- **最大坑点**：Amapiano 的 **Log Drum 同时占了底鼓和带音高贝斯的频段（40–200 Hz）**！如果两首 Log Drum / 贝斯一起响，不仅发浑，还会因为音高滑音不合调立刻“走音翻车”。

## 2. 专场核心 5 招
1. **打击乐循环桥接（Percussive Loop Bridge / Drum Transplant）**：
   - 利用 4 轨只放新歌的 **纯鼓组 + 打击乐（Shaker / 沙锤 / Rimshot）**，压低 `Bass = 0`、`Vocals = 0`，提前 4–8 小节铺在旧歌底下，靠共同的非洲打击乐 DNA 自然过渡律动。
2. **Log Drum 低频隔离 + 调性核对**：
   - 进歌时务必把新歌 `Bass` 拉零；仅在调性兼容（Camelot 同调或相邻）时才允许短促重叠，否则必须用硬切或纯鼓过桥。
3. **清唱叠新鼓（Acapella Bridge）**：
   - 保留旧歌副歌人声甩柔和回声，底下的 Log Drum 直接换成新歌的非洲鼓组，听感极丝滑。
4. **Loop Roll 滚鼓爬升接第 1 拍**：
   - 在 Afrobeats 打击乐尾声抓 1–2 拍滚鼓加速并扫高通滤波，第 1 拍砸进下一首招牌 Log Drum 重拍。
5. **人声喊麦（Chant）瞬切 / 回声快切**：
   - 抓住 Afrobeats 副歌末尾的短促人声呼应或停顿，做 `vocal_throw` 或 1/2 拍回声快切，瞬间切入下一首。

## 3. 在本机引擎里的首选接法映射
- 同/近速 Afro 衔接：`stem_drum_transplant`、`stem_acapella_bridge`、`stem_drum_bass_swap`
- Afro ↔ Hip-Hop / Amapiano 能量切换：`loop_roll_drop`、`vocal_throw_cut`、`reverb_freeze_drop`
