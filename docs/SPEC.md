# SPEC · 演艺巡演信息流精排与曲风打散开票倒计时重排规格契约

## 1. 7 子包有向无环图（DAG）

跨子包仅经 `contracts.py`、`service.py` 或 `__init__.py` 公开门面衔接：

1. 基础设施层：`core/tour_state_db.py`（SQLite WAL 事务存储）
2. 基础信号与策略层：`show_signal_builder`、`venue_quota_arbiter`、`fan_fatigue_tracker`
3. 精排与时效层：`ticket_cvr_scorer` -> `onsale_urgency_curve`
4. 约束重排与审计层：`genre_window_mixer` -> `tour_rank_chronicle`

## 2. 核心数学与不变量规范

- **Batch Invariance（批不变性）**：特征归一化严格采用配置固化的 `ReferenceSignalStats`，且填充槽位标记 `is_valid=False`，确保 `batch=1` 单条打分与混合长度填充批推理最大绝对误差 `< 1e-9`。
- **稳定 Logistic 与温度校准**：$p_{\text{cal}} = \sigma(\text{logit} / T)$ 采用分段 `exp` 保护避免 `±500` 溢出；当样本特征到分布质心欧氏距离超过 `ood_distance_threshold` 时置 `is_ood=True` 且校准置信度归零。
- **汉密尔顿最大余额配额**：设总槽位 $S$ 与层级权重 $w_i$，先取 $\lfloor S \cdot w_i / \sum w \rfloor$，余下槽位按小数部分降序分配，严格保证 $\sum_i q_i = S$。
- **开票倒计时有界提权**：$\Delta t = t_{\text{onsale}} - t_{\text{req}} \ge 0$ 时乘子为 $1 + (B_{\max}-1)\exp(-\min(700, \Delta t/\tau))$，在极端时间差下永不溢出。
- **滑动窗曲风打散**：任意长度为 $W$ 的连续展示窗口内，同一曲风场次不超过 `max_genre_in_window`；同一艺人全场不超过 `max_artist_per_feed`。
- **IPS 曝光纠偏**：位置检验概率 $p(\text{pos}) = \max(\text{floor}, \text{pos}^{-\eta})$，对低位曝光高转化场次按截断逆倾向权重放大恢复。

## 3. 乐观锁与异常原因码

| 原因码 | 触发条件 | 处置动作 |
|---|---|---|
| `OOD_REJECTED` | 场次特征偏离分布质心超出阈值 | 校准概率清零并在终排前置剔除 |
| `EMPTY_POSITIVE_CLASS` | 离线校准评测集正样本数为 0 | PR-AUC 安全返回 `0.0`，不发生除零 |
| `STALE_QUOTA_VERSION` | 配额提交 `expected_version` 过期 | WAL 事务回滚并返回 HTTP 409 |
| `STALE_FATIGUE_EPOCH` | 曝光写入 `expected_epoch` 过期 | WAL 事务回滚，拒绝覆盖新曝光窗 |
| `MASKED_PAD` | 混合批处理中的无效填充槽位 | 各层透传掩码并在终排阶段剔除 |
