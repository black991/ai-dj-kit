# DJ Agent 持久化记忆库（`dj/memory/`）

本目录是 AI Music Studio 的 **DJ 专属长期记忆库**。任何新会话或智能体在排歌、混音、调优或控制 Live 打碟台前，**先读取本目录**，并把新学到的技巧、用户听感反馈和曲目实战笔记写回这里。

## 文件清单

| 文件 | 作用 | 读取方 |
| --- | --- | --- |
| `genre_ukg.md` | UK Garage / 2-Step 专场接歌技法 | 智能体 & 策划 |
| `genre_afrobeats.md` | Afrobeats / Amapiano 专场接歌技法 | 智能体 & 策划 |
| `genre_hiphop_trap.md` | Hip-Hop / Trap / R&B 专场接歌技法 | 智能体 & 策划 |
| `transition_rules.json` | 机器可读的自动选招规则（支持 `auto` / `hiphop` / `afrobeats` / `ukg` 专场模式） | **`dj/live_club_server.py` 实时读取** |
| `track_notes.json` | 当前曲库 7 首歌的实测结构、推荐切点与避坑笔记 | 智能体 & Live 引擎 |
| `user_preferences.json` | 用户审美口味、响度安全线、交互偏好 | 智能体 |

## 记忆更新规范

1. 网上学到新技法 → 写入对应 `genre_*.md`（附适用场景与避免误用的坑），若引擎支持则同步加入 `transition_rules.json`。
2. 某首歌测出更好切点或发现人声/808 冲突 → 更新 `track_notes.json`。
3. 用户听完给出新的喜欢/不喜欢 → 写入 `user_preferences.json`，并注明日期。
4. 只写已经验证的本地实测数据或注明来源的技法总结；不写入任何密钥或令牌。
