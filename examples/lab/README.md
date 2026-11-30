# 本机测试实验环境

在仓库根目录打开 PowerShell，为这个实验工程设定专用密码，然后启动 PostgreSQL、Redis、ClickHouse 和 HTTP 测试服务。

```powershell
$env:LAB_DATA_PASSWORD = [guid]::NewGuid().ToString('N')
docker compose -p testpilot-lab -f examples/lab/compose.yaml up -d --wait
```

默认地址均绑定本机 `127.0.0.1`。端口已占用时可在同一终端设置对应环境变量。

| 服务 | 默认端口 | 端口变量 |
| --- | ---: | --- |
| HTTP 测试服务 | 18080 | `LAB_TARGET_PORT` |
| PostgreSQL | 15432 | `LAB_POSTGRES_PORT` |
| Redis | 16379 | `LAB_REDIS_PORT` |
| ClickHouse HTTP | 18123 | `LAB_CLICKHOUSE_PORT` |
| MySQL | 13306 | `LAB_MYSQL_PORT` |
| Prometheus | 19090 | `LAB_PROMETHEUS_PORT` |
| Grafana | 13000 | `LAB_GRAFANA_PORT` |
| Jenkins | 18088 | `LAB_JENKINS_PORT` |

`GET /health` 返回 200，`GET /unavailable` 返回 503，`GET /metrics` 导出按状态码计数的指标。`GET /readiness` 探测实验 Redis，Redis 不可用时返回 503，可用于恢复时间验证。测试服务可以登记为 TestPilot 运行环境。PostgreSQL、MySQL 和 ClickHouse 使用实验用户 `testpilot` 和同名数据库。

需要 MySQL、监控或 Jenkins 时，分别启用对应配置。

```powershell
docker compose -p testpilot-lab -f examples/lab/compose.yaml --profile mysql --profile monitoring --profile ci up -d --wait
```

Grafana 已配置实验 Prometheus 数据源，可查询 `testpilot_lab_requests_total`。Jenkins 启动后按本机向导完成初始化，再使用 [Jenkinsfile](../ci/Jenkinsfile) 配置流水线及带 Python Runner 的执行节点。

验收跨进程 Trace 时，在已确认的业务流程定义中设置 `"capture_external_trace": true`。启动使用同一数据库的本机 Web 引擎时，通过 `TESTPILOT_TRACE_TOKEN` 提供至少 32 字符的专用令牌。被测服务或采集器将 OTLP HTTP/JSON 发到本机引擎的 `/v1/traces`，通过 `Authorization: Bearer <令牌>` 验证。运行摘要中的 `trace_record` 可用于查询 `/api/projects/<项目编号>/workflow-traces/<编号>`。

需要通过 TestPilot 的 Python 适配器连接 PostgreSQL 或 MySQL 时，在执行节点安装可选数据依赖 `python -m pip install ".[data]"`。

本机性能场景可使用 PATH 中的 k6。Windows 工作区也可将已校验的官方便携版放到 `.local-tools/k6/k6.exe`。

暂停实验环境时运行 `docker compose -p testpilot-lab -f examples/lab/compose.yaml --profile mysql --profile monitoring --profile ci stop`。下次启动沿用同一工程名和实验密码。
