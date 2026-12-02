import pytest
from money_rules import budget_from_text, mentions


@pytest.mark.parametrize('text,expected',[
    ('采购4台，总预算24000元',2400000),('预算六千元，数量一台',600000),
    ('预算上限6,000元',600000),('预算1.2万元',1200000),('预算6500.50元',650050),
    ('预算5999.99元',599999),('预算调整为6500元',650000),('价格5800元，预算6000元',600000),
    ('预算还没有确定',None),('预算5000元或6000元',None),('预算5000元，另一个方案预算6000元',None),
    ('电脑单价5800元，预算还没确定',None),('预算5000到6000元',None),
])
def test_budget_units(text,expected):assert budget_from_text(text)==expected


def test_summary_chinese_and_cents_are_equal_currency_values():
    assert set(mentions('五千八百元，六千元'))==set(mentions('580000分，6000元'))=={580000,600000}
