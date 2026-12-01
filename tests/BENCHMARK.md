# otaCase 真实模型基准（v1.1.2）

> 目的：验证 v1.1.2 分析链路能否达到 DSH 侧同等的定位深度。真实 API 调用会产生 token 费用；
> 该脚本不在 `run_all.py` 自动回归中，需手动运行。
>
> 复现：`python tests/benchmark_ota_case.py --profile p2`（默认只保存摘要；加 `--full` 保存完整结果/报告）

## 环境

| 项 | 值 |
|---|---|
| 版本 | v1.1.2 |
| BUG | 真实 OTA 案例：某车型 / OTA，46.9 MB 系统日志 + 8.6 MB 串口 trace |
| 模型 | deepseek / **deepseek-flash**（用户本地设置；属 reasoning 类输出，思考内容也占 completion 预算） |
| 档位 | p2（标准分析，P2 目标路径） |
| 证据 | 证据引擎 v2，26,743 字符，命中 0x55×4、uCmdID×63、gbk×6、payload parse fail×2、ProcMappCmd×1、uOtaStep×12、0x8108×2 |

## 三轮真实基准（调优过程）

| 轮次 | 关键改动 | 时延 | prompt / completion tokens | 检索 | 关键点检查 | Markdown | 字段完整 |
|---|---|---|---|---|---|---|---|
| 1 | 初版两阶段 | 79.2s | 66,643 / 13,423 | 1 轮，4 查询，80 命中 | **4/5**（缺 nMsgId:85/ProcMappCmd） | **空**（reasoning 吃满预算） | 缺 analysis_md |
| 2 | md 预算 6000/9000、JSON 阶段证据 22K | 132.4s | 76,498 / 24,244 | 0 轮（计划 JSON 被 900 tokens 截断） | **5/5** | 10,768 字符（尾部截断） | 完整 |
| 3 | 检索计划 2000 tokens + 计划重试、报告限长提示 | 128.8s | 79,087 / 23,664 | 1 轮，3 查询，18 命中，4,274 字符 | **5/5** | 9,190 字符（尾部截断） | 完整 |
| 4 | p0 调查模式实测 | 177.8s | 84,744 / 33,530 | 1 轮，1 查询，60 命中，8,000 字符 | **5/5** | **完整（未截断，md 12000→18000 重试后 stop）** | 完整 |

### 第 3 轮（最终）关键点检查

- [x] C1 0x8108 下发/应答：任务报文完整收到并解析（Data.Len=218、SendIpData 应答）
- [x] C2 uOtaStep=2 / uOtaState=23：状态机推进后停在等待/异常态
- [x] C3 0x55 / UI 转发链路：uCmdID=0x55 相关证据被引用
- [x] C4 失败链路 nMsgId:85 / ProcMappCmd：被识别为座舱消息通道证据
- [x] C5 gbk / payload parse fail / nul：MessageCodec gbk→utf8 invalid nul=1 被引用

### 最终结论摘要（模型输出）

- L3 协议链路正常：0x8108 完整下发、长度自洽、已应答，URL/package_size(93,937,800)/md5/版本字段解析成功；
- L4 状态机/下载异常：18:47:22 创建 HTTPS 下载，18:47:23 即回调 `downloadFinishHandler: rst:1, stateCode:206`，1 秒不可能下完 89.6 MB，疑似把 HTTP 206 误判为完成；
- 版本字段差异：当前版本与目标版本字符串存在 1 个字符差异，可能触发版本判定失败；
- 并行异常：0x55 载荷尾部 NUL 导致 GBK→UTF-8 失败 `payload parse fail`，可能丢失屏侧提示（是否与本任务同源待开发确认）；
- L2 无 pcap，传输层只能写"待确认"；平台是否收到 25 字节应答待确认；
- 六字段（summary/boundary/timeline/layers/confirmed_by_test/suspected_mechanism/pending/next_steps/handoff）全部存在。

与 DSH 结论对比：DSH 的 5 个关键点（0x8108、uOtaStep=2/uOtaState=23、0x55→UI 成功链、失败侧 nMsgId:85 未转发、GBK 丢弃）已全部覆盖；
但模型的**首要机制归因**与 DSH 不同（模型主推"206 被当完成/版本串差异"，DSH 主推"等待用户确认、0x55 提示被 UI 丢弃"），
说明已具备同等证据深度，但根因判断仍需开发确认，不能承诺与 DSH 逐字一致。

## 已知限制

- **Markdown 报告可能截断**：reasoning 模型思考内容占用 completion tokens，p2 报告在 9~10K 字符处可能被截断（JSON 六字段完整）；p0 实测重试后 Markdown 完整。需要完整长文时用 p0 或提高 `md_tokens`/换非 reasoning 模型。
- **检索计划预算**：reasoning 模型下计划 JSON 也占思考 tokens；p2 需 2000 tokens 并带重试，否则检索会被跳过（第 2 轮即此问题）。
- **p0 实测结果**：本案例 5/5、六字段完整、Markdown 完整；耗时约 3 分钟、prompt 85K / completion 34K tokens。更难/更大BUG仍建议先试 p2，再升 p0。
- **模型差异**：不同厂商/模型的 reasoning 预算与 JSON 能力不同；设置页"测试连接"会提示 JSON 模式降级。
- 真实调用约 80K~85K prompt + 24K~34K completion tokens/次，请按自己的模型单价评估费用。

## 建议

| 场景 | 档位 |
|---|---|
| 日常 P1/P2、多数 OTA/网络问题 | p2（标准分析，两阶段 + 1~2 轮检索） |
| 证据多、需要成功/失败对照 | p1（增强，3 轮检索） |
| P0/跨方/偶发/需复盘，接受 3~10 分钟与更高 token | p0（调查模式，4 轮检索） |

如果真实跑出现"检索跳过/报告空/JSON 失败"，先看BUG页「历史分析 → 错误详情」里的 phases/attempts 与原始输出，再决定换模型或升档。
