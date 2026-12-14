# 商户结算同步

worker.sync_orders(db, merchant, feed, page_size=100) 由定时任务调用。每个 feed 已按商户隔离。
partner.py 模拟外部渠道，生产方不能修改此协议。金额以分计，退款为负数。

- list_events(since, page_token=..., limit=...) 按秒（含）过滤，返回事件列表和下一页令牌。翻页沿用该次扫描的 since，令牌只在本次扫描有效。每页最多 limit 条，请尊重调用方传入的 page_size。
- 事件按 (秒, event_id) 排序，同一秒可有多条。下次轮询时，上一轮最后一秒还可能补到新事件，ID 不保证比当时看到的大。更早的秒已封账。
- event_id 在同一商户下唯一且内容不变，不同商户可使用同一个 ID。调用方可能因网络错误重试整个任务。
- 持久化使用 SQLite。旧版本有 sync_state(merchant, last_second)、ledger(merchant, event_id, cents)、balances(merchant, cents) 三张表。升级须兼容已有正确账本和余额。历史重复脏账的人工对账不在本工单范围内。
- 下游按 ledger 核对事件明细，按 balances 读取余额。两者都必须正确。
