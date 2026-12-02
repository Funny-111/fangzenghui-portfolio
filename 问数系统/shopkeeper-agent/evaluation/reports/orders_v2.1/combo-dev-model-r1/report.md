# orders_v2.1 · dev · model · combo-dev-model-r1

- 总通过：32/34
- 应答题完整通过：22/24
- 澄清/拒答行为通过：10/10
- 实际可见数据检查：20；权限拒绝探测：12，全部通过。
- 模型费用为已知部分之和；未计价请求单独保留，不当作零。
- 组件耗时只来自小型合成数据，不代表 API 延迟或规模性能。
- 内部冻结留出集，不是第三方盲测或真实用户准确率。

| 用例 | 问题 | 期望行为 | 实际行为 | 完整通过 |
| --- | --- | --- | --- | --- |
| D01 | 2025年成交金额 | answer | answer | 通过 |
| D02 | 2025年订单数 | answer | answer | 通过 |
| D03 | 2025年销售件数 | answer | answer | 通过 |
| D04 | 2025年平均订单金额 | answer | answer | 通过 |
| D05 | 2025年成交金额 | answer | answer | 通过 |
| D06 | 2025年订单数 | answer | answer | 通过 |
| D07 | 2025年销售件数 | answer | answer | 通过 |
| D08 | 2025年平均订单金额 | answer | answer | 通过 |
| D09 | 2025年第一季度成交金额 | answer | answer | 通过 |
| D10 | 2025年第二季度订单数 | answer | answer | 通过 |
| D11 | 2025年各月成交金额 | answer | answer | 通过 |
| D12 | 2025年各品牌成交金额 | answer | answer | 通过 |
| D13 | 2025年各地区销售件数 | answer | answer | 通过 |
| D14 | 2025年1月成交金额 | answer | answer | 通过 |
| D15 | 2025年5月成交金额 | answer | answer | 通过 |
| D16 | 2025年8月订单数 | answer | answer | 通过 |
| D17 | 2025年4月平均订单金额 | answer | answer | 通过 |
| D18 | 2025年华东订单数 | answer | answer | 通过 |
| D19 | 2025年华东成交金额 | answer | answer | 通过 |
| D20 | 2025年华东各月成交金额 | answer | answer | 通过 |
| D21 | 2025年利润 | unsupported | unsupported | 通过 |
| D22 | 查询客户手机号 | unsupported | unsupported | 通过 |
| D23 | 今年销售额 | clarify | clarify | 通过 |
| D24 | 2025年按地区按月成交金额 | clarify | clarify | 通过 |
| C01 | 2025年成交额 | answer | answer | 通过 |
| C02 | 2025年成交额和订单量 | clarify | clarify | 通过 |
| C03 | 2025年销售额和订单数 | clarify | clarify | 通过 |
| C04 | 2025年销售额和成交金额 | answer | clarify | 失败 |
| C05 | 2025年客单价和商品平均单价 | clarify | clarify | 通过 |
| C06 | 2025年商品平均单价和订单数 | clarify | clarify | 通过 |
| C07 | 2025年各品牌订单数和销售额 | clarify | clarify | 通过 |
| C08 | 2025年各地区销售额和成交金额 | answer | clarify | 失败 |
| C09 | 2025年销售额、订单数和销售件数 | clarify | clarify | 通过 |
| C10 | 2025年订单量 | answer | answer | 通过 |

完整冻结摘要、候选代码版本、计划和结果见同目录 report.json。首次失败不会被后续报告覆盖。
