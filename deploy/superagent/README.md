# 飞书话题与双仓交付试点

此目录与 internal/superagent 一起使用。默认关闭。目标为一个独立项目、两座 GitLab 仓库和一个隔离测试环境。主平台仍负责用户权限、需求、澄清、Task、Run、节点审批和操作记录。独立服务只处理受保护运行的授权与交付证据。引擎持有客户端证书，Worker 和项目代码不持有审批、GitLab 管理或 Jenkins 调用凭据。

## 1. 本地复验

在仓库根目录执行。Go 与 Python 3.11+ 必需，smoke.py 额外依赖 cryptography。回环端口 18443 须空闲。测试不会访问部署环境。

```sh
go test -count=1 ./internal/superagent
python3 -m unittest discover -s deploy/superagent -v
python3 -m venv /tmp/lf-smoke
/tmp/lf-smoke/bin/pip install cryptography
/tmp/lf-smoke/bin/python deploy/superagent/smoke.py
npm --prefix chatbot ci --include=dev
npm --prefix chatbot run build
npm --prefix chatbot test
# Linux
go build ./...
go test -p 2 ./... -count=1 -timeout=600s
```

smoke.py 生成短期证书，从示例工作流加载 11 个节点，调用原生图、审批、回退、知识和执行器检查，实测引擎身份被拒绝自批，所有者签批后可执行 scope，重放结果一致，篡改被拒绝。还实测了事件领用、结果回写、候选节点异步查询以及签署人权限。test_delivery.py 通过内存模拟 GitLab 和 Jenkins HTTP 响应，测试与实际服务相同的清单、状态机和 SQLite 事务。它不运行真实模型、数据库集群或浏览器。

## 2. 准备一套独立环境

1. 启用 LoopForge 原生迁移。手动维护表结构的部署只需一次执行 migrations/057_bot_topic.sql，先确认表名和该列不存在。备份数据库，在测试项目绑定一个专用飞书应用及唯一租户。配置群、成员身份、原生卡片回调、项目权限和公开访问地址，机器人选择写入确认。禁用未绑定用户。禁止多个客户共用此项目或数据库。
2. 创建 api 与 web 两个项目仓库，核对远端 URL 和数字项目 ID，默认分支 main。配置原生沙箱、工作分支策略和四个独立 Agent。按 roles/ 下的文件配置各角色，只有实现角色可改代码。使用沙箱和 GitLab 服务端规则限制推送目标。评审、影响、测试角色配置只读工具。将 knowledge.json 更新为经业务确认的规则，按实际文件字节计算 sha256sum。规则冲突直接阻断。
3. 按 workflow.json 导入或创建项目 LOOP，替换项目、角色、沙箱和工作流 ID，保留节点 ID、类型、成功边及顺序。发布有效 revision，配置审批人。没有绑定受保护引擎时四个脚本主动失败。正常运行由引擎拦截这些节点，生成 JSON Artifact，不在 Worker 中运行交付客户端。角色文件为提示词，执行器、隔离网络和权限要单独配置。
4. 在可信主机准备只有服务账号能读取的目录。复制 policy.example.json 为 policy.json，替换全部示例值。suite 是独立测试仓的完整提交，knowledge 是规则文件摘要，repos 的键必须是 LoopForge 仓库 ID。配置目标分支、允许路径、禁止表达式、工作分支格式、文件数、评审人数字 ID，并要求 GitLab 推送后重置审批。将同一份 knowledge.json、服务端 server.pem、server.key 和客户端信任根 ca.pem 放入目录。
5. identities.json 用客户端证书 DER 的 SHA-256 小写十六进制作键，值为角色和实名账号组成的数组。每个证书仅一个角色，每个账号仅一个身份。使用专用 CA 和独立证书，轮换后重启。下列键为占位符。

```json
{
  "<engine fingerprint>": ["engine", "platform"],
  "<owner fingerprint>": ["owner", "request-owner"],
  "<review fingerprint>": ["reviewer", "technical-reviewer"],
  "<accept fingerprint>": ["customer", "acceptance-owner"],
  "<operator fingerprint>": ["operator", "service-operator"],
  "<jenkins fingerprint>": ["ci", "trusted-job"],
  "<source fingerprint>": ["source", "event-adapter"]
}
```

```sh
openssl x509 -in engine.pem -outform der | openssl dgst -sha256
export DELIVERY_CONFIG=/etc/delivery
export DELIVERY_DB=/var/lib/delivery/state.sqlite
# GITLAB_TOKEN 与 JENKINS_USER_TOKEN 由服务管理器注入。后者格式为 user:api_token
python3 deploy/superagent/server.py
```

默认监听 127.0.0.1:8443，DELIVERY_BIND 可设为专用网卡地址。限制并发、网络和请求速率，保持端到端 mTLS。运行单实例，数据库置于独立持久卷，禁止多进程共享。仅向受控内部服务开放。GitLab 和 Jenkins 的 CA 必须在系统信任库中。部署后备份 SQLite 和审计链末端到独立只读存储。

## 3. 启用平台侧配置

```sh
export LOOPFORGE_SUPERAGENT_PROJECT=sample
export LOOPFORGE_SUPERAGENT_WORKFLOW=sample-change-v1
export LOOPFORGE_SUPERAGENT_REPOS=api,web
export LOOPFORGE_SUPERAGENT_TOPICS=1
export LOOPFORGE_SUPERAGENT_MODE=observe
export LOOPFORGE_SUPERAGENT_URL=https://delivery.example.org:8443
export LOOPFORGE_SUPERAGENT_CA=/etc/engine/ca.pem
export LOOPFORGE_SUPERAGENT_CERT=/etc/engine/engine.pem
export LOOPFORGE_SUPERAGENT_KEY=/etc/engine/engine.key
export LOOPFORGE_SUPERAGENT_KNOWLEDGE=/etc/engine/knowledge.json
```

将相同配置注入所有平台和引擎进程，禁止注入运行 Agent 的环境。禁用主机直执行，检查沙箱不能读取宿主证书。首个仓库为显示主仓。off 仅处理显式指令及普通查询。observe 仅记录自然语言分类建议，显式指令照常处理。auto 允许高置信度自然语言提单和补充进入确认流程，推断事件只读。普通群消息仍遵循原生 @ 规则。停用前先关闭新派发并排空或停止运行，归档数据，再清除配置。已绑定授权的运行缺配置时按失败处理。

## 4. 飞书接单到验收

1. 在新话题 @ 机器人发送“新建需求 …”，核对双仓和 LOOP，确认草稿。回复同一话题使用“补充需求 …”或“查询进度”。原生问题、澄清和卡片优先处理。禁止模型跨任务写入。没有 root_id 时首条消息作为根，回复原卡片优先匹配已记录的会话。私聊沿用原生会话。
2. 完成并保存澄清，在原话题发送“确认派发当前需求”。首次派发返回 APPROVAL_REQUIRED 与授权编号，不预占 Task。审批人核对平台原文、仓库和规格摘要，签署 execute，再由原发起人发送同一命令。主体、输入、工作流定义、知识或策略变化必须重新签署。每份授权仅可绑定一个 Run。
3. 影响分析、设计审批、测试设计、实现、独立评审沿原生节点推进。实现角色或受控发布器需将提交推到两个已分配的工作分支。候选阶段复用或创建唯一 MR，并逐仓校验路径、基线和评审人。若新建 MR 等待人工评审，先完成 GitLab 评审，再重试候选节点。出现网络不确定时禁止盲重试。
4. candidate 通过后从 JSON 产物取 evidence.digest。技术评审人签 merge，核对原生 mergeApproval，再由受权人员在 GitLab 合并两仓。仅支持产生双父提交的 merge commit，禁止快进和 squash。等两仓均合入再通过原生审批，merged 节点按合并后的 SHA 重测。一个仓库已合入时先冻结变更，由维护者处理另一个仓或按项目规程回退。
5. 验收人核对 merged 的新摘要和隔离环境测试报告，签 accept，再确认原生 accept。archive 再查 GitLab，记录回执。候选断言失败可回 implement 最多两轮，基础设施错误和合并后失败由人工处理。本流程不发布生产。

签署工具单独设置 DELIVERY_URL、DELIVERY_CA、DELIVERY_CERT、DELIVERY_KEY。每个角色在自己的终端操作，勿共享密钥。ref 为授权编号，digest 为对应阶段产物摘要。拒绝和撤权分别使用 --reject 和 revoke。撤权拦截后续检查点，已开始的外部构建须在 Jenkins 单独停止。

```sh
cd deploy/superagent
python3 operator_cli.py inspect "$ref"
python3 operator_cli.py execute "$ref" --approve
python3 operator_cli.py inspect "$candidate_digest"
python3 operator_cli.py merge "$candidate_digest" --approve
python3 operator_cli.py accept "$merged_digest" --approve
python3 operator_cli.py audit
```

### 可选的飞书签署与主动提醒

配置 LOOPFORGE_SUPERAGENT_CARDS=1 前，先在 policy.json 的 cards 中登记平台的机器人配置 ID、技术评审和业务验收用户数字 ID，两份名单必须互斥。只在专用飞书机器人上启用。保留原生节点审批权限检查。签署卡只在 waiting 的 mergeApproval、accept 两个节点生效。卡片发送时冻结交付 ID、运行、节点、尝试、返工轮次与本次摘要，15 分钟后失效。用户点击时再次验证平台身份、授权状态和证据时效。相同签署幂等，其他人不能重复签。执行授权仍由独立 owner 证书签署。选择卡片签署后不要重复用命令行签同一凭证。跨服务故障时若签署已入账但原生节点未推进，先复核签署与原生节点状态，确认仍在同一轮后重试。卡片过期时用独立签署和平台人工审批路径。

启用 LOOPFORGE_SUPERAGENT_ALERTS=1 后平台通知进程每 10 秒请求一条待推送事件。只向已锁定租户、同项目、同原始机器人和同群话题发送固定类别与运行链接，忽略外部事件中的文本指令。90 秒内无回执转为 UNKNOWN，等待人工核对。关闭此开关不影响原生运行通知。外部 source 身份要由可信网关验证来源，不能把来源证书发给代码工作区。

## 5. 可信验证环境

将 ci/Jenkinsfile 放在可信 SCM，固定任务 verify-pair，使用一次性 Linux 节点和独立容器守护进程。将 pair.py、compose.yaml、ca.pem、ci.pem、ci.key 安装在 /opt/delivery。ci.json 格式如下。凭据通过只读 Git 凭据助手提供。禁止将宿主目录、Docker 套接字、证书或 Jenkins 凭据挂进候选容器。限制构建网络与资源。

```json
{"gateway":"https://delivery.example.org:8443","api":{"id":101,"url":"https://git.example.org/demo/api.git"},"web":{"id":102,"url":"https://git.example.org/demo/web.git"},"suite":"https://git.example.org/qa/suite.git"}
```

示例约定两个项目各自提供 Dockerfile，监听 8080，web 反向代理 api。按现场替换 Compose、数据库、探针与测试夹具。独立测试仓需提交锁定版本的 @playwright/test、package-lock.json、测试和配置，预装浏览器。示例验证单件取消、已发货拦截、重放幂等及其他子项不变。交付服务校验队列、构建、清单、套件、环境、制品声明和 JUnit 汇总。制品摘要来自受信任务生成的镜像 ID 列表，未对接签名制品库。必须限制 Jenkins 任务编辑和报告写入权限。

## 6. GitLab 来源、回放与交付包

可在受信的入口部署 GitLab 回调代理，代理使用 source 身份向 POST /hooks/gitlab/{仓库绑定键} 转发原始事件和验证头。设置每仓不同的 GITLAB_HOOK_API、GITLAB_HOOK_WEB 环境变量，每个至少 24 字符随机值。更新 ignoreUsers 中的机器人数字 ID。服务校验来源密钥、项目和机器人回声，重新查询 MR，仅将已冻结且源 SHA 一致的唯一运行关联到评审通知。无主、多个持有者、缺事件标识或已撤权均不接受。普通分支 push、未知的新 SHA 和无 MR 的讨论不自动接单。事件只存标识和来源，不把任意评论送进模型执行。

受控导出机用 DELIVERY_DB 指向只读交付数据库快照，LOOPFORGE_URL 指向平台 HTTPS 根地址，LOOPFORGE_AUTHORIZATION 由凭据管理器注入只读请求头。执行 `python3 evidence.py run-123 delivery.zip`。脚本验证审计哈希链，核对成功运行、输入摘要、签署对象、节点轮次和制品 SHA，按游标提取日志索引与遥测时间线，导出签署、需求、两轮验证和归档文件。保留输出的审计链末端并与异地保存的值比对。解包后执行 `sha256sum -c manifest.sha256`。包内含业务需求，按项目授权保管。哈希清单不能替代外部签名。请在平台日志清理前导出。

## 7. 故障与范围

- GET /v1/steps/{key} 查询持久结果。POST /v1/steps 用请求字段 attempt、runId、step 的规范 JSON 计算幂等键。重启时 PENDING 进入 UNKNOWN。操作员核对 MR、队列和构建，确认远端已终止后使用 operator 身份 POST /v1/reconcile，内容为 `{"ref":"<key>","remoteStopped":true,"ticket":"<工单号>"}`，保留原证据，另起新 attempt。不得手工放行。
- POST /v1/events 仅接收已认证适配器提交的规范事件，字段 id、runId、type，类型 review、comment、failed。事件按 id 去重并关联有效 Run。GET /v1/events/{runId} 可回查。当前不直接消费邮件或未经认证的原始 webhook。GET /v1/audit 提供最近 500 个链式审计事件和状态计数。日志仅用于内部审计，访问需 operator 证书。
- 运行前演练两个话题同时提单、跨租户回调、双击、停止、撤权、单仓合并、重启、策略变更与归档回查。用隔离账号验证真实飞书、GitLab、Jenkins、浏览器和模型。任一串单、越权、证据不符立即关闭新接单并人工排查。
- 当前实现限定每套服务一个项目。共享机器人多租户映射、跨任务订阅释放后重分派、外部事件自动改写任务、高可用租约、独立审计看板和生产发布均未交付。技术签署和业务验收可使用受限飞书卡片或独立 mTLS 命令行。SQLite 服务与示例 CI 只作为可验证试点，不能直接按生产系统验收。
