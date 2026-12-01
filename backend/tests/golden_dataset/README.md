# 评测真实模型

`synthetic.json` 包含 56 条合成批次。另准备 15–20 条取得授权的脱敏真实样例，覆盖明确和模糊截止时间、跨群重复、改期、撤销、附件和闲聊。删除真实个人姓名、账号、联系方式、详细地址、群名和链接中的识别参数。统一替换日期时保留星期、时区和先后关系。待测模型会收到样例内容。

每个样例至少包含 `id`、`channel`、`messages` 和 `expect`。`expect` 使用 `create`、`update`、`merge_source`、`cancel` 或 `ignore`。重复、改期和取消样例的 `active` 包含 `id`、`title` 和 `due_at`。预期截止时间用带时区的 ISO 8601 写入 `due_at`，可选用 `reference_time` 和 `timezone` 指定该样例的时间基准。

在 Web 设置中配置并验证真实文本模型，从 `backend` 目录执行：

```bash
python tests/golden_dataset/evaluate.py
python tests/golden_dataset/evaluate.py --dataset /path/to/redacted-examples.json --check
```

检查有效截止时间召回率至少 95%、重复建单率低于 5%、改期准确率至少 90%。使用 `--check` 时，评测集必须覆盖三项指标。基线记录保留模型名、评测集版本、样本数、三项指标和错误样例编号。合成集可用于回归，真实模型质量与 72 小时稳定性应据目标主机的实测结果记录。
