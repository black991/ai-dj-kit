# AI DJ Companion Kit (for Mixxx 2.6+)

一个**可移植、无版权音频、无个人密钥**的 Mixxx 2.6 原生 4 轨 AI 打碟伴侣包。  
直接把整个压缩包发给别人的 AI Agent，让它按 [`AGENT_DEPLOY.md`](AGENT_DEPLOY.md) 自动完成部署即可。

## 核心特性
- **无硬编码路径**：自动探测 Windows / macOS / Linux 上的 Mixxx 目录与配置。
- **职业 DJ 双曲推演**：RANSAC 精确 BPM、4/8 小节乐句锁拍、`Loop-Out` 造乐尾、Master Sync + 10 秒无感缓拉原速、28 Hz 等功率 S 曲线 4 轨过渡。
- **两层自进化学习**：
  1. **个人口味层（本地）**：`memory/dj_taste.json`，越点 `👍 / 👎` 越懂你。
  2. **群体匿名蒸馏层（可选 Opt-in）**：纯数值特征采集 → `scripts/train_ranker.py` 聚合训练轻量逻辑排序模型 → 产出 `memory/collective_ranker.json` 回流给所有用户。

## 合规说明
本包不包含 Mixxx 本体、不包含任何商业音乐或分离音轨。Mixxx 遵循 GPLv2+，请用户自行从官网安装。
