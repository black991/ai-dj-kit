# AGENT_DEPLOY.md — 自动部署手册（给接收方的 AI Agent 阅读）

你是帮用户部署 **AI DJ Companion Kit (Mixxx 2.6 原生 4 轨版)** 的 AI 编码助手。  
本包 **不含任何版权音乐、不含任何 API Key、不含任何作者本机路径**。请按下面步骤一步步在用户本机完成部署与验证。

---

## 0. 环境体检（先跑这一条）

```bash
python scripts/setup_check.py
```

脚本会以 JSON 返回当前系统是否缺少 Python 依赖、Mixxx 2.6、虚拟 MIDI 端口、FFmpeg 等。

---

## 1. 创建隔离 Python 环境并安装依赖

```bash
python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

pip install -r requirements.txt
```

> 可选：如果用户要在本机用 GPU/CPU 跑 4 轨分离（生成 `.stem.mp4`），另外安装 `torch`、`torchaudio`、`beat-this`（建议放独立磁盘目录）。

---

## 2. 准备外部软件（不捆绑分发，遵循 GPLv2+ 合规）

1. **Mixxx 2.6+**：引导用户从官方页面安装 https://mixxx.org/download/
2. **虚拟 MIDI 回环端口**（默认端口名 `FLMCP Req`，可用环境变量 `AI_DJ_MIDI_PORT` 覆盖）：
   - **Windows**：安装 `loopMIDI`，新建一个端口名为 `FLMCP Req`。
   - **macOS**：打开「音频 MIDI 设置」启用 IAC 驱动程序并建端口 `FLMCP Req`。
   - **Linux**：加载 `snd-virmidi` 内核模块。
3. **FFmpeg**：安装并加入 `PATH`。

---

## 3. 导入用户自己的合法曲库 & 生成结构档案

1. 让用户把自己的音频文件（`.mp3` / `.flac` / `.wav` / `.m4a`）放到 `data/library/`，若已有 4 轨 `.stem.mp4` 与 `.analysis.json` 放到 `data/stems/`。
2. 生成曲库数据库与 RANSAC 精确节拍档案：
   ```bash
   python -c "import sys; sys.path.insert(0,'src'); import library_db; library_db.main()"
   python src/build_track_profiles.py
   ```
3. 把 `mixxx_mapping/AI_Music_Studio.js` 与 `AI_Music_Studio.midi.xml` 复制到 Mixxx 控制器的 `controllers/` 目录（首次启动 `src/mixxx_console_server.py` 时也会自动复制）。
4. 在 Mixxx **首选项 → 控制器** 里勾选 `FLMCP Req`，映射选择 `AI Music Studio Club Live + 4-Stem MIDI Controller v4`。

---

## 4. 启动伴侣操作台并验证

```bash
python src/mixxx_console_server.py
```

- 打开浏览器访问 `http://127.0.0.1:8787`。
- 验证检查项：
  1. `GET http://127.0.0.1:8787/api/state` 返回 `midi_connected: true`、`library` 数量正确。
  2. `GET http://127.0.0.1:8787/api/collective/status` 返回正常 JSON。
  3. 确认 Mixxx 桌面端输出音频设备已选好（WASAPI / ASIO / CoreAudio）。

---

## 5. 群体匿名学习与策略蒸馏（默认关闭，隐私优先）

- **采集（Opt-in）**：默认 `opt_in: false`。用户主动开启后（`POST /api/collective/optin {"opt_in": true}`），每次点评 `👍 / 👎` 只会向 `data/exports/anon_feedback_outbox.jsonl` 追加一条**纯数值/分类特征记录**（无音频、无歌名、无歌手、无路径）。
- **聚合训练 & 蒸馏**：把多个用户自愿提交的 `*.jsonl` 放进 `collective_inbox/`，运行：
  ```bash
  python scripts/train_ranker.py --inbox collective_inbox/ --out memory/collective_ranker.json
  ```
  训练完产出极轻量的 `memory/collective_ranker.json`（仅包含权重字典），发给任何用户覆盖到 `memory/` 后调用：
  ```bash
  curl -X POST http://127.0.0.1:8787/api/collective/reload_ranker
  ```
  即刻让所有人的双曲推演器享受“群体老 DJ 蒸馏直觉”。

---

## 常用环境变量（全部可选）

| 变量 | 默认值 | 说明 |
|---|---|---|
| `AI_DJ_HOME` | 本目录 | 数据与记忆根目录 |
| `AI_DJ_MIDI_PORT` | `FLMCP Req` | 虚拟 MIDI 端口关键字 |
| `AI_DJ_PORT` | `8787` | 网页操作台端口 |
| `MIXXX_SETTINGS_DIR` | 自动探测 | Mixxx 配置与 `mixxxdb.sqlite` 目录 |
| `MIXXX_EXE` | 自动探测 | Mixxx 可执行文件路径 |
| `AI_DJ_COLLECTIVE_UPLOAD_URL` | 空（不上传） | 可选：中心聚合 HTTP 接收地址 |
