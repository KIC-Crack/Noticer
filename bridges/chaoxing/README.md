
# 学习通接入预留

轮询插件可继承 [BasePullAdapter](../../backend/app/adapters/base.py)，按作业版本生成稳定的消息 ID，并在 Core 的 PullRegistry 里注册。协议见 [接入文档](../../docs/03-ingestion-protocol-and-wechat-sidecar.md)。
