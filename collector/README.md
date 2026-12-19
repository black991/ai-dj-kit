# 3 分钟部署免费匿名接收器（Cloudflare Worker + D1）

1. 安装 Wrangler 并登录免费 Cloudflare 账号：
   ```bash
   npm install -g wrangler
   wrangler login
   ```
2. 创建 D1 数据库并建表：
   ```bash
   cd collector
   wrangler d1 create ai-dj-events
   # 把输出的 database_id 填进 wrangler.toml
   wrangler d1 execute ai-dj-events --remote --file=schema.sql
   ```
3. 设置只给 GitHub Actions 用的导出密钥并部署：
   ```bash
   wrangler secret put EXPORT_TOKEN
   wrangler deploy
   ```
4. 部署后会得到类似 `https://ai-dj-collector.<你的子域>.workers.dev` 的地址：
   - 客户端设置环境变量：`AI_DJ_COLLECTIVE_UPLOAD_URL=https://.../ingest`
   - GitHub 仓库 `Settings -> Secrets -> Actions` 添加：
     - `COLLECTIVE_EXPORT_URL` = `https://.../export`
     - `COLLECTIVE_EXPORT_TOKEN` = 第 3 步设置的密钥
