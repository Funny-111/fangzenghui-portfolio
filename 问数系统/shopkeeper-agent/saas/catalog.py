"""An explicit metric contract; each fact row is one complete teaching order."""
from pydantic import BaseModel, ConfigDict, Field, model_validator

TABLES = {
    'fact_order': ['order_id', 'customer_id', 'product_id', 'date_id', 'region_id', 'order_quantity', 'order_amount'],
    'dim_region': ['region_id', 'region_name'],
    'dim_date': ['date_id', 'full_date'],
    'dim_product': ['product_id', 'product_name', 'brand'],
    'dim_customer': ['customer_id', 'membership_level'],
}
METRICS = {
    'gmv': {'name': '成交金额', 'formula': 'SUM(f.order_amount)', 'unit': '元', 'aliases': ['销售额', '成交金额', '成交额', 'GMV', '订单总额']},
    'orders': {'name': '订单数', 'formula': 'COUNT(DISTINCT f.order_id)', 'unit': '单', 'aliases': ['订单数', '订单量']},
    'quantity': {'name': '销售件数', 'formula': 'SUM(f.order_quantity)', 'unit': '件', 'aliases': ['销售件数', '销量']},
    'aov': {'name': '平均订单金额', 'formula': 'SUM(f.order_amount) / NULLIF(COUNT(DISTINCT f.order_id), 0)', 'unit': '元/单', 'aliases': ['平均订单金额', '客单价', 'AOV']},
}
# 口径说明独立于公式，用于澄清话术；修改公式时必须同步修改这里。
METRIC_DEFINITIONS = {
    'gmv': '成交金额 = 订单金额之和',
    'orders': '订单数 = 不同订单 ID 数',
    'quantity': '销售件数 = 商品件数之和',
    'aov': '平均订单金额 = 成交金额 ÷ 订单数，不是商品平均单价',
}


class BusinessConfig(BaseModel):
    model_config = ConfigDict(extra='forbid')
    confirmed: bool = False
    description: str = Field(default='每行一笔完整订单；仅订单成交金额，不代表扣退款净收入；教学数据覆盖 2025 年。', max_length=500)
    aliases: dict[str, list[str]] = Field(default_factory=lambda: {k: v['aliases'][:] for k, v in METRICS.items()})

    @model_validator(mode='after')
    def check_aliases(self):
        if set(self.aliases) != set(METRICS):
            raise ValueError('必须配置四个预设指标')
        seen = set()
        for values in self.aliases.values():
            if not 1 <= len(values) <= 12:
                raise ValueError('每个指标需要 1–12 个别名')
            for name in values:
                key = name.strip().casefold()
                if not key or len(key) > 30 or key in seen:
                    raise ValueError('别名必须唯一且不超过 30 字')
                seen.add(key)
        self.aliases = {metric: [name.strip() for name in values] for metric, values in self.aliases.items()}
        return self


def public_catalog(config):
    return {'tables': TABLES, 'metrics': METRICS, 'config': config, 'metric_contract_version': 'orders-v1',
            'coverage': ['2025-01-01', '2025-12-31'],
            'grain': '一行一笔订单；商品为该笔教学订单的唯一商品',
            'excluded': ['姓名', '手机号', '退款', '成本', '利润', '库存', '跨企业数据']}
