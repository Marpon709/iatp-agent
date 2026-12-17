# IATP-Agent

面向南京当天出行的 GIS 规划 Agent。通过自然语言调整行程和碳预算，接入原 IATP 后可在交互地图上查看真实路线、活动范围和设施推荐。

**技术栈** · Python · DeepSeek Function Calling · LangGraph · MCP stdio · Pydantic · MapLibre GL JS

## 核心能力

- **多轮自然语言规划** · DeepSeek 提取出行方式、时间窗、停留时长和碳预算，Pydantic 校验参数。修改部分条件时，沿用其他已确认条件。
- **工作流与工具调用** · LangGraph 编排追问、路线查询、活动空间分析和候选复核，通过 MCP 调用工具，展示执行记录和 GIS 异步任务状态。
- **地图交互与设施推荐** · 在 MapLibre 地图上选取起终点，查看路线、活动范围和候选设施。根据路线复核结果、时间窗和碳预算筛选推荐。

![基础 Demo 的自然语言通勤对话与预算比较](assets/public-demo.jpg)

## 三种使用方式

| 使用方式 | 如何开始 | 能体验的功能与边界 |
| --- | --- | --- |
| **只下载仓库** | 按[快速启动](#快速启动)安装依赖并启动，使用 `.env.example` 的默认配置。 | 用离线规则进行固定通勤对话，体验多轮预算继承、五种交通方式比较和 MCP 执行记录。通勤数值来自仓库自建演示数据，无需 API Key 或原 IATP 服务。 |
| **接入 DeepSeek** | 在本地 `.env` 中将 `DEEPSEEK_API_KEY` 设为自己的 DeepSeek API Key，然后重启。 | 在基础 Demo 中体验真实的 DeepSeek 工具调用。通勤数值仍来自演示数据，此配置仅接通模型。 |
| **接入原 IATP（Live GIS）** | 在 `.env` 中将 `IATP_API_URL` 指向可访问的 IATP 桥接服务，见[接入原 IATP 平台](#接入原-iatp-平台)。 | 可选取南京的起终点，计算真实路线和活动空间，查看候选设施并复核推荐。表单可直接提交，使用自然语言发起或更新 GIS 计算还需配置 DeepSeek。 |

原 IATP 平台源码、南京 GIS 数据和桌面计算环境由部署者单独准备，也可以直接连接已有的桥接服务。

## 快速启动

在项目根目录使用 Python 3.11–3.13。此次干净环境验证使用 Windows 和 Python 3.13。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
.\.venv\Scripts\python.exe main.py
```

打开 [本地工作区](http://127.0.0.1:8891/)。macOS/Linux 用 `.venv/bin/python` 和 `cp .env.example .env` 执行对应步骤。应用默认绑定回环地址，端口可通过 `PORT` 修改。

`.env.example` 默认启用 LangGraph 和 MCP，固定通勤的数据源由 `IATP_MODE=demo/live` 决定。使用 Demo 时，可通过 `IATP_MAP_DATA_DIR` 加载有权本地使用的原 IATP 预计算通勤指标、路线折线和活动空间样例。

在线底图需要网络连接。未配置本机样例、在线底图也不可用时，基础对话与比较表仍可运行。上图使用独立 Demo 的自建指标和本机 OSM 底图。

## 完整示例

**无外部依赖的示例。** 输入「我今天想坐地铁上下班，希望全天碳排放控制在 500 克以内」。内置演示指标中，地铁为 540 克，程序推荐达标且用时最短的公交，往返 14 分钟、460 克。追问「换成公交呢？」时继续使用 500 克预算。以上数值是自建演示数据。

**真实空间规划示例。** 接通原 IATP 后，在地图选定南京的两个公开地点。输入「下午 5 点步行出发，晚上 7 点前到达，途中想去超市停留 30 分钟」。等待真实活动空间任务结束，查看面状范围及设施点。追问「如果购物 50 分钟呢？」会沿用地点、方式、时间窗和设施类别，重新计算并更新地图。最后设置本段碳预算，点击「复核并推荐」查看最多两处候选的路线核验结果。

真实空间与路线复核的观测结果见 [技术验证记录](docs/VALIDATION.md)。含上游路线输出的实拍图在明确获得公开许可后再加入仓库。

## 架构

```mermaid
flowchart LR
    Browser["浏览器 / MapLibre"] --> HTTP["Python HTTP 服务"]
    HTTP --> Graph["LangGraph"]
    Graph <-->|"工具定义、参数、结果摘要"| Model["DeepSeek"]
    Graph --> Client["MCP Client"]
    Client -->|"stdio"| Server["FastMCP Server"]
    Server --> Demo["自建指标或本机样例"]
    Server --> Bridge["原 IATP HTTP 桥接"]
    Bridge --> Engine["Flask GIS / 南京数据"]
    HTTP -->|"任务状态、结果、GeoJSON"| Browser
```

```mermaid
flowchart TD
    Start([开始]) --> Parse["解析本轮参数并合并已确认条件"]
    Parse --> Check["校验地点、时间及约束"]
    Check -->|"缺参数"| Ask["追问缺少的字段"]
    Check -->|"直达"| Route["查询直达路线"]
    Check -->|"空间分析或推荐"| Space["提交 IATP 活动空间任务并轮询"]
    Space -->|"复核模式且得到结果"| Review["最多复核两处设施"]
    Space -->|"分析或失败"| Report["汇总确定性结果"]
    Route --> Report
    Review --> Report
    Report --> Explain["向模型回传当轮决策摘要"]
    Ask --> End([结束])
    Explain --> End
```

Python 管理 HTTP、参数和约束。LangGraph 明确表达分流和终态，MCP 将模型工作流与 IATP 服务解耦，Pydantic 统一约束结构化字段。前端使用原生 JavaScript 与 MapLibre。完整 GeoJSON 直接给浏览器，LLM 使用短状态和决策摘要。详见 [架构与数据流](docs/ARCHITECTURE.md)。

## MCP 工具

| 工具 | 用途 |
| --- | --- |
| `route` | 固定通勤方式查询 |
| `budget` | 比较碳排估算与用户预算 |
| `history` | 读取固定通勤相关计算历史 |
| `activity_space` | 提交真实活动空间任务 |
| `job_status` | 获取 IATP 任务状态与结果 |
| `plan_chain` | 规划两点直达或途经一处设施的路线 |

直接运行 `python server.py` 可启动 MCP stdio Server。运行 `python -m unittest -v test_agent.GraphMcp` 可验证真实的工具发现与调用。

## 接入原 IATP 平台

已有 IATP 桥接服务时设置 `IATP_API_URL`。也可在 Windows 将 `IATP_SOURCE_ROOT` 指向 [IATP Platform](https://github.com/Marpon709/iatp-platform) 源码、`IATP_DESKTOP_ROOT` 指向有权使用的南京桌面计算包，安装 `runtime-requirements.txt` 后运行 `python iatp_runtime.py`。保持该终端运行，再启动 Agent。桥接默认端口为 8890。路线规划所需的高德或天地图配置由本机 GIS 进程读取。

`IATP_MAP_DATA_DIR` 可另设为原平台的 `editable-app/web/data` 目录。读取的可选文件包括底图用的 `roads.geojson`、`water.geojson`、`landcover.geojson`，以及 `precomputed-chains.json` 与 `activity-space-demo.json`。真实 GIS 引擎、南京数据和地图凭证由部署者单独提供。

## 验证与限制

运行 `python -m unittest -v` 复现自动化检查。实测场景、外部服务与替身测试的边界见 [技术验证记录](docs/VALIDATION.md)。

真实规划范围限南京、当天、两处地点和一个额外活动。路线时间与碳排是模型估算，设施复核最多两处，不能据此推断全局最优。外部供应商回退会标注，计算缓存也单独显示。空间计算及模型请求耗时取决于本机与上游服务。

## 数据与许可

- `sample.json` 为本项目自建演示指标。原 IATP 的研究数据、预计算几何、桌面环境、数据库和地图凭证保持外部加载。本项目未确认原预计算数据的再分发授权。
- 浏览器截图保留地图署名。底图数据来自 [OpenStreetMap 贡献者，ODbL](https://www.openstreetmap.org/copyright)，在线底图使用 [OpenFreeMap](https://openfreemap.org/quick_start/)。地图供应商路线输出的公开展示应遵守对应服务协议。 [高德开放平台服务协议](https://lbs.amap.com/pages/terms)
- 随附 MapLibre GL JS 的版权和第三方许可见 [MapLibre 许可](static/vendor/LICENSE-maplibre.txt)。本仓库暂无单独声明的项目级开源许可证。
