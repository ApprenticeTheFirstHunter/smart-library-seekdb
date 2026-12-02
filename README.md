# 智能图书馆管理系统（SmartLib × SeekDB）

> 数据库系统实验 · 数智系统综合应用实验（题目一）
> 仓库：<https://github.com/ApprenticeTheFirstHunter/smart-library-seekdb>

数据库系统课程「数智系统综合应用实验」作品：以关系数据库为核心完成图书、读者、借还业务，
并用 **SeekDB 的向量列 + HNSW 索引 + IK 全文索引** 实现「用一句话找书」的混合语义检索。

- 选题：题目一《基于 SeekDB 的智能图书馆管理系统》
- 技术栈：SeekDB 1.4.0（MySQL 协议） · Python 3.12 · FastAPI · PyMySQL · bge-small-zh-v1.5（ONNX 本地推理）
- 形态：B/S Web 应用，服务端渲染，双角色（管理员 / 读者）

## 功能与评分点对照

| 要求 | 实现位置 |
| --- | --- |
| ≥3 张有关联的业务表 | 9 张表：reader / category / author / book / book_author / book_vector / loan / search_log / audit_log |
| 增删改查 | 图书管理（`/admin/books`）、读者自助借还（`/loans`） |
| 多表 JOIN | 图书列表带分类与作者聚合；借阅列表 JOIN 图书与读者 |
| 聚合统计 | `/admin/stats`：馆藏、在借、逾期、罚金、热门图书、分类分布 |
| 索引设计 | HNSW 向量索引、IK 全文索引、复合查询索引（见 `docs/02-数据库设计.md`） |
| 事务一致性 | 借书/还书/挂失全部在单事务内完成，行级锁防并发超借 |
| 用户与权限 | Session 登录；管理员与读者操作/数据隔离，服务端校验 |
| 异常处理 | 库存不足、重复借阅、超限、逾期、重复归还、冻结账号、越权等 10+ 场景 |
| SeekDB 智能功能 | 语义找书（向量 0.65 + 关键词 0.35 加权融合），结果关联馆藏状态 |

## 目录结构

```
smart-library/
├── app/                     # FastAPI 应用
│   ├── main.py              # 路由（Web 层）
│   ├── config.py            # 环境变量配置
│   ├── db.py                # 连接与事务上下文
│   ├── embedding.py         # 中文向量化（bge-small-zh-v1.5）
│   ├── security.py          # 密码哈希、会话与角色校验
│   ├── services/            # 业务服务层（book / loan / search）
│   ├── templates/           # Jinja2 页面
│   └── static/style.css
├── sql/
│   ├── 01-schema.sql        # 建表、约束、索引
│   ├── 02-seed.sql          # 27 本书 / 9 个账号 / 11 条借阅的测试数据
│   └── 03-queries.sql       # 演示与答辩用查询（JOIN、聚合、混合检索）
├── scripts/
│   ├── init_db.py           # 一键建库 + 导数据 + 生成向量 + 一致性校验
│   ├── reindex_vectors.py   # 全量重建向量
│   ├── check_vector_index.py# 精确检索 vs 近似检索的执行计划对比
│   └── lab0_demo.py         # 实验 0 全流程（自检/建表/CRUD/向量检索/真实模型）
├── tests/run_tests.py       # 16 项业务/事务/检索测试
└── docs/                    # 需求分析、数据库设计、技术方案、实验报告
```

## 快速开始

### 1. 准备 SeekDB

**方式 A：Linux / WSL（推荐，服务器模式）**

```bash
sudo apt install -y libaio1
curl -fsSL https://obbusiness-private.oss-cn-shanghai.aliyuncs.com/download-center/opensource/seekdb/seekdb_install.sh | sudo bash
sudo systemctl start seekdb
```

容器内无 systemd 时，手动启动：

```bash
sudo nohup bash /usr/libexec/seekdb/scripts/seekdb_systemd_start > /tmp/seekdb.log 2>&1 &
```

**方式 B：Docker（Windows/macOS 最省事）**

```bash
docker run -d -p 2881:2881 --name seekdb oceanbase/seekdb
```

**方式 C：嵌入式（仅 Linux/macOS，无需服务端）**

```bash
pip install pyseekdb   # 自带嵌入式 seekdb，可参考 docs/03-技术方案.md 的降级说明
```

### 2. 安装依赖并初始化

```bash
python3 -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp config.example.env .env       # 按需修改 SEEKDB_HOST/PORT/USER/PASSWORD
python3 scripts/init_db.py       # 建表 + 测试数据 + 向量（首次约 30 秒）
```

### 3. 启动

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

浏览器打开 <http://127.0.0.1:8000>，测试账号：

| 账号 | 密码 | 角色 | 说明 |
| --- | --- | --- | --- |
| `admin` | `123456` | 管理员 | 图书/借阅管理、统计看板 |
| `reader001` | `123456` | 读者 | 有 1 本在借 |
| `reader002` | `123456` | 读者 | 有 2 本在借（含热门《三体》） |
| `reader004` | `123456` | 读者 | 存在逾期记录（演示逾期拦截） |
| `reader005` | `123456` | 读者 | 逾期 + 续借场景 |
| `reader007` | `123456` | 读者 | 账号已冻结（演示状态校验） |

### 4. 测试

```bash
python3 tests/run_tests.py       # 覆盖借还、权限、并发、事务回滚、向量同步、排序
python3 scripts/init_db.py       # 测试会改数据，重跑前重置
```

### 5. 实验 0 复跑

```bash
python3 scripts/lab0_demo.py     # 一条命令跑完 实验0 六个步骤，输出即报告中的数据
```

脚本会在 `lab0_demo` 演示库里建表、写入、检索并打印执行计划，结束时自动清理，不影响 `smartlib`。
步骤 5 用真实的 bge-small-zh-v1.5 做中文语义检索，需要能联网下载模型（首次约 100 MB）。

## 文件索引

| 文件 | 内容 |
| --- | --- |
| `docs/01-需求分析.md` | 角色、业务流程、15 类异常 |
| `docs/02-数据库设计.md` | ER 图、关系模式、约束、索引、事务 |
| `docs/03-技术方案.md` | 架构、混合检索算法、性能实测、踩坑记录 |
| `docs/05-阶段性实验报告.docx` | 中期检查报告（完整版） |
| `docs/05-阶段性实验报告-提交版.md` | 提交框用 1000 字版本 |

## 演示脚本（现场验收 3 分钟版）

1. 用 `reader001` 登录 → `/books` 浏览，按分类/可借筛选。
2. 打开 `/search`，输入「推荐有关人工智能与未来社会的科幻小说」，勾选分类「科幻文学」，
   命中《神经漫游者》《三体》《沙丘》，每条显示匹配度与可借状态。
3. 借一本可借图书 → 回到 `/loans` 看到记录；再次借同一本 → 提示“不能重复借阅”。
4. 用 `reader004`（有逾期）借书 → 提示“存在逾期未还”；归还逾期书 → 显示罚金 2.40 元。
5. 切到 `admin` → `/admin/stats` 查看聚合统计与检索日志；`/admin/books` 新增一本书，
   保存后立刻在 `/search` 中搜到（向量已同步）。
6. 尝试删除一本仍有在借的书 → 提示不能删除；删除无在借的书 → 成功且向量一并清理。

## 已知环境约束

- SeekDB 1.4.0 的 `ENUM` 列与字符串字面量做 `=`/`IN` 比较会报 `1210 Invalid argument`，
  因此状态字段统一使用 `VARCHAR + CHECK`（语义等价，行为稳定）。
- 带向量索引子表的级联删除会报 `4016 Internal error`，删除图书时改为显式按依赖顺序清理。
- Windows 下 pyseekdb 只支持服务器模式，推荐 Docker Desktop 跑 SeekDB 容器。

详见 `docs/03-技术方案.md`。
