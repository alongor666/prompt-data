# Prompt Data

轻量、零外部依赖的结构化指令工作台：为 `dev-retro-assets` 五大业务路由提供结构化使用场景导览、轻量内联变量槽位、一键复制与按真实复制次数实时排序的高频榜单，同时支持网页内新增/编辑自定义指令与 JSON 备份恢复。

详细需求、API 契约与 `frontend-design` UI/UX 设计规格见 [docs/REQUIREMENTS.md](docs/REQUIREMENTS.md)。

## 核心特性

- **双区防跳动排序**：上区「高频常用榜」按复制次数实时降序置顶（支持展开完整排行）；下区五大路由固定顺序呈现，点击复制不会跳动移位。
- **轻量内联变量槽位**：零输入即可直接一键复制（自动保留 `<项目名>` 等占位符）；填入顶部快捷变量条或点击指令块内令牌即时高亮替换。
- **全站轻量单口令门锁**：PBKDF2-HMAC-SHA256 加盐口令校验 + `HttpOnly` HMAC 签名 Cookie（30 天免输）+ 按 IP 防爆破限流。
- **零外部依赖栈**：后端仅使用 Python 3 标准库（`http.server` + `sqlite3` WAL 模式），前端为原生 HTML/CSS/ES Module，天然兼容 `/` 与 `/prompt-data/` 任意子路径挂载。

## 本地开发运行

```bash
# 方式 1：本地免口令快速体验（仅允许绑定 127.0.0.1）
PROMPT_DATA_DEV_NO_AUTH=1 python3 backend/server.py

# 方式 2：带口令完整模式
python3 scripts/hash_passcode.py
# 将生成的 PROMPT_DATA_PASSCODE_HASH 与 PROMPT_DATA_SESSION_SECRET 写入环境变量后启动：
python3 backend/server.py
```

访问 `http://127.0.0.1:4319/`。

## 自动化测试与公开仓脱敏检查

```bash
python3 -m unittest discover -s tests -v
python3 scripts/check_sanitization.py
```

## VPS 生产部署（`systemd` + Nginx 子路径）

1. 将仓库克隆至 `/srv/prompt-data/app`，创建数据目录 `/var/lib/prompt-data` 与配置目录 `/etc/prompt-data`。
2. 运行 `python3 /srv/prompt-data/app/scripts/hash_passcode.py` 生成口令哈希与会话密钥，参考 `deploy/prompt-data.env.example` 写入 `/etc/prompt-data/prompt-data.env`（设置权限 `chmod 600`）。
3. 复制 `deploy/prompt-data.service.example` 至 `/etc/systemd/system/prompt-data.service`，执行 `systemctl daemon-reload && systemctl enable --now prompt-data`。
4. 参考 `deploy/nginx-subpath.inc.example` 挂载 `/prompt-data/` 反代片段，执行 `nginx -t && systemctl reload nginx`。
