# 系统设计文档 · 演艺巡演信息流精排与曲风打散时效重排（`concert_tour_rank`）

## 1. 系统定位与架构概览

- 领域：AI/ML - 搜索与推荐
- 核心机制：面向乐迷演艺巡演推荐场景，构建「批不变场次信号构建 + 温度缩放 CVR 校准与 OOD 拒识 + 汉密尔顿场馆配额仲裁 + 曝光疲劳 IPS 纠偏 + 开票倒计时优先提权 + 滑动窗曲风打散 + 排序编年史守恒审计」7 子包纯标准库工程。
- 使用者与场景：演艺票务平台在多场馆、多曲风巡演信息流中兼顾购票转化、临开票提权、乐迷疲劳控制与场馆配额守恒。
- **业务对象与输出**：对象：乐迷演出推荐候选场次与曲风滑动窗及余票开票倒计时；结果：兼顾购票转化、曲风打散与临开票提权的终排场次单
- **运行与存储基线**：零第三方运行时依赖；持久化采用本地 SQLite WAL 事务与原子 JSON 快照写入，支持只读目录挂载下自动回退临时运行目录。

## 2. 子系统职责与模块边界

各功能子系统采用物理子包隔离，仅通过公开契约（`contracts.py` / `service.py` / `__init__.py`）交互，模块依赖保持严格有向无环图（DAG）。

| 子系统 | 核心职责 | 调用入口 | 关键源码 | 对应测试 |
| --- | --- | --- | --- | --- |
| 场次信号构建器 | 构造批不变的巡演场次特征向量与填充掩码 | `concert_tour_rank.show_signal_builder` | `src/concert_tour_rank/show_signal_builder/signal_features.py` `src/concert_tour_rank/show_signal_builder/contracts.py` `src/concert_tour_rank/show_signal_builder/service.py` | `tests/test_show_signal_builder.py` |
| 购票 CVR 校准器 | 执行温度缩放 pCVR 打分、OOD 拒识与 ECE 评测 | `POST /api/cvr/score` | `src/concert_tour_rank/ticket_cvr_scorer/cvr_calibration.py` `src/concert_tour_rank/ticket_cvr_scorer/contracts.py` `src/concert_tour_rank/ticket_cvr_scorer/service.py` | `tests/test_ticket_cvr_scorer.py` |
| 开票倒计时曲线 | 计算有界开票提权乘子并仲裁售罄/延期冲突 | `concert_tour_rank.onsale_urgency_curve` | `src/concert_tour_rank/onsale_urgency_curve/urgency_reranker.py` `src/concert_tour_rank/onsale_urgency_curve/contracts.py` `src/concert_tour_rank/onsale_urgency_curve/service.py` | `tests/test_onsale_urgency_curve.py` |
| 曲风滑动窗打散 | 在场馆层级配额下执行滑动窗曲风与艺人打散 | `POST /api/tour/rank` | `src/concert_tour_rank/genre_window_mixer/window_diversifier.py` `src/concert_tour_rank/genre_window_mixer/contracts.py` `src/concert_tour_rank/genre_window_mixer/service.py` | `tests/test_genre_window_mixer.py` |
| 跨页信息流分页 | 同一会话内交付跨页稳定信息流，游标去重、页缝曲风窗、累计档位对齐与版本变更整套重算 | `POST /api/tour/feed-page`、`GET /api/feed-sessions/{session_id}` | `src/concert_tour_rank/feed_pagination/seamer.py` `src/concert_tour_rank/feed_pagination/cumulative_quota.py` `src/concert_tour_rank/feed_pagination/service.py` | `tests/test_feed_pagination.py` |
| 场馆配额仲裁器 | 用汉密尔顿最大余额法分配并乐观锁持久化配额 | `POST /api/quotas/commit` | `src/concert_tour_rank/venue_quota_arbiter/quota_allocator.py` `src/concert_tour_rank/venue_quota_arbiter/contracts.py` `src/concert_tour_rank/venue_quota_arbiter/service.py` | `tests/test_venue_quota_arbiter.py` |
| 乐迷疲劳追踪器 | 持久化曝光历史并计算时间衰减疲劳与 IPS 纠偏 | `POST /api/fatigue/exposures` | `src/concert_tour_rank/fan_fatigue_tracker/fatigue_ledger.py` `src/concert_tour_rank/fan_fatigue_tracker/contracts.py` `src/concert_tour_rank/fan_fatigue_tracker/service.py` | `tests/test_fan_fatigue_tracker.py` |
| 排序编年史审计 | 核验配额守恒、曲风窗约束与 OOD 零泄漏并落盘 | `GET /api/chronicles` | `src/concert_tour_rank/tour_rank_chronicle/chronicle_verifier.py` `src/concert_tour_rank/tour_rank_chronicle/contracts.py` `src/concert_tour_rank/tour_rank_chronicle/service.py` | `tests/test_tour_rank_chronicle.py` |

## 3. 边界条件与可靠性设计

下表汇总系统在数值计算、时间窗口、并发版本、数据隔离及状态同步等关键边界上的工程保护策略：

| 边界场景 | 异常风险与背景 | 工程实现方案 | 代码位置 | 验证测试 |
| --- | --- | --- | --- | --- |
| 规则优先级冲突仲裁 | 售罄抑制、倒计时提权、余票告警同时命中同一场次；直觉处理易导致：按条件书写顺序覆盖，打乱规则顺序结果变化 | 按显式优先级降序排列并保留全部命中规则轨迹 | `src/concert_tour_rank/onsale_urgency_curve/urgency_reranker.py:38` | `tests/test_onsale_urgency_curve.py::TestOnsaleUrgencyCurve::test_rule_permutation_invariance_under_multiple_hits` |
| 离散配额舍入守恒分配 | 非整除权重下分配素数个信息流展位（如 7 或 11 个）；直觉处理易导致：各自四舍五入后总槽位多出或缺少 1 个 | 汉密尔顿最大余额法分配并做总额守恒核验 | `src/concert_tour_rank/venue_quota_arbiter/quota_allocator.py:9` | `tests/test_venue_quota_arbiter.py::TestVenueQuotaArbiter::test_hamilton_largest_remainder_exact_conservation_for_prime_and_fractional_weights` |
| 并发更新乐观锁冲突拦截 | 运营人员并发提交旧配额版本或过期乐迷曝光世代；直觉处理易导致：后到的陈旧请求直接覆盖新配置 | SQLite WAL 事务内校检 `expected_version` / `expected_epoch` | `src/concert_tour_rank/core/tour_state_db.py:139` | `tests/test_venue_quota_arbiter.py::TestVenueQuotaArbiter::test_optimistic_lock_rejects_stale_quota_version_commit` |
| 极端得分数值溢出稳定性 | CVR Logit 达 `±500` 或开票倒计时差达 `10^9` 秒；直觉处理易导致：`exp(x)` 上溢 `OverflowError` 或返回 `inf` | 分段稳定 `sigmoid` 与有界指数衰减函数 | `src/concert_tour_rank/ticket_cvr_scorer/cvr_calibration.py:11` | `tests/test_ticket_cvr_scorer.py::TestTicketCVRScorer::test_extreme_logits_sigmoid_never_overflows` |
| 空集与零正样本安全评测 | 验证集全为未购票负样本或空数据集；直觉处理易导致：PR-AUC 出现 `tp / 0` 除零崩溃 | 显式返回 `EMPTY_POSITIVE_CLASS` 状态且 `pr_auc=0.0` | `src/concert_tour_rank/ticket_cvr_scorer/cvr_calibration.py:39` | `tests/test_ticket_cvr_scorer.py::TestTicketCVRScorer::test_all_negative_and_empty_eval_sets_guarded` |
| 置信度校准与分布外拒识 | 异常特征场次（如人气 999）获极高未校准置信度；直觉处理易导致：盲目放行分布外高置信错推 | 温度缩放降低 ECE，并按欧氏质心距离触发 `OOD_REJECTED` | `src/concert_tour_rank/ticket_cvr_scorer/cvr_calibration.py:23` | `tests/test_ticket_cvr_scorer.py::TestTicketCVRScorer::test_ood_extreme_show_triggers_rejection_instead_of_blind_confidence` |
| 多路异构分数融合与位置纠偏 | 低位曝光（pos=8）高购票场次被首位高点击场次压制；直觉处理易导致：仅按原始点击排序导致长尾优质演出被埋没 | 位置检验倾向 `pos^(-eta)` 截断 IPS 纠偏并计算 SNIPS | `src/concert_tour_rank/fan_fatigue_tracker/fatigue_ledger.py:11` | `tests/test_fan_fatigue_tracker.py::TestFanFatigueTracker::test_ips_gives_higher_debiased_boost_to_lower_position_purchase` |
| 单条与拼批推理结果一致性 (`batch=1` 单请求与混长短填充批处理输出不等) | 跨样本统计或填充槽位干扰有效场次得分与重排 | 静态参考统计量 + `is_valid` 掩码隔离每条会话 | `src/concert_tour_rank/show_signal_builder/signal_features.py:37` | `tests/test_show_signal_builder.py::TestShowSignalBuilder::test_batch_one_vs_mixed_length_padded_batch_invariance` |

## 4. 核心不变式与一致性约束

- 配额守恒：`sum(allocated_slots.values()) == total_slots`，且当各场馆层级供给充足时，终排各层级场次数精确匹配配额。
- 跨页稳定：同一会话内 `delivered_show_ids` 不重复；页缝合并流满足 `max_genre_in_window`；每页档位配额等于全局汉密尔顿基准增量，累计档位不越过基准（供不应求缺口可抵扣超额）。
- 版本重算：`quota_version` / 候选池指纹变化即丢弃游标与累计台账，从第 0 页重放，不复用半页结果。
- 批不变性：`batch=1` 单独打分与带 `MASKED_PAD` 的混长批次推理在特征、pCVR 与终排序列上保持一致。
- 置信安全：任意触发 `OOD_REJECTED` 的场次在 `genre_window_mixer` 前置过滤并在 `tour_rank_chronicle` 核验零泄漏。

## 5. 运行边界与非目标范围

- 当前版本基于纯 CPU 标准库运行，不包含实时票务库存分布式锁扣减与多节点在线特征流消费。
