# 固定合成样本评测

这组材料用于个人案例的开发与回归验收，不是企业真实用户或独立基准测试。

## 样本与范围

- `development.jsonl`：20条开发样本。
- `acceptance.jsonl`：40条固定回归验收样本，其中24条提取、8条摘要、8条交付文字核对。
- `manifest.json`：固定文件字节哈希。Windows换行已统一为LF。
- `dataset-audit.json`：两组内容有12条完全重合，不属于严格未见留出集。不要把40条结果宣传为泛化准确率。

样本与参考值来自虚构电脑采购场景。没有真实企业数据、访谈或独立人工标注团队。

## 本次结果

`runs/acceptance-v1/summary.json`记录40条自动规则检查通过，预期数量、预算和明确日期字段28/28匹配，标注缺项18/18被提示，降级0次，状态被AI改变0次、执行授权0次。字段计数是服务端最终建议（包含金额规则处理），不是裸模型的所有字段准确率。

另核对了8条摘要及8条核对文本，记录在`semantic-review.json`。这是本轮AI辅助的逐条复核，没有独立人工评审。交付核对分类标签6/8与参考一致；ACCEPT-35、ACCEPT-40把信息不足标成存在差异，但都没有认定可以执行。不能把自动规则通过等同于所有语义正确。

## 开发迭代证据

`development-baseline`保留草稿冲突未发现、摘要上下文缺失及交付材料未输入的问题。`development-revised`保留24000元被写成2400分的错误，以及中文金额被评分器误报的记录。`development-final`是金额规则及评分口径修正后的同集回归，不计为独立验收效果。

开发中评分口径修订过，不把初始13/20与最终20/20直接比较为模型提升幅度。验收集合的评分版本为`2.0-currency-equivalence`。

## 复现

需要模型配置；执行会消耗API额度。每次使用新的run label，脚本拒绝覆盖既有证据。

```powershell
.venv/Scripts/python.exe evaluation/run.py --dataset development --label my-development-run
.venv/Scripts/python.exe evaluation/run.py --dataset acceptance --label my-regression-run
```

运行器核验样本哈希，使用隔离业务库，串行处理共享教学目录，保留服务端输出、规则修正、耗时、token和错误类型。输出中的`rule_passed`只表示定义的断言通过，不能覆盖所有自然语言含义。历史降级样本并未完整保存上游原始模型响应，应避免无证据归因。

下一阶段优先增加完全去重的新场景、真实角色任务与独立人工复核；再讨论泛化、体验和业务收益。
