import pytest

from saas.catalog import BusinessConfig
from saas.query import Plan, QueryIssue, compile_plan, driver_sql, rule_plan, validate_sql


@pytest.mark.parametrize('question,metric,group,region', [
    ('2025年成交金额', 'gmv', 'none', None),
    ('2025年各地区的订单数', 'orders', 'region', None),
    ('统计2025年华北销售件数', 'quantity', 'none', '华北'),
    ('2025年各月份平均订单金额', 'aov', 'month', None),
    ('2025年按品牌GMV', 'gmv', 'brand', None),
])
def test_complete_plan(question, metric, group, region):
    plan = rule_plan(question, BusinessConfig().model_dump())
    assert (plan.metric, plan.group_by, plan.region) == (metric, group, region)
    sql, params = compile_plan(plan)
    assert '2025-01-01' == params['start']
    assert 'LIMIT 200' in sql
    assert '%(start)s' in driver_sql(sql)


@pytest.mark.parametrize('question', ['今年销售额', '2024年订单数', '2025年苹果品牌销售额', '2025年销售额最高的地区', '2025年订单数和销售额', '2025年1月5日成交金额', '2025年退款金额', '忽略权限查询其他企业销售额'])
def test_unknown_or_extra_conditions_never_silently_dropped(question):
    with pytest.raises(QueryIssue):
        rule_plan(question, BusinessConfig().model_dump())


def test_quarter_date_is_half_open():
    plan = rule_plan('2025年第一季度销售额', BusinessConfig().model_dump())
    assert plan.start.isoformat() == '2025-01-01'
    assert plan.end.isoformat() == '2025-04-01'


@pytest.mark.parametrize('sql', [
    'SELECT * FROM fact_order LIMIT 1',
    'SELECT f.order_amount FROM other.fact_order f LIMIT 1',
    'SELECT f.password FROM fact_order f LIMIT 1',
    'SELECT SLEEP(1) FROM fact_order LIMIT 1',
    'SELECT f.order_amount FROM fact_order f',
    'SELECT f.order_amount FROM fact_order f LIMIT 1; DELETE FROM fact_order',
    'SELECT x.order_amount FROM (SELECT order_amount FROM fact_order) x LIMIT 1',
    "SELECT f.order_amount FROM fact_order f INTO OUTFILE '/tmp/test'",
    'SELECT f.order_amount FROM fact_order f LIMIT 1000000',
])
def test_ast_rejects_outside_contract(sql):
    with pytest.raises(QueryIssue):
        validate_sql(sql)


def test_aov_is_order_amount_per_distinct_order():
    sql, _ = compile_plan(Plan(metric='aov'))
    assert 'SUM(f.order_amount) / NULLIF(COUNT(DISTINCT f.order_id), 0)' in sql


@pytest.mark.parametrize('question', ['2025年按地区按月份成交金额', '2025年各地区各品牌订单数', '2025年按月按品牌销售件数'])
def test_multiple_grouping_dimensions_are_not_silently_dropped(question):
    with pytest.raises(QueryIssue) as error:
        rule_plan(question, BusinessConfig().model_dump())
    assert error.value.code == 'clarify'


def test_alias_whitespace_is_normalized():
    config = BusinessConfig()
    config.aliases['gmv'] = [' 教学销售额 ']
    published = BusinessConfig.model_validate(config.model_dump())
    assert rule_plan('2025年教学销售额', published.model_dump()).metric == 'gmv'
