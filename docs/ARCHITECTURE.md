# 架构与核心设计 · concert_tour_rank · 演艺巡演信息流精排与曲风打散开票倒计时重排

- **运行栈**：Python 3.11 标准库（CLI + HTTP JSON API + SQLite WAL）
- **核心机制**：面向乐迷演艺巡演推荐场景，构建「批不变场次信号构建 + 温度缩放 CVR 校准与 OOD 拒识 + 汉密尔顿场馆配额仲裁 + 曝光疲劳 IPS 纠偏 + 开票倒计时优先提权 + 滑动窗曲风打散 + 排序编年史守恒审计」7 子包纯标准库工程。
- **业务场景**：演艺票务平台在多场馆、多曲风巡演信息流中兼顾购票转化、临开票提权、乐迷疲劳控制与场馆配额守恒。

## 子系统与模块边界

| 子系统 | 核心职责 | 核心源码 | 单元测试 |
| --- | --- | --- | --- |
| `场次信号构建器` | 构造批不变的巡演场次特征向量与填充掩码；`concert_tour_rank.show_signal_builder` | `src/concert_tour_rank/show_signal_builder/signal_features.py` `src/concert_tour_rank/show_signal_builder/contracts.py` `src/concert_tour_rank/show_signal_builder/service.py` | `tests/test_show_signal_builder.py` |
| `购票 CVR 校准器` | 执行温度缩放 pCVR 打分、OOD 拒识与 ECE 评测 | `src/concert_tour_rank/ticket_cvr_scorer/cvr_calibration.py` `src/concert_tour_rank/ticket_cvr_scorer/contracts.py` `src/concert_tour_rank/ticket_cvr_scorer/service.py` | `tests/test_ticket_cvr_scorer.py` |
| `开票倒计时曲线` | 计算有界开票提权乘子并仲裁售罄/延期冲突；`concert_tour_rank.onsale_urgency_curve` | `src/concert_tour_rank/onsale_urgency_curve/urgency_reranker.py` `src/concert_tour_rank/onsale_urgency_curve/contracts.py` `src/concert_tour_rank/onsale_urgency_curve/service.py` | `tests/test_onsale_urgency_curve.py` |
| `曲风滑动窗打散` | 在场馆层级配额下执行滑动窗曲风与艺人打散；`concert_tour_rank.genre_window_mixer` | `src/concert_tour_rank/genre_window_mixer/window_diversifier.py` `src/concert_tour_rank/genre_window_mixer/contracts.py` `src/concert_tour_rank/genre_window_mixer/service.py` | `tests/test_genre_window_mixer.py` |
| `跨页信息流分页` | 同一会话跨页稳定信息流：会话游标去重、页缝曲风窗、累计档位对齐、配额版本变更整套重算；`concert_tour_rank.feed_pagination` | `src/concert_tour_rank/feed_pagination/seamer.py` `src/concert_tour_rank/feed_pagination/cumulative_quota.py` `src/concert_tour_rank/feed_pagination/service.py` | `tests/test_feed_pagination.py` |
| `场馆配额仲裁器` | 用汉密尔顿最大余额法分配并乐观锁持久化配额 | `src/concert_tour_rank/venue_quota_arbiter/quota_allocator.py` `src/concert_tour_rank/venue_quota_arbiter/contracts.py` `src/concert_tour_rank/venue_quota_arbiter/service.py` | `tests/test_venue_quota_arbiter.py` |
| `乐迷疲劳追踪器` | 持久化曝光历史并计算时间衰减疲劳与 IPS 纠偏 | `src/concert_tour_rank/fan_fatigue_tracker/fatigue_ledger.py` `src/concert_tour_rank/fan_fatigue_tracker/contracts.py` `src/concert_tour_rank/fan_fatigue_tracker/service.py` | `tests/test_fan_fatigue_tracker.py` |
| `排序编年史审计` | 核验配额守恒、曲风窗约束与 OOD 零泄漏并落盘 | `src/concert_tour_rank/tour_rank_chronicle/chronicle_verifier.py` `src/concert_tour_rank/tour_rank_chronicle/contracts.py` `src/concert_tour_rank/tour_rank_chronicle/service.py` | `tests/test_tour_rank_chronicle.py` |

## 关键工程约束与不变量

| 约束编号 | 边界场景与工程实现 | 实现位置 | 回归测试 |
| --- | --- | --- | --- |
| INV-01 | 售罄抑制、倒计时提权、余票告警同时命中同一场次：按显式优先级降序排列并保留全部命中规则轨迹 | `src/concert_tour_rank/onsale_urgency_curve/urgency_reranker.py:38` | `tests/test_onsale_urgency_curve.py::TestOnsaleUrgencyCurve::test_rule_permutation_invariance_under_multiple_hits` |
| INV-02 | 非整除权重下分配素数个信息流展位（如 7 或 11 个）：汉密尔顿最大余额法分配并做总额守恒核验 | `src/concert_tour_rank/venue_quota_arbiter/quota_allocator.py:9` | `tests/test_venue_quota_arbiter.py::TestVenueQuotaArbiter::test_hamilton_largest_remainder_exact_conservation_for_prime_and_fractional_weights` |
| INV-03 | 运营人员并发提交旧配额版本或过期乐迷曝光世代：SQLite WAL 事务内校检 `expected_version` / `expected_epoch` | `src/concert_tour_rank/core/tour_state_db.py:139` | `tests/test_venue_quota_arbiter.py::TestVenueQuotaArbiter::test_optimistic_lock_rejects_stale_quota_version_commit` |
| INV-04 | CVR Logit 达 `±500` 或开票倒计时差达 `10^9` 秒：分段稳定 `sigmoid` 与有界指数衰减函数 | `src/concert_tour_rank/ticket_cvr_scorer/cvr_calibration.py:11` | `tests/test_ticket_cvr_scorer.py::TestTicketCVRScorer::test_extreme_logits_sigmoid_never_overflows` |
| INV-05 | 验证集全为未购票负样本或空数据集：显式返回 `EMPTY_POSITIVE_CLASS` 状态且 `pr_auc=0.0` | `src/concert_tour_rank/ticket_cvr_scorer/cvr_calibration.py:39` | `tests/test_ticket_cvr_scorer.py::TestTicketCVRScorer::test_all_negative_and_empty_eval_sets_guarded` |
| INV-06 | 异常特征场次（如人气 999）获极高未校准置信度：温度缩放降低 ECE，并按欧氏质心距离触发 `OOD_REJECTED` | `src/concert_tour_rank/ticket_cvr_scorer/cvr_calibration.py:23` | `tests/test_ticket_cvr_scorer.py::TestTicketCVRScorer::test_ood_extreme_show_triggers_rejection_instead_of_blind_confidence` |
| INV-07 | 低位曝光（pos=8）高购票场次被首位高点击场次压制：位置检验倾向 `pos^(-eta)` 截断 IPS 纠偏并计算 SNIPS | `src/concert_tour_rank/fan_fatigue_tracker/fatigue_ledger.py:11` | `tests/test_fan_fatigue_tracker.py::TestFanFatigueTracker::test_ips_gives_higher_debiased_boost_to_lower_position_purchase` |
| INV-08 | `batch=1` 单请求与混长短填充批处理输出不等：静态参考统计量 + `is_valid` 掩码隔离每条会话 | `src/concert_tour_rank/show_signal_builder/signal_features.py:37` | `tests/test_show_signal_builder.py::TestShowSignalBuilder::test_batch_one_vs_mixed_length_padded_batch_invariance` |
| INV-09 | 乐迷连续翻页时前页场次在后续页重复 / 页缝撞曲风：会话游标携带 `delivered_show_ids` 去重，页缝按前页尾部 `W-1` 曲风合并核验 | `src/concert_tour_rank/feed_pagination/seamer.py` | `tests/test_feed_pagination.py::TestFeedPagination::test_pages_never_repeat_prior_shows_and_seam_window_holds` |
| INV-10 | 每页独立配额导致末页才发现前排被单档位占满：每页配额取全局汉密尔顿基准增量，累计档位与排序口径对齐 | `src/concert_tour_rank/feed_pagination/cumulative_quota.py` | `tests/test_feed_pagination.py::TestFeedPagination::test_cumulative_tiers_track_hamilton_targets_across_pages` |
| INV-11 | 上游配额版本变化后复用半页结果：游标、累计台账与页缝窗整体作废并从第 0 页重放 | `src/concert_tour_rank/feed_pagination/service.py` | `tests/test_feed_pagination.py::TestFeedPagination::test_quota_version_bump_recomputes_whole_session_no_half_page_reuse` |
