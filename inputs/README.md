# 授权数据输入

- catalog.example.json：仅提供 5 个手工定义的型号规则示例，不是完整商品目录，也未经过真实商品语料验证。扩展时必须检查相同型号、配置、套装和成色。
- sales.json：空数组，故不会给出任何成交估值。仅填入你有权用于此目的的已完成交易；不能把挂牌价或受限 API 数据写入此文件。
- listings.example.json：结构化 JSON feed 协议示例，明确标记合成、未授权和过期，程序会跳过。实际 feed 由获得授权的上游服务提供，需保证授权标记真实有效。

成交记录格式（下列仅说明字段，不是真实交易）：
```
{"transaction_id":"unique-id","model":"macbook-pro-14-m4-16-512","condition":"used_good","date":"YYYY-MM-DD","price":900,"shipping":0,"currency":"USD","kind":"completed_sale","authorized":true,"restricted":false,"tax_excluded":true,"evidence_source":"authorized source name","evidence_ref":"verifiable transaction reference","synthetic":false}
```

成色允许 new、open_box、used_excellent、used_good、used_fair、refurbished。估值默认至少 5 条有效交易，最多回溯 90 天，使用含运费、不含税的价格；样本 IQR/中位数超过 35% 时不估值。阈值按下四分位数计算。该统计不是置信区间或鉴定，成色和来源仍需人工审核。
