> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# silo_hopper_index · 散装水泥港口筒仓料斗装车档期增量索引与堵仓撤单回滚

面向港口散货调度员的散装水泥筒仓料斗装车档期增量索引引擎。基于 Python 3.11 纯标准库构建，提供增量摄入、含水防潮倒排分段、堵仓撤单墓碑校验、多路 RRF + IPS 纠偏检索、Welford 批不变性装车评分、SQLite WAL 世代切换与回滚，以及原子 JSON 凭证导出能力。

## 目录结构

- `src/silo_hopper_index/hopper_delta_intake/`：料斗装车档期增量流解析、并查集标号别名归一、空值哨兵与幂等去重
- `src/silo_hopper_index/moisture_slot_idx/`：水泥标号 / 露点防潮等级 / 放灰流速倒排增量索引段构建
- `src/silo_hopper_index/clog_abort_revoker/`：堵仓结块与除尘器故障撤单墓碑及半开装车窗口 `[start, end)` 校验
- `src/silo_hopper_index/spout_berth_search/`：倒排词项、装车效率向量与 IPS 位置纠偏三路 RRF 融合检索
- `src/silo_hopper_index/silo_load_scorer/`：Welford 在线稳健标准化、批不变性评分与异常车辆 OOD 拒识
- `src/silo_hopper_index/hopper_epoch_vault/`：料斗世代指针切换与回滚、SQLite WAL `BEGIN IMMEDIATE` 乐观锁与 `config_hash` 传播失效
- `src/silo_hopper_index/silo_index_ledger/`：发布 / 撤单 / 回滚凭证台账与 `os.replace` 原子 JSON 导出
- `src/silo_hopper_index/hopper_quality_eval/`：Recall@K / MRR / NDCG@K 离线评测探针
- `src/silo_hopper_index/sensor_outage_guard/`：含水探头失联风险分级、剩余读数部分特征 OOD 与除尘差压余量硬门
- `src/silo_hopper_index/wal_engine.py`、`pipeline.py`、`rest_server.py`、`cli.py`：WAL 存储引擎、流程编排、HTTP API 与 CLI 入口

## 快速运行

```bash
# 运行全部单元测试（零第三方依赖）
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v

# 运行正常业务流程演示
PYTHONPATH=src python3 -m silo_hopper_index.cli demo

# 运行脏数据、堵仓自动回滚与配置失效演示
PYTHONPATH=src python3 -m silo_hopper_index.cli degraded

# 启动 HTTP 服务（默认 0.0.0.0:8000，Docker Compose 映射 19408:8000）
PYTHONPATH=src python3 -m silo_hopper_index.cli serve --host 0.0.0.0 --port 8000
```

## HTTP 接口清单

- `GET /healthz`：服务健康检查与 WAL 世代状态
- `GET /routes`：查询已注册路由清单
- `GET /api/epochs`：查看当前世代指针与历史世代记录
- `POST /api/intake`：摄入装车档期增量事件并提交新世代
- `POST /api/clogs`：登记堵仓结块 / 除尘故障撤单事件
- `POST /api/epochs/commit`：携带 `expected_version` 乐观锁提交世代
- `POST /api/epochs/rollback`：回滚至上一健康世代视图
- `POST /api/search`：执行多路 RRF 召回与装车适配评分（两阶段：先剔除分布外/差压余量不足/早强不符料斗，再按名额推荐；回执含 `risk_summary` 与每命中项 `risk_level`、`sensor_offline`、`missing_fields`）
- `POST /api/eval`：执行 Recall@K / MRR / NDCG@K 离线评测
- `POST /api/ledger/export`：原子导出台账凭证 JSON 文件

## 含水探头失联调度

探头失联（含水率或露点差值为空值哨兵）时系统**不再填默认值打分**，而是：

1. 摄入层把缺失字段保留为 `None` 并记录 `missing_fields`，早强标记（`R` 后缀/「早强」）独立于基础标号保留。
2. `sensor_outage_guard` 仅用剩余读数（放灰流速、除尘差压、料位）计算部分特征 OOD 能量与差压余量，给出 `RISK_LOW / RISK_MEDIUM / RISK_HIGH`。
3. 检索先做硬门剔除：`EXCLUDED_OOD_REMAINING_READINGS`（分布外）、`EXCLUDED_BAGHOUSE_HEADROOM`（差压余量不足）、`EXCLUDED_EARLY_STRENGTH_MISMATCH`（早强订单遇普通料斗），存活候选再走 RRF 排序取 `top_k`。
4. 评分卡透传 `sensor_offline` 与 `missing_features`，仅对真实存在的特征算 z-score。
5. 已接收 `event_id` 与摘要持久化于 `delta_event_journal`；重启后同编号同内容幂等跳过，同编号异内容隔离为 `ERR_CONFLICTING_DELTA`，绝不覆盖已接收读数。

失联场景样例见 `sample_data/sensor_outage_scenario.json`，对应测试 `tests/test_sensor_outage_guard.py`、`tests/test_outage_retrieval_integration.py`、`tests/test_early_strength_gating.py`、`tests/test_partial_feature_scoring.py`、`tests/test_restart_safe_journal.py`。
