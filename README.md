> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# concert_tour_rank · 演艺巡演信息流精排与曲风打散开票倒计时重排

基于 **Python 3.11 纯标准库** 构建的演艺巡演推荐精排与约束重排后端引擎，围绕乐迷购票转化预估、分布外异常场次拒识、开票倒计时优先仲裁、场馆层级配额汉密尔顿守恒分配、乐迷曝光疲劳 IPS 纠偏、滑动窗曲风打散与排序编年史审计构成严格无环的 7 子包架构。

## 模块构成

- `src/concert_tour_rank/core/tour_state_db.py`：SQLite WAL 状态存储，维护场馆配额乐观锁版本、乐迷曝光世代与重排编年史台账。
- `src/concert_tour_rank/show_signal_builder/`：基于静态参考统计量的场次特征构造，保障 `batch=1` 与混合填充批推理逐位一致。
- `src/concert_tour_rank/ticket_cvr_scorer/`：温度缩放校准 pCVR、欧氏质心距离 OOD 拒识及空正样本保护的 ECE/PR-AUC 评测。
- `src/concert_tour_rank/venue_quota_arbiter/`：汉密尔顿最大余额法整数槽位分配与乐观锁提交。
- `src/concert_tour_rank/fan_fatigue_tracker/`：滑动时间窗指数衰减疲劳惩罚与 IPS 曝光位置纠偏。
- `src/concert_tour_rank/onsale_urgency_curve/`：有界开票倒计时提权曲线与顺序无关的多规则优先级仲裁。
- `src/concert_tour_rank/genre_window_mixer/`：兼顾场馆层级配额与滑动窗曲风/艺人打散的约束重排。
- `src/concert_tour_rank/feed_pagination/`：乐迷连续翻页的跨页稳定信息流；会话游标去重、页缝曲风窗、累计档位对齐与配额版本变更整套重算。
- `src/concert_tour_rank/tour_rank_chronicle/`：核验配额守恒、曲风窗密度、跨页接缝与 OOD 零泄漏并落盘签名凭证。
- `src/concert_tour_rank/cli.py`：CLI 子命令（`demo` / `degraded` / `rank` / `feed-page` / `quota-commit`）。
- `src/concert_tour_rank/server.py`：标准库 `ThreadingHTTPServer` JSON API 服务。

## 快速运行

```bash
# 运行全套单元测试
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v

# 运行正常巡演精排与曲风打散演示
PYTHONPATH=src python3 -m concert_tour_rank.cli --db /tmp/tour_demo.db demo

# 运行退化边界演示（OOD 异常场次拒识、全负样本评测、陈旧配额冲突）
PYTHONPATH=src python3 -m concert_tour_rank.cli --db /tmp/tour_deg.db degraded

# 交付同一会话内的跨页稳定信息流（游标连续翻页，页缝曲风窗与累计档位对齐）
PYTHONPATH=src python3 -m concert_tour_rank.cli --db /tmp/tour_pages.db \
  feed-page --session-id SESS-DEMO --page-index 0 --page-size 4
PYTHONPATH=src python3 -m concert_tour_rank.cli --db /tmp/tour_pages.db \
  feed-page --session-id SESS-DEMO --page-index 1 --page-size 4

# 容器化启动（映射宿主机 18410 端口）
docker compose up --build -d
curl -s http://127.0.0.1:18410/healthz
curl -s http://127.0.0.1:18410/routes

# 跨页信息流 HTTP 入口：翻页时复用 session_id，游标与累计档位持久化在 SQLite WAL
curl -s -X POST http://127.0.0.1:18410/api/tour/feed-page \
  -H 'Content-Type: application/json' \
  -d '{"session_id":"SESS-HTTP","page_index":0,"page_size":4,"fan_profile":{},"candidates":[]}'
curl -s http://127.0.0.1:18410/api/feed-sessions/SESS-HTTP
```
