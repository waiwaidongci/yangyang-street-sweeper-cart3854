# 街扫刷盘更换窗口

云坂街巷清扫站的刷盘备件岗的纯后端工作流。窄巷刷盘的耗损随铺装、接触压力和湿沙比例变化，沿用统一里程窗口使高磨损线路更常错过车库预留，刷毛提前替换也浪费备件。向车库交接剩余刷盘寿命、预留停车窗口和高代价线路的证据。

## 本机启动

```bash
cp .env.example .env
docker compose up -d --build --wait
curl --fail http://127.0.0.1:18278/healthz
curl --fail http://127.0.0.1:18278/api/workflow
```

直接访问 API 使用端口 19278，通过网关使用 18278，PostgreSQL 映射至 17778。所有对外端口绑定到回环地址。`/openapi.json` 提供请求与响应结构。Redis、PostgreSQL、API、后台作业和 Nginx 网关各自带健康检查。

首次启动会按 `SEED_DEMO=true` 准备 `sweeper-brush-tickets-08.csv` 的合成观测及三种角色。可在容器里执行 `docker compose exec -T backend python -m scripts.seed_demo` 重跑装载。密码 `Local-street-2026!` 仅供本地演示。非演示部署应设置独立的 `JWT_SECRET` 和 `POSTGRES_PASSWORD`，禁用 `SEED_DEMO`，并按部署环境配置 TLS。手工清理使用 `docker compose down`。只有明确要清除本地数据时才加 `-v`。

| 用户 | 角色权限 |
|---|---|
| analyst | 导入观测、提交计算、浏览并下载已发布产物 |
| reviewer | 审核门槛、记录最终结论、读取审计、下载已发布产物 |
| reader | 查看观测、运行摘要和已发布产物 |

## 按班次交接

1. 分析员在 08:30 从 `POST /api/auth/login` 获得令牌。
2. 值班员通过 `GET /api/brush-wear-shifts` 定位 `sweeper-brush-tickets-08.csv`。自有批次通过 `POST /api/brush-wear-shifts` 以名称和 JSON 行导入。
3. 通过 `POST /api/runs` 提交 `dataset_id` 及可选 `parameters`。重复请求复用 `Idempotency-Key`。
4. 运行从 `queued` 进入 `running`，最终保存 `succeeded` 或 `failed`。使用 `GET /api/runs/{id}` 获取结果。该结果的 `handoff.review_ids` 列出待复核项。
5. 审核员检查 代价敏感回归树 指标 `weighted_holdout_mae`。门槛为 ≤ 65，低质量输出只能拒绝。
6. 审核员向 `PUT /api/runs/{id}/review` 写入 `approve` 或 `reject` 及说明。
7. 下游从 `GET /api/runs/{id}/release` 取带输入 SHA-256 的发布清单，并从同前缀的 `release.csv` 获取观测级或特征级交付。

登录请求样例

```bash
curl --fail http://127.0.0.1:18278/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"analyst","password":"Local-street-2026!"}'
```

后续请求需提供 `Authorization: Bearer <access_token>`。读接口使用 `limit`、`offset` 分页。数据名称在同一工程内唯一，重复上传相同内容返回同一批次 ID。

## 业务发布接口

审批通过后，`GET /api/runs/{id}/release/brush-change-list` 发布街扫刷盘更换窗口的交接结果，主字段为 `replacement_window_km`。
参数 `mode=all|routine|review` 用于筛选，`limit` 和 `offset` 用于分页。
按 `reserve_bay` 返回分组数量和复核数，可把 `group_totals` 中的键传给 `group` 取得组内分页。
响应包含原始观测批次 SHA-256，便于下游追踪。

## 观测与算法

每行均需提供批次内唯一的 `id`。范围、参数默认值和错误由 `/api/workflow` 与 API 共同约束。

| 字段 | 输入范围 |
|---|---|
| `grit_pct` | 0–100 |
| `contact_kpa` | 0–80 |
| `cobbled_pct` | 0–100 |
| `remaining_km` | 0–900 |
| `service_cost` | 1–8 |
| `observed` | 0–1 |
| `period` | 可选，1–48 字符 |
| `gear` | 可选，0 或 1 |

调优字段为 `tree_depth`。可查阅 `backend/src/domain/algorithm.py` 中的拟合、指标和导出字段。`fixture.py` 固定模拟数据随机种子，作业保存输入哈希及算法参数。演示数据用于验证代码和交接流程，门槛为该模拟团队的验收设置。

## 砂率档位与领单

砂率表按两档读数：同一真实砂率在一档读作 `r`，在另一档读作 `100 - r`。换档后若某时段（`period`）没记清用的是哪一档，就把该时段的 `gear` 留空。每段按同一档还原砂率，所有时段的档位组合都要重训，并用同一批留样（共享划分的 holdout）验收。

- 若批次不含缺档时段，作业为单模型，输出与既有流程完全一致。
- 含缺档时段时，作业为 `ensemble`：报告里的 `ensemble.models` 列出每个档位组合，`metrics` 取各模型的最差值作为复核门槛依据。
- 某辆车能否领换盘单：所有仍可能的模型都过原门槛（`weighted_holdout_mae ≤ 65`），且对该车是否要备车位的判断一致。满足时窗口取各模型中最短的 `replacement_window_km`，否则挂起。

审批通过后通过账本接口操作：

- `GET /api/runs/{id}/ledger` 查看当前各车是 `claimed`、`claimable` 还是 `held`，以及每次领单的 `basis_models`。
- `POST /api/runs/{id}/calibrations`（reviewer）登记晚到的校表记录，字段 `period`、`gear`。它按所涉时段排除错档组合，未领单按剩下的模型重判。
- `POST /api/runs/{id}/claims`（analyst）执行领单。校表回执和领单并发时按账本入账先后定；已领单按原依据回读，后续校表不会改变它。

账本写入按运行加咨询锁，入账顺序即并发裁决顺序。领单在被接受时冻结其窗口与备车位判断。

## 源码

- `backend/src/domain/` 定义观测、算法、复核门槛和样本。
- `backend/src/routes/`、`schemas/`、`services/`、`models/` 分别处理 HTTP、数据结构、业务和查询。
- `backend/src/worker.py` 执行后台任务。PostgreSQL 保存队列和领取租约，Redis 加速唤醒并执行请求配额。
- `backend/migrations/` 保存数据库约束。角色、作业状态及审核枚举同时见 `backend/src/enums.py`。

本地开发可在宿主机运行 Python 3.11。安装 `backend/requirements.txt` 并设置 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET` 后，在 `backend/` 执行 `uvicorn src.app:app` 及 `python -m src.worker`。也可以直接通过 Compose 验证完整工作流。

License: MIT
