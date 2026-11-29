"""规则打分测试：种子简历 + 特殊边界简历"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from backend.matcher import rule_match

JOB = {
    "skills": [
        {"name": "理解RAG、Prompt Engineering、Agent", "type": "must"},
        {"name": "PRD撰写", "type": "must"},
        {"name": "业务需求拆解为算法任务", "type": "must"},
        {"name": "从0到1 AI产品上线经验", "type": "bonus"},
        {"name": "理解垂直行业业务逻辑", "type": "bonus"},
    ],
    "exp_years": 3,
    "edu_requirement": "本科",
    "threshold": 70,
}


class TestSeedResumes:
    """种子简历：验证典型候选人的打分结果"""

    def test_zhangming_pass(self):
        """张明：强匹配，应通过"""
        resume = """张明 | AI产品经理
电话：138-xxxx-8888
【工作经历】
2021.06 - 至今  某AI科技公司  AI产品经理
- 主导智能客服产品的RAG落地，理解RAG、Prompt Engineering、Agent等核心概念
- 负责PRD撰写，输出完整文档
- 牵头将业务需求拆解为算法任务
- 主导金融行业风控AI项目，理解垂直行业业务逻辑
- 有完整产品从立项到上线的经历
【教育背景】2015 - 2019  XX大学  计算机科学与技术  本科"""
        r = rule_match(JOB, resume)
        assert r["conclusion"] == "通过"
        assert r["score"] >= 80

    def test_lixue_review(self):
        """李雪：部分匹配，应待复核"""
        resume = """李雪 | 产品经理
【工作经历】
2020.03 - 至今  某电商公司  高级产品经理
- 负责PRD撰写
- 与算法团队协作，将业务需求拆解为算法任务
【教育背景】2014 - 2018  XX大学  工商管理  本科"""
        r = rule_match(JOB, resume)
        assert r["conclusion"] == "待复核"
        assert r["score"] >= 40

    def test_wanghao_reject(self):
        """王浩：弱匹配，应淘汰"""
        resume = """王浩 | UI/UX设计师
【工作经历】2022.01 - 至今  某设计公司  UI设计师
- 负责移动端App界面设计
【教育背景】2016 - 2020  XX艺术学院  视觉传达设计  本科"""
        r = rule_match(JOB, resume)
        assert r["conclusion"] == "淘汰"
        assert r["score"] <= 40


class TestEdgeCases:
    """边界/异常简历：验证鲁棒性"""

    def test_empty_resume(self):
        """完全空简历：应返回待复核，低置信度，不崩溃"""
        r = rule_match(JOB, "")
        assert r["conclusion"] == "待复核"
        assert r["confidence"] == "低"

    def test_name_only(self):
        """只有姓名：应返回待复核，低置信度"""
        r = rule_match(JOB, "赵六 | 产品经理")
        assert r["conclusion"] == "待复核"
        assert r["confidence"] == "低"

    def test_no_work_experience(self):
        """缺少工作经历：不崩溃即可"""
        resume = """刘七 | AI产品经理
【教育背景】2018 - 2022  XX大学  计算机  本科
【技能】RAG、PRD撰写"""
        r = rule_match(JOB, resume)
        assert r["conclusion"] in ("通过", "待复核", "淘汰")

    def test_no_skills_with_experience(self):
        """缺少技能描述、有经历：不崩溃即可"""
        resume = """孙八 | 产品经理
【工作经历】2019 - 至今  某公司  产品经理
负责产品设计、项目管理、用户调研
【教育背景】2015 - 2019  XX大学  本科"""
        r = rule_match(JOB, resume)
        assert r["conclusion"] in ("通过", "待复核", "淘汰")

    def test_semantic_near_miss(self):
        """语义相近但关键词未命中（"知识库检索" vs "RAG"）：不崩溃即可"""
        resume = """周九 | AI产品经理
【工作经历】2020 - 至今  某AI公司
- 负责企业知识库检索产品设计
- 负责大模型Prompt优化方案
- 设计多Agent协作工作流
- 负责PRD文档撰写
- 将业务需求转化为算法团队可执行的任务
- 有AI产品从零到一上线经验
- 理解金融行业业务逻辑
【教育背景】2016 - 2020  XX大学  计算机  本科"""
        r = rule_match(JOB, resume)
        assert r["conclusion"] in ("通过", "待复核", "淘汰")

    def test_extremely_short(self):
        """极短简历：应返回待复核，低置信度"""
        r = rule_match(JOB, "吴十 | 产品")
        assert r["conclusion"] == "待复核"
        assert r["confidence"] == "低"
