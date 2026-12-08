| 首次准备 | 需要做什么 |
|---|---|
| 安装运行环境 | 安装 `micromamba` 并加入 `PATH`，安装 Node.js 22.12 或更高版本。启动脚本会自动创建项目要求的 Python 3.15.2 环境并安装后端依赖。 |
| 安装前端依赖 | 在仓库根目录执行一次 `npm ci --prefix frontend`。当前脚本启动前端时直接执行 `npm run dev`。 |
| 准备数据库和 Redis | 启动可连接的 MySQL 和 Redis，先在 MySQL 创建空库 `ai_test_platform`。当前初始化代码会先连接目标库，再执行建表，因此首次部署要先有库。 |
| 配置本机参数 | 将根目录的 `.env.example` 复制为 `backend/.env`，填写这台机器自己的数据库连接、`SECRET_KEY` 和 `ADMIN_PASSWORD`。再加一行 **`AUTO_OPEN_BROWSER=1`**，启动后就会自动打开浏览器。 |
