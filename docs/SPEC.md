# silo_hopper_index 接口与数据契约规范

## 1. 数据摄入与空值哨兵契约
- **增量操作码**：`INSERT`、`UPSERT`、`REVOKE`。
- **空值哨兵集合**：`""`、`"-"`、`"--"`、`"N/A"`、`"NA"`、`"NULL"`、`"NONE"`、`"NAN"`、`"未知"`、`"待定"`、`"缺测"`、`"暂无"`。命中哨兵的 `moisture_pct` 与 `dew_margin_c` 保留为 `None` 并记录 `missing_fields`，不作为 `0.0` 参与干燥度评估。
- **标号别名规范化**：通过并查集将 `"P.O 42.5"`、`"普硅42.5"`、`"42.5普通硅酸盐"` 等等价表达归一为标准代码 `"PO42.5"`，确保输入合并顺序变化不改变规范结果。

## 2. 防潮分级与半开窗口约定
- **防潮等级**：
  - `DRY_SEAL`：`moisture_pct <= dry_seal_max_pct` 且 `dew_margin_c >= min_dew_margin_c + 2.0`
  - `GUARD_A`：`moisture_pct <= guard_a_max_pct` 且 `dew_margin_c >= min_dew_margin_c`
  - `HUMID_WARN`：`moisture_pct <= humid_warn_max_pct` 且 `dew_margin_c >= min_dew_margin_c`
  - `REJECT_WET`：`dew_margin_c < min_dew_margin_c` 或 `moisture_pct > humid_warn_max_pct`
  - `SENSOR_UNKNOWN`：含水率或露点差值为 `None`
- **半开装车窗 `[start, end)`**：`start` 与 `end` 为整型分钟偏移，必须满足 `end > start`。两区间 `[a_start, a_end)` 与 `[b_start, b_end)` 重叠当且仅当 `max(a_start, b_start) < min(a_end, b_end)`。

## 3. 多路 RRF 融合与评分数值容限
- **RRF 公式**：$\text{score}(d) = \sum_{p \in \{\text{lex}, \text{vec}, \text{ips}\}} \frac{w_p}{k + \text{rank}_p(d)}$，默认 $k = 60$。
- **IPS 位置纠偏**：$\text{ips\_weight}(r) = \frac{1}{\max(p_{\min}, 1 / (1 + 0.35 (r - 1)))}$。
- **Welford 标准化与误差容限**：单趟计算 `mean` 与 `M2`，方差 `var = max(0.0, M2 / max(n - 1, 1))`，标准差 `std = sqrt(var + eps)`（默认 `eps = 1e-8`）。单条推理与动态填充批推理输出误差严格满足 $|y_{\text{single}} - y_{\text{batch}}| < 10^{-9}$。
- **OOD 拒识门限**：若 $\frac{1}{d}\sum_{i=1}^d z_i^2 > \text{ood\_energy\_threshold}$ 或出现负物理量/负露点差值，输出 `is_ood_rejected = true` 且 `calibrated_prob = 0.0`。

## 4. 退化状态码与错误码
- `ERR_MISSING_KEY` / `ERR_INVALID_OP` / `ERR_INVALID_WINDOW` / `ERR_CONFLICTING_DELTA` / `ERR_MALFORMED_METRIC`
- `EXCLUDED_CLOG_ARCH` / `EXCLUDED_CAKING_BLOCK` / `EXCLUDED_BAGHOUSE_FAULT` / `EXCLUDED_WINDOW_CONFLICT` / `EXCLUDED_WET_MOISTURE`
- `ERR_OOD_VEHICLE_TELEMETRY` / `ERR_OOD_DEW_CONDENSATION_RISK` / `ERR_STALE_EPOCH_VERSION`
- `STALE_CONFIG_HASH` / `EMPTY_CANDIDATE_POOL` / `EVAL_EMPTY_POOL` / `EVAL_NO_POSITIVES` / `EVAL_EMPTY_BOTH`

## 5. 含水探头失联调度契约（不填默认值）
- **失联定义**：`moisture_pct` 或 `dew_margin_c` 任一为 `None`（含全部空值哨兵）即判 `SENSOR_UNKNOWN`，二者名称进入 `missing_fields`，评分与检索全链路保留 `None`，禁止以 `0.5/4.0` 等默认值替代。
- **剩余读数评估**：失联料斗仅基于仍可信的 `discharge_tph`、`baghouse_dp_kpa`、`silo_head_m` 计算部分特征 OOD 能量（缺失特征不参与 z-score，分母为实际观测特征数），结合除尘差压余量与料位判定可安排性。
- **风险等级（检索回执必含）**：
  - `RISK_LOW`：失联但剩余读数贴近 Welford 基线、差压余量充足、料位正常，可安排。
  - `RISK_MEDIUM`：剩余读数 OOD 能量超过中档门限但未触发硬门，或低料位导致结块滞留时间不可观测。
  - `RISK_HIGH`：触发任一硬门（分布外或差压余量不足），不可安排。
  - `RISK_NONE`：探头在线料斗的默认等级。
- **两阶段检索（先剔除、再取名额）**：先执行硬门——`EXCLUDED_OOD_REMAINING_READINGS`（剩余读数分布外）与 `EXCLUDED_BAGHOUSE_HEADROOM`（`baghouse_dp_block_kpa - baghouse_dp_kpa < min_baghouse_headroom_kpa`），再对存活候选执行 RRF 排序并按 `top_k` 取推荐名额；回执 `pre_quota_candidate_count` 为硬门后、名额前的候选数，`risk_summary` 给出各风险档计数与 `worst_risk_level`。
- **早强订单标号约束**：早强标记（标号 `R` 后缀或含「早强」词元）独立于基础标号保留为 `is_early_strength`，不被并查集别名归一吞掉。`early_strength_required=true` 的订单只能命中 `is_early_strength=true` 的料斗，否则记 `EXCLUDED_EARLY_STRENGTH_MISMATCH`；普通订单不做此限制。
- **重启幂等与冲突隔离**：已接收 `event_id` 与内容摘要持久化于 SQLite `delta_event_journal`。重启后同编号重试，内容一致则幂等跳过；内容不同则隔离为 `ERR_CONFLICTING_DELTA` 且 `INSERT OR IGNORE` 保证已接收读数绝不被覆盖。
- **部分特征评分**：`LoadCandidateSample` 的 `moisture_pct`/`dew_margin_c` 为 `Optional[float]`；评分卡输出 `sensor_offline` 与 `missing_features`，OOD 能量仅按观测特征计算，全部特征缺失时返回 `ERR_OOD_NO_OBSERVABLE_FEATURES`。
