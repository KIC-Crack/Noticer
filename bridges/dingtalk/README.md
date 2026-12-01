
# 钉钉接入预留

钉钉推送端可将群消息映射至 `platform=dingtalk` 的统一消息结构。向专属适配器注册独立 token 后，复用 Core 的心跳、频道同步、白名单和批量接入接口。协议见 [接入文档](../../docs/03-ingestion-protocol-and-wechat-sidecar.md)。
