# SUBMISSION：素材检索与结果导出

组合筛选（关键词 / 集合 / 包含标签 / 排除标签 / 素材类型）、按创建时间排序与分页、导出全部匹配结果为 CSV。命令和标识符保持原样，数字均来自实际运行。

## 1. 交付信息

| 项 | 值 |
| --- | --- |
| Fork | https://github.com/cccniuniu-hue/AI-Engineer-Quiz （上游 Qiyin-Tech/AI-Engineer-Quiz） |
| 分支 | `feature/quiz-filter-sort-export` |
| 基线 SHA（上游 `main`，收到题目时的版本） | `3aa137ccde6f981981582f6f71b81448c72a9dab` |
| 实现完成 SHA（含 D13 修复，在两个文档提交之前） | `4cb9ae0756c8e1bea28ea25a834dff084806ae66` |
| 最终 commit SHA | 最后一个文档提交之后的分支 HEAD。文档不能引用自己的 SHA，请用 `git rev-parse origin/feature/quiz-filter-sort-export` 或 GitHub 分支页获取；推送后的交付消息里会给出同一个值 |
| 访问方式 | 公开仓库，无需凭据：`git clone https://github.com/cccniuniu-hue/AI-Engineer-Quiz.git && cd AI-Engineer-Quiz && git checkout feature/quiz-filter-sort-export` |
| 提交历史 | 未 squash，保留上游全部历史（基线 `3aa137c` 及之前的提交未改动）。实现提交 13 个 + 文档提交（`git log --oneline 3aa137c..HEAD`，共 15 个提交：13 个实现 + 2 个文档提交，下方只列出 13 个实现提交） |

```
4cb9ae0 fix(web): 修复 api() 仅传 json 时未默认使用 POST 的问题
222ff0b feat(web): 新增前端 CSV 导出按钮与失败提示
13624c6 fix(web): 详情抽屉增删标签后自动刷新素材列表
6e34d5b feat(web): 增加过期响应保护与加载/空态/错误态展示
3ad9a07 feat(web): 新增筛选条、生效条件芯片与分页导航
ed767d2 test(edit): 补充编辑标题/描述/标签/集合后查询与导出一致的测试
74ed439 fix(tags): 支持移除含斜杠的标签并统一标签名规范化
b8036af feat(export): 新增全量匹配结果的 CSV 导出接口
e590c90 feat(search): 支持包含/排除标签、稳定排序、分页校验与查询索引
06ba8c9 fix(search): 统一 build_where 查询构造并修复标签/集合筛选等缺陷
835d13a test(search): 复现标签、集合、标点及分页等既有缺陷
c47fa47 feat(data): 新增确定性测试场景数据生成器与 seed-quiz 命令
5ebd10a chore(test): 添加测试数据库隔离夹具并在 CI 安装 dev 依赖
```

## 2. 运行

需要 Python 3.10+。README 的 `uv` 流程与普通 `venv` 流程如下。

| 方式 | 是否实际执行 | 命令 |
| --- | --- | --- |
| `venv` | **已执行并验证** | `python3.12 -m venv .venv && .venv/bin/python -m pip install -e '.[dev]'` |
| `uv` | **未执行**（本机没有 `uv`），仅照搬 README | `uv venv --python 3.12 && uv pip install -e '.[dev]'`，之后命令前加 `uv run --no-sync` |

```bash
export KEEPSTACK_AI_ENABLED=false KEEPSTACK_OCR_ENABLED=false
.venv/bin/python -m keepstack seed-quiz        # 生成确定性数据，见第 3 节
.venv/bin/python -m keepstack                  # http://localhost:8000，账号 admin / admin
.venv/bin/python -m pytest -q                  # 自动化测试
```

`KEEPSTACK_DATA_DIR` 指定数据目录（默认 `data/`，已被 `.gitignore` 忽略）；`KEEPSTACK_HOST` / `KEEPSTACK_PORT` 指定监听地址。

## 3. 测试数据与业务场景

| 命令 | 作用 |
| --- | --- |
| `python -m keepstack seed-quiz` | 写入 50 个场景素材（48 active）。写入的数据库非空时退出码 1，不做任何修改 |
| `python -m keepstack seed-quiz --reset` | 只清空 `KEEPSTACK_DATA_DIR` 下数据库的素材、标签、集合表后重建 |
| `python -m keepstack seed-quiz --reset --bulk 5000 --seed 42` | 另加 5000 条噪声素材。`--seed` 默认 42，同一 seed 生成相同的 `uuid`、`created_at` 和标签；所有 `created_at` 由固定基准 `2026-01-01T00:00:00+00:00` 推出，不读当前时间 |

不带 `--reset` 重复执行时的输出（stderr）：

```
seed-quiz: <KEEPSTACK_DATA_DIR>/keepstack.db already has 50 assets; re-run with --reset to clear assets, tags and collections and rebuild.
```

参数错误（如 `--bogus`）退出码 2，并打印 `usage: python -m keepstack seed-quiz [--bulk N] [--seed S] [--reset]`。

**业务场景**：在集合 `Campaign 2026` 中搜索 `harbor`，包含标签 `approved`、`campaign`，排除标签 `internal`，按创建时间排序并导出。`seed-quiz` 结束时会打印下表（`--bulk` 的素材使用不同的词、标签、集合，不影响这些数字）：

| 条件 | 期望匹配数 |
| --- | ---: |
| 三步全部叠加 | **5**（3 image + 2 document） |
| 再加 `media_type=image` | 3 |
| 再加 `media_type=document` | 2 |
| 每页 2 条 / 每页 3 条 | 3 页（2, 2, 1） / 2 页（3, 2） |
| CSV 导出 | 5 行数据 + 表头 |

5 个结果里有 3 个 `created_at` 相同（`2026-01-01T00:50:00+00:00`），用于验证稳定排序。

**用 curl 复现**（另开终端启动服务；`PORT` 取你的服务端口）：

```bash
PORT=8000
BASE=http://127.0.0.1:$PORT
TOKEN=$(curl -s -X POST $BASE/api/auth/login -H 'Content-Type: application/json' \
  -d '{"username":"admin","password":"admin"}' | python3 -c "import sys,json;print(json.load(sys.stdin)['token'])")
CID=$(curl -s $BASE/api/collections -H "Authorization: Bearer $TOKEN" \
  | python3 -c "import sys,json;print([c['id'] for c in json.load(sys.stdin)['collections'] if c['name']=='Campaign 2026'][0])")
Q="q=harbor&collection_id=$CID&tag=approved&tag=campaign&exclude_tag=internal"
curl -s "$BASE/api/assets?$Q&sort=newest&limit=2&offset=0" -H "Authorization: Bearer $TOKEN"   # total 5, 2 items
curl -s "$BASE/api/assets?$Q&sort=newest&limit=2&offset=2" -H "Authorization: Bearer $TOKEN"   # total 5, 2 items
curl -s "$BASE/api/assets?$Q&sort=newest&limit=2&offset=4" -H "Authorization: Bearer $TOKEN"   # total 5, 1 item
curl -s "$BASE/api/assets?$Q&media_type=image"    -H "Authorization: Bearer $TOKEN"            # total 3
curl -s "$BASE/api/assets?$Q&media_type=document" -H "Authorization: Bearer $TOKEN"            # total 2
curl -s "$BASE/api/assets/export.csv?$Q&sort=newest" -H "Authorization: Bearer $TOKEN" -o business.csv   # 表头 + 5 行
```

## 4. 验证与实测结果

### 4.1 环境

macOS（Apple M1，8 核，16 GiB），Python **3.12.16**，SQLite 3.54.1，fastapi 0.165.2，pydantic 2.14.4，starlette 1.10.0，httpx 0.29.0，pytest 9.2.0，Pillow 13.0.0。本机没有 tesseract 和本地视觉模型，没有 `uv`，没有 Python 3.10。Python 3.10.22 与带 tesseract 的环境见 4.5 的 GitHub Actions CI 结果。

### 4.2 自动化测试

`.venv/bin/python -m pytest -q`：

| | passed | skipped | failed | xfailed |
| --- | ---: | ---: | ---: | ---: |
| 基线（`tests/test_core.py`，上游） | 22 | 2 | 0 | 0 |
| 现在（全部） | **1657** | **2** | 0 | 0 |

现在共收集 1659 个用例，耗时 51.93 s，3 条 deprecation 警告（FastAPI `on_event`、Starlette `httpx`）。2 个 skipped 与基线相同（无本地视觉模型 `test_core.py:322`、无 tesseract `test_core.py:348`），CI 安装了 tesseract，OCR 用例在 CI 中真实运行并通过（见 4.5）。新增用例 1635 个：

| 文件 | 用例数 | 覆盖 |
| --- | ---: | --- |
| `tests/test_core.py` | 24 | 上游原有（22 passed + 2 skipped） |
| `tests/test_isolation.py` | 5 | 隔离夹具不泄漏配置 |
| `tests/test_seed_quiz.py` | 15 | 数据生成器：计数、确定性、`--reset`、CLI |
| `tests/test_build_where.py` | 656 | `build_where` 占位符与参数对齐、参数安全（含随机种子参数化） |
| `tests/test_search_filters.py` | 164 | 组合筛选、空集规则、特殊字符、D1 / D2 / D5 |
| `tests/test_search_paging.py` | 125 | 排序、相同 `created_at`、分页、非法参数、超大 offset、索引、D3 / D4 / D12 |
| `tests/test_search_oracle.py` | 8 | `find_page` 与纯 Python 参考实现 `tests/oracle.py` 对比（随机筛选组合） |
| `tests/test_export_csv.py` | 627 | 导出与列表一致、CSV 往返（中文、逗号、引号、换行）、零结果、鉴权、5000 条规模 |
| `tests/test_edit_reflects.py` | 35 | 改标题 / 描述 / 标签 / 集合 / 删除后查询与导出反映修改、D6 |

随机化比较用 `random.Random(seed)` 加参数化，没有引入 `hypothesis`。

### 4.3 5000 条规模

数据：50 个场景素材 + 5000 条 bulk（`--seed 42`），共 5050 个素材，4827 个 active。**测量时机器有其他负载**（load average 约 4.3–4.7），数字仅供参考，测试里没有设时间阈值。

进程内调用（`pytest tests/test_export_csv.py -s -q`，三次结果相同到 0.1 ms，导出一栏取三次的范围）：

| 测量 | 耗时 | 字节 |
| --- | ---: | ---: |
| 列表：`q=neon` + 集合 `Bulk Pool 1` + `tag=bulk-t05` + `exclude_tag=bulk-t01`，`limit=60`（total 61，返回 60 行） | 3.3 ms | 19074（`json.dumps`，不含 `facets` / `mode`） |
| 同条件导出（61 行） | 1.7 ms | 9918 |
| 无筛选全量导出（4827 行） | 27.0–28.1 ms | 737366（720 KiB） |

`export_rows` 对 5、61、4827 行的结果都只执行 1 条顶层 SQL（标签在同一条查询里取回，没有逐行查询）。

HTTP 补充测量（uvicorn 本机回环，`curl` 的 `time_total`，每项三次）：

| 请求 | 耗时 | 字节 |
| --- | --- | ---: |
| `GET /api/assets` 同上筛选，`limit=60` | 12.7 / 11.0 / 10.9 ms | 18160 |
| `GET /api/assets/export.csv` 同上筛选（61 行） | 3.4 / 3.1 / 3.1 ms | 9918 |
| `GET /api/assets?limit=60`（无筛选） | 8.6 / 8.7 / 10.5 ms | 18150 |
| `GET /api/assets?limit=200`（无筛选） | 13.2 / 12.9 / 12.3 ms | 58699 |
| `GET /api/assets/export.csv`（无筛选，4827 行） | 34.9 / 30.8 / 30.6 ms | 737366 |

HTTP 列表字节比进程内少，是因为 FastAPI 输出紧凑 JSON；导出字节完全相同。

### 4.4 业务场景实测（HTTP，50 个素材，加 5000 条 bulk 后重测，结果相同）

| 请求（均带 `Q`） | total | items |
| --- | ---: | --- |
| `sort=newest&limit=2&offset=0` | 5 | 2：Harbor answer new、Harbor answer tie 3 |
| `sort=newest&limit=2&offset=2` | 5 | 2：Harbor answer tie 2、Harbor answer tie 1 |
| `sort=newest&limit=2&offset=4` | 5 | 1：Harbor answer old |
| `sort=newest&limit=2&offset=6` | 5 | 0 |
| `sort=newest&limit=3`，`offset=0` / `offset=3` | 5 / 5 | 3 / 2 |
| `media_type=image` / `media_type=document` | 3 / 2 | 3 / 2 |
| `export.csv` | n/a | 表头 + 5 行，727 字节 |

其他观察：`sort=oldest` 与 `sort=newest` 完全反序；三条 `created_at` 相同的记录按 `id` 倒序稳定出现。无 token 时列表与导出均 401；`limit=0`、`limit=201`、`offset=-1`、`sort=bogus` 均 422；`offset=99999999999999999999` 返回 200 空页；`media_type=bogus` 返回 200、total 0。逐步放宽条件的 total：仅 `q` 为 23，加集合 12，加包含标签 6，再加排除标签 5。

导出响应头：`Content-Type: text/csv; charset=utf-8`、`Content-Disposition: attachment; filename="assets-<UTC 时间>.csv"`、`Cache-Control: no-store`。5 行导出内容：

```
uuid,title,description,filename,media_type,tags,created_at
c241330b-01a9-471f-9e8a-774bcf36d58b,Harbor answer new,Waterfront scene,h07.jpg,image,approved|campaign,2026-01-01T01:23:20+00:00
47378190-96da-4dac-b2ff-5d2a386ecbe0,Harbor answer tie 3,Waterfront scene,h06.pdf,document,approved|campaign,2026-01-01T00:50:00+00:00
6b65a6a4-8b81-48f6-b38a-088ca65ed389,Harbor answer tie 2,Waterfront scene,h05.jpg,image,approved|campaign,2026-01-01T00:50:00+00:00
b74d0fb1-32e7-4629-8fad-c1a606cb0fb3,Harbor answer tie 1,Waterfront scene,h04.jpg,image,approved|campaign,2026-01-01T00:50:00+00:00
9a1de644-815e-46d1-bb8f-aa1837f8a88b,Harbor answer old,Waterfront scene,h03.pdf,document,approved|campaign,2026-01-01T00:16:40+00:00
```

### 4.5 GitHub Actions CI 实测与未覆盖项

下表是在 Fork 内部 PR 上触发的 GitHub Actions 对提交 `83ba1c8` 的实测结果。该提交是第一个文档提交，相对最后一个实现提交 `4cb9ae0` 只多了 `SUBMISSION.md`，代码相同；本次文档提交同样只改 `SUBMISSION.md`。两个任务一次性通过。

| 任务 | Python | 系统 | tesseract | 结果 | 耗时 |
| --- | --- | --- | --- | --- | --- |
| `CI / test (3.10)` | 3.10.22 | ubuntu-latest | 已安装 tesseract-ocr | 1658 passed, 1 skipped, 4 warnings | 64.56 s |
| `CI / test (3.12)` | 3.12.16 | ubuntu-latest | 已安装 tesseract-ocr | 1658 passed, 1 skipped, 3 warnings | 64.41 s |

结论：Python 3.10 与 3.12 在 ubuntu-latest 上全部通过，真实 tesseract OCR 用例（`test_core.py:348`）在两个版本下都已执行并通过。仅剩的 1 个 skipped 是本地 CLIP 视觉模型用例（`test_core.py:322`），因为没有安装模型，与本改动无关，属于范围外。

数字对照：本机 1657 passed / 2 skipped，CI 1658 passed / 1 skipped，差异就是 OCR 用例（本机无 tesseract 所以 skipped，CI 中通过）。

CI 配置的改动只有一行：依赖安装改为 `python -m pip install -e '.[dev]'`（原来缺 `httpx`）；触发条件、`ubuntu-latest`、Python 3.10 / 3.12 矩阵、tesseract 安装步骤均未变。

仍未覆盖的项：

| 项 | 说明 |
| --- | --- |
| 前端 | 无自动化测试；第 11 节手工清单已由提交者在真实浏览器里执行，12 项全部通过 |
| 本地 CLIP 视觉模型 | 本机与 CI 均未安装，对应 1 个用例 skipped（范围外） |

## 5. 功能与接口说明

### 5.1 `GET /api/assets` 与 `GET /api/assets/export.csv` 的筛选参数

两个端点共用同一个依赖 `asset_filter`，参数含义相同。需要登录（`Authorization: Bearer <token>`）。

| 参数 | 说明 |
| --- | --- |
| `q` | 关键词，≤ 256 字符；沿用原 FTS 的字段与分词（非字母数字切词、前缀匹配、词间 AND）。纯空白 = 不限制；只有标点（如 `!!!`）= 空结果 |
| `collection_id` | 单个集合；只匹配直接成员；不存在的 id 返回 200 空结果 |
| `tag` | 包含标签，**重复参数**（`tag=a&tag=b`），素材须包含全部；最多 20 个，超过 422 |
| `exclude_tag` | 排除标签，重复参数，含任意一个即排除；最多 20 个，超过 422 |
| `media_type` | 素材类型；首尾空白被去除，纯空白视为未设置 |
| `sort` | `newest`（默认）、`oldest`、`name`、`largest`。所有排序追加 `a.id` 同向，是全序 |
| `mode` | `keyword`（默认）或 `semantic`。`semantic` 带标签 / 集合筛选返回 400；导出时 `semantic` 返回 400 |

标签比较前先 `strip().lower()`，与写入一致；重复标签去重；同一标签既包含又排除返回空结果（200，`total=0`）。结果固定只含 `active` 素材。

仅列表端点：`limit` 1–200（默认 60），`offset` ≥ 0 且**不设上限**。响应新增 `limit`、`offset` 回显（keyword 与 semantic 都有）。非法 `limit` / `offset` / `sort` / `mode` 返回 422。

`status` 不再是列表的公开参数（D5），传了会被忽略。

### 5.2 `GET /api/assets/export.csv`

| 项 | 说明 |
| --- | --- |
| 范围 | 全部匹配素材，筛选与排序与列表一致；`limit` / `offset` 被忽略，不报错 |
| 额外参数 | `bom`（默认 `false`）：为真（如 `bom=1`、`bom=true`）时输出以 UTF-8 BOM（`EF BB BF`）开头，方便 Excel 识别中文。页面下载使用 `bom=1` |
| 编码与格式 | UTF-8，RFC 4180，行尾 `\r\n`，仅在需要时加引号；零条结果仍输出表头 |
| 列（顺序） | `uuid`, `title`, `description`, `filename`, `media_type`, `tags`, `created_at` |
| `tags` | 标签名小写、按名称排序，用 **`\|`** 连接，如 `approved\|campaign` |
| `created_at` | 数据库原值（ISO 8601，带 `+00:00`） |
| `CSV_FORMULA_GUARD` | `keepstack/export.py` 中的模块常量，**默认 `False`**：导出字段与数据库原文逐字一致。改为 `True` 后，以 `=` `+` `-` `@`、制表符或回车开头的单元格前置一个 `'`，电子表格不会把它当公式，但这些单元格不再与原值逐字相等。默认关闭的原因和风险见第 6、9 节 |
| 路由顺序 | `export.csv` 声明在 `/api/assets/{uuid}` 之前，并有回归测试，避免被 `{uuid}` 捕获 |

### 5.3 其他变化

| 项 | 说明 |
| --- | --- |
| 新索引 | `idx_asset_tags_tag` ON `asset_tags (tag_id, asset_id)`，`idx_assets_status_created` ON `assets (status, created_at, id)`；`CREATE INDEX IF NOT EXISTS`，对已有库幂等 |
| `DELETE /api/assets/{uuid}/tags/{name}` | 路由改为 `{name:path}`，名称先 `strip().lower()`（D6） |
| 前端 | 筛选条、生效条件芯片（可单个移除、可"清除全部"）、匹配总数与页码、上一页 / 下一页、页大小（12 / 24 / 48 / 96，默认 24）、CSV 导出按钮（失败有提示）、卡片显示创建时间；语义搜索入口已隐藏 |

## 6. 主要取舍

| 做法 | 理由 | 代价 |
| --- | --- | --- |
| 单一 `build_where(AssetFilter)`，列表、计数、导出共用 | 列表与导出的一致性由结构保证；占位符与参数在同一处同步追加，D1 类错位不会再出现 | 重写了 `search.py` 的查询部分 |
| `IN` / `EXISTS` 子查询，不用 `JOIN` | 不放大行数，不需要 `DISTINCT`，`COUNT(*)` 与 `items` 天然一致 | 复杂条件下 SQL 稍长 |
| 内存整体生成 CSV，非流式 | 出错时能返回正确的错误状态码而不是截断的 200；5050 条素材约 720 KiB、27 ms | 内存随匹配数线性增长，没有上限保护 |
| `limit` / `offset`，不用游标 | 沿用现有 API，页码可直接跳转，改动小 | 极大 `offset` 下 `OFFSET` 线性变慢；数据在翻页期间变化时可能重复 / 遗漏（题目只要求数据不变时一致） |
| 不引入 JS 测试框架 | 前端是零构建（见 `docs/decisions/ADR-0003`），工具链成本大于收益 | 前端行为靠手工清单验证，没有回归保护；逻辑集中在 `buildParams`（构造请求）和 `refresh`（加载列表）两处，便于人工核对 |
| 保留 `name` / `largest` 排序 | 不删除既有功能 | 测试需要参数化覆盖这两个键 |
| 排序优先于相关度（有关键词时也按所选 `sort`） | README 要求有关键词时遵守所选排序（D3） | 关键词搜索不再按 bm25 相关度排序 |
| CSV 公式防护默认关闭 | 导出可作数据交换文件，逐字还原数据库原值 | 用 Excel / Numbers 直接打开含不可信标题或描述的导出文件，有公式被执行的风险；一行常量即可开启，测试覆盖开启与关闭两种行为 |
| `offset` 不设上限，`find_page` 先 `COUNT`，`offset >= total` 直接返回空页（D12） | ≥ 2^63 的整数绑定到 SQLite 会 `OverflowError` → 500；设上限会把合法的"超出末页"请求变成 422；`total` 本来就要查 | 每次请求总是多一条 `COUNT` |
| `tag` / `exclude_tag` 数量在 `asset_filter` 里手工校验 | 不依赖 FastAPI 对 `list[str]` 使用 `Query(max_length=)` 的语义（随版本可能变化）；同时限制 SQL 变量个数 | 数量按请求中出现的个数计（去重前） |
| 侧栏统计保持全库统计，改标注为"全库统计，不随筛选变化" | README 允许统计数字不联动，只要不被误认为当前匹配数；匹配总数只出现在结果标题 | 数字与当前结果不对应 |

## 7. 新增组件的收益与成本

| 组件 | 收益 | 成本 |
| --- | --- | --- |
| `keepstack/export.py`（62 行） | CSV 规则（列顺序、`\|` 分隔、公式防护开关、BOM）集中在一处，可单独测试 | 多一个模块 |
| `keepstack/seed_quiz.py`（446 行）与 `seed-quiz` CLI | 业务场景与 5000 条规模数据可一条命令确定性复现，测试与手工验证共用同一份数据 | 一份与生产逻辑无关的代码需要维护 |
| `tests/conftest.py`（123 行） | 隔离数据库夹具，只含 fixture，不设全局环境变量、不在模块级导入 `keepstack`，不改变 `test_core.py` 的行为 | 夹具要保证还原配置（有 `test_isolation.py` 守护） |
| `tests/oracle.py`（124 行） | 用独立的纯 Python 实现交叉验证 SQL 结果 | 测试代码量；词表需避开 porter 词干变化，比对范围见 `tests/test_search_oracle.py` |

**未新增任何第三方依赖。** `git diff 3aa137c -- pyproject.toml requirements.txt` 为空；`httpx`、`pytest` 原本就在 `dev` extra 中，只是 CI 改为安装 `.[dev]`。没有 `package.json`、锁文件或 Node 工具链文件。

## 8. 缺陷清单

编号来自开发前对上游代码的探测。"复现用例"为回归测试。

### 8.1 已修复

| # | 现象 | 根因 | 修复提交 | 复现用例 |
| --- | --- | --- | --- | --- |
| D1 | 按 `tag`、`collection_id` 筛选（含与 `q` 组合）`total` 恒为 0 | `JOIN ... AND t.name = ?` 的占位符在 SQL 中先于 `WHERE`，参数列表却把 `WHERE` 参数放前面，参数错位 | `06ba8c9`（先以 `xfail(strict=True)` 复现于 `835d13a`） | `test_search_filters.py::test_d1_tag_and_collection_filters_match` |
| D2 | `q=!!!`、`q="` 返回 500（`fts5: syntax error`） | `_fts_query` 去掉标点后得到空串，仍传给 `MATCH` | `06ba8c9`（复现 `835d13a`） | `test_d2_query_without_searchable_terms_is_empty_not_500` |
| D3 | 有关键词时 `sort` 被忽略 | 有关键词时固定 `ORDER BY bm25(...)` | `06ba8c9`（复现 `835d13a`） | `test_search_paging.py::test_keyword_search_honours_sort` |
| D4 | `limit=-1` 返回全部，`limit=0`、`offset=-5` 被接受，`sort=bogus` 静默回退 | 缺少参数约束 | `e590c90`（复现 `835d13a`） | `test_invalid_paging_params_rejected` |
| D5 | `status=deleted` 能通过列表接口读到已删除素材 | `status` 是公开 query 参数 | `06ba8c9`（复现 `835d13a`） | `test_d5_status_deleted_does_not_expose_deleted_assets` |
| D6 | 含 `/` 的标签无法移除（`a%2Fb` 返回 405）；`remove_tag` 只 `lower()` 不 `strip()`，`%20Approved%20` 移除不掉 | 路径参数不是 `:path` 转换器；与 `add_tag` 的规范化不对称 | `74ed439` | `test_edit_reflects.py::test_remove_tag_containing_slash` 等 3 个 |
| D7 | 侧栏标签 / 类型的数字是全库统计，却与筛选状态并排显示，容易被当成匹配数 | `_facets` 不带筛选，界面没有标注 | `3ad9a07`（保留统计，加"全库统计，不随筛选变化"标注） | 无自动化测试，见手工清单 |
| D8 | 快速切换条件时旧响应可能覆盖新结果；列表失败时页面空白 | 前端没有请求竞态保护，也没有错误 / 空状态 | `3ad9a07`（`AbortController` + 序号）、`6e34d5b`（错误与空状态） | 无自动化测试，见手工清单 |
| D11 | 抽屉里添加 / 删除标签后列表不刷新，筛选视图仍显示旧结果 | `openAsset()` 的两个事件处理器没有调用刷新 | `13624c6` | 无自动化测试；来自代码阅读，修复时未在浏览器复现 |
| D12 | `offset ≥ 2^63`（如 `9223372036854775808`）返回 500 | `offset` 无上界，绑定到 SQLite 时 `OverflowError` | `06ba8c9`（复现 `835d13a`） | `test_search_paging.py::test_huge_offset_returns_empty_page` |
| D13 | **真实浏览器下**登录、抽屉加标签、创建分享、新建集合、新建用户全部失败 | 上游 `web/app.js::api()` 在只传 `json`、未传 `method` 时没有默认 `POST`，请求以 `GET` 发出且带 body，浏览器抛 `TypeError: Request with GET/HEAD method cannot have body`；登录处理器把它吞掉，显示成 `Invalid credentials` | `4cb9ae0` | 无。Python 测试用的 `TestClient` 不执行浏览器的这条规则，前端又没有自动化测试，所以测试发现不了；在真实浏览器的手工验证中发现 |

D13 修复后 `api()` 在给出 `json` 且无 `method` 时默认 `POST`，显式方法（如 `PATCH`）不变，不再把非标准的 `json` 字段传给 `fetch`。提交说明里用一个按浏览器规则抛错的 stub `fetch` 验证过。

### 8.2 仅记录，未修复

| # | 现象 | 说明 |
| --- | --- | --- |
| D9 | `PATCH /api/assets/{uuid}` 接受任意 `status`（如 `bogus`），素材会从所有列表中消失 | 与题目要求无关，未改 |
| D10 | 语义搜索（`mode=semantic`）忽略 `tag`、`collection_id` | 范围外。界面已隐藏语义搜索入口；API 在 `mode=semantic` 带标签 / 集合筛选时返回 400，避免筛选被悄悄忽略 |
| — | `_facets` 每次请求都重算 | 沿用上游，未改 |
| — | `GET /api/collections` 的 `asset_count` 把软删除成员也算进去（`Campaign 2026` 显示 22，active 为 20；`Archive` 显示 19） | 上游行为：查询是不带状态过滤的 `COUNT(*) FROM collection_assets`。本次未改，侧栏集合数字与按集合筛选的结果因此可能不一致 |

## 9. 限制与未完成项

| 限制 | 说明 |
| --- | --- |
| CSV 公式风险 | 默认 `CSV_FORMULA_GUARD = False`。用 Excel / Numbers 直接打开含不可信标题或描述的导出文件，以 `=` `+` `-` `@` 开头的单元格可能被当作公式。把常量改为 `True` 可防护，代价是这些单元格与数据库原值不再逐字相等 |
| `\|` 歧义 | 标签名本身含 `\|` 时，`tags` 列无法无歧义地拆回原标签 |
| `OFFSET` 线性变慢 | 页码很靠后时 SQLite 要跳过前面的行。未对深分页单独测量 |
| 导出内存线性 | 整体在内存生成，没有行数上限 |
| 前端无自动化测试 | 前端行为只有手工清单（第 11 节，已执行并全部通过）；D7、D8、D11、D13 的修复没有自动化回归保护 |
| 不展开子集合 | 集合筛选只匹配直接成员，不处理 `parent_id`，也不解释 `kind='smart'` 的 `query_json` |
| porter 词干沿用 | 关键词匹配的边界（词干、前缀）与上游一致，未改 |
| 侧栏统计为全库 | 侧栏标签 / 类型数字不随筛选变化，已标注 |
| 集合 `asset_count` 含已删除成员 | 见 8.2 |
| 范围外 | 列表与导出不支持日期筛选和 `status` 筛选；语义搜索不支持新筛选 |
| 本地 CLIP 视觉模型未安装 | Python 3.10 / 3.12 与真实 tesseract OCR 已通过 GitHub Actions CI 验证（见 4.5）；仅本地 CLIP 视觉模型未在本机与 CI 中安装（范围外） |

**未完成项：** 除上述限制外没有。手工验证清单（第 11 节）12 项已全部执行并通过。

## 10. 假设与 AI 工具使用

### 10.1 假设

"已确认"表示已由提交者确认；其余为按表中取值实施的默认假设。

| # | 状态 | 假设 |
| --- | --- | --- |
| A1 | 默认 | "沿用现有大小写处理" = 标签比较前 `strip().lower()`，与 `add_tag` 一致；筛选用的空标签被忽略 |
| A2 | **已确认** | 集合筛选只匹配直接成员，不展开子集合，不解释 `smart` 集合 |
| A3 | **已确认** | 不存在的 `collection_id` 返回 200 空结果，不返回 404 |
| A4 | **已确认** | 关键词非空白但没有可检索词项（如 `!!!`）→ 空结果；仅空白 → 不限制关键词 |
| A5 | 默认 | 关键词沿用 `_fts_query`：按非字母数字切词、前缀匹配、词间 AND；FTS 列与 porter 词干不变 |
| A6 | 默认 | 同一标签既包含又排除 → 200 + 空结果 |
| A7 | 默认 | 多个标签用重复 query 参数（`tag=a&tag=b`），不用逗号拼接（标签可含逗号）；`tag` 保持原名 |
| A8 | 默认 | 保留 4 个排序键（`newest` / `oldest` / `name` / `largest`），所有排序追加 `a.id` |
| A9 | 默认 | 沿用 `limit` / `offset`，响应回显两者；页大小选项 12 / 24 / 48 / 96，默认 24；`limit` 上限 200；`offset` 不设上限，`offset ≥ total` → 200 空 `items` + 真实 `total` |
| A10 | 默认 | 导出忽略 `limit` / `offset`（不报错），`mode=semantic` → 400 |
| A11 | 默认 | CSV：UTF-8，`\r\n` 行尾；API 默认无 BOM，页面下载用 `bom=1`；`tags` 列用 `\|` 连接并按名称排序 |
| A12 | **已确认**（已改为默认关闭） | CSV 公式防护是可选开关 `CSV_FORMULA_GUARD`，默认 `False`，导出与数据库原文逐字一致 |
| A13 | 默认 | 导出只要求已登录（`require_user`，任意角色），不新增权限 |
| A14 | 默认 | 导出在内存中整体生成后一次返回（非流式） |
| A15 | **已确认** | 前端不引入 JS 测试框架，用手工清单覆盖 |
| A16 | 默认 | `media_type` 与 `remove_tag` 的标签名都先去空白：`media_type` 取 `(media_type or "").strip() or None`；`remove_tag` 用 `strip().lower()` |

### 10.2 AI 工具使用

本实现使用了 AI 辅助：设计、需求、任务拆解和代码实现通过 Kiro 的规格驱动流程完成，部分任务由子代理执行。测试断言和关键语义（上表带"已确认"的假设、缺陷的处理方式、公式防护的默认值）由我确认；本文档的数字来自实际运行的命令输出；前端手工浏览器验证由我本人完成（D13 即在此过程中发现）。AI 辅助产出的内容不因此默认正确，所以用独立的参考实现 `tests/oracle.py` 与 SQL 交叉比对，并保留了先复现后修复的提交顺序。

## 11. 前端手工验证清单

前端没有自动化测试（A15），所以用下表在浏览器里逐项核对。验证由提交者本人在真实浏览器里完成，对象是 D13 修复之后的实现完成版本 `4cb9ae0`（第 1 节）。运行方式见第 2、3 节（先 `seed-quiz`，再启动服务，账号 `admin` / `admin`）。

| 序号 | 验证项 | 操作要点 | 期望 | 结果 |
| ---: | --- | --- | --- | --- |
| 1 | 业务场景：5 条匹配与导出 5 行 | 登录后进入 Library。「集合」选 `Campaign 2026`；顶栏搜索框输入 `harbor`；「包含标签」输入 `approved` 回车、`campaign` 回车；「排除标签」输入 `internal` 回车；「排序」选「最新」。点「导出 CSV（N）」下载文件 | 结果标题下显示「共 5 条匹配」；按钮为「导出 CSV（5）」；下载的 CSV 有表头加 5 行数据 | 通过 |
| 2 | 改条件回到第 1 页 | 在无筛选的列表点「下一页」到第 2 页；分别改「排序」、「每页」、「类型」，或增删一个标签 / 关键词，每次改完都先回到第 2 页再改下一个 | 每次修改后页码显示回到「第 1 / N 页」 | 通过 |
| 3 | 节流下快速切换（Property 13） | DevTools Network 选 Slow 3G。在几秒内连续切换「类型」、「排序」、点侧栏标签、增删包含标签 | 等请求全部结束后，列表、「生效条件」芯片和匹配总数与最后一次的条件一致，没有被较早的响应覆盖 | 通过 |
| 4 | 列表失败与导出失败 | 先加载出列表，停掉后端，点「导出 CSV（N）」；再改一个条件触发列表加载；恢复后端后点「重试」。另用过期 token 重复列表加载与导出 | 后端停止时：导出弹出以「导出失败：」开头的提示且不下载；列表区显示失败信息和「重试」按钮（不是空白页），条件与页码保持不变；恢复后点「重试」列表恢复。过期 token 时：列表显示「登录已过期，请重新登录」，导出直接退回登录页 | 通过 |
| 5 | 表格软件打开 CSV | 用表格软件打开第 1 项下载的 CSV | 中文标题正常显示，不乱码，表头与 5 行数据分列正确 | 通过 |
| 6 | 窄窗口筛选条 | 把浏览器窗口宽度缩到 880 px 以下（样式断点），操作筛选条的各个控件 | 集合、包含 / 排除标签、类型、排序、每页、「清除全部」都可见、可操作（不要求精细响应式） | 通过 |
| 7 | 卡片时间与排序 | 在「排序」的「最新」与「最早」之间切换，对照卡片上的创建时间；用 `harbor` 的 5 个结果查看并列时间的卡片 | 卡片显示到秒的 UTC 创建时间；顺序与时间一致，「最早」与「最新」互为反序；`2026-01-01T00:50:00` 的三张卡片相邻且时间相同 | 通过 |
| 8 | 250 ms 内「清除全部」 | 在顶栏搜索框输入关键词，250 ms 内点「清除全部」；再重复一次，改为点关键词芯片 | 搜索框被清空；稍后列表不会被旧关键词重新筛选（没有延迟到来的旧关键词请求） | 通过 |
| 9 | 侧栏标签切换 | 点侧栏 Top tags 中的一个标签，再点一次；再在「包含标签」输入框加入一个侧栏前 18 个之内的标签 | 第一次点击：标签进入「包含」并高亮；再点一次：移除并取消高亮；输入框加入的标签在侧栏同样高亮 | 通过 |
| 10 | 集合下拉刷新 | 进入 Collections 页，`New collection` 新建集合，切回 Library；选中一个集合，用另一个浏览器标签或 API 删除它，再切到 Collections 并回到 Library | 下拉里出现新集合；已被删除的集合从下拉消失，选中项回到「全部集合」 | 通过 |
| 11 | 抽屉增删标签后刷新（D11） | 在「包含 `approved`」的视图点一张卡片打开抽屉，不关闭抽屉，点其 `approved` 标签的 ×；再用「+ add tag」加回 `approved`。在末页只剩一条时重复 | 删除后列表立即少一条、匹配数减 1；加回后列表恢复；末页只剩一条时页码自动回到有效范围 | 通过 |
| 12 | 连点导出 | 在有结果的列表上快速连续点击「导出 CSV（N）」两次，观察按钮和下载 | 只发出 1 次导出请求、只产生一次下载；导出进行中按钮置灰禁用；成功、失败、401 之后按钮都恢复 | 通过（Slow 3G 限速下验证：快速连点导出仅发 1 次请求，期间按钮置灰禁用，完成后恢复） |

失败项：无；未完成项：无
