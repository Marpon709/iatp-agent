# IATP-Agent 架构

```mermaid
flowchart LR
    UI["浏览器 · 对话、坐标、MapLibre"] -->|JSON| HTTP["main.py"]
    HTTP -->|POST /chat| Demo["固定通勤工作流"]
    HTTP -->|POST /spatial| Jobs["Agent 短期任务状态"]
    Jobs --> Graph["空间规划 LangGraph"]
    Demo --> Planner["planner.py"]
    Graph --> Planner
    Planner <-->|"tool_calls / tool result"| DS["DeepSeek"]
    Demo --> MCP["MCP stdio"]
    Graph --> MCP
    MCP --> Tools["business.py"]
    Tools --> Sample["固定场景汇总"]
    Tools --> Bridge["原 IATP HTTP 桥接"]
    Bridge --> GIS["原 Flask GIS 引擎与南京数据"]
    UI -->|GET /spatial/jobs/id| Jobs
    Jobs -->|"结果、MCP 轨迹、地图几何"| UI
```

## 空间规划图

```mermaid
flowchart TD
    Start --> Parse["parse · Pydantic 字段更新"]
    Parse -->|已识别| Check["check · 位置、时间及缺失项"]
    Parse -->|模型错误或超范围| Stop
    Check -->|参数不足| Stop
    Check -->|直达| Direct["direct · 路线与约束"]
    Check -->|分析或推荐| Compute["calculate · 提交桥接任务并轮询"]
    Compute -->|复核模式且取得结果| Review["review · 最多两个候选"]
    Compute -->|只分析或计算失败| Report
    Review --> Report
    Direct --> Report
    Report --> Explain["explain · 本轮决策摘要"]
    Explain --> Stop
```

固定通勤复用 `workflow.py` 的原条件边。首选方式达标则结束，超预算则逐个比较，最多查询五种方式。空间分支的地点由地图确认，模型只看到已选择与否。每轮模型参数更新时间、设施、停留、方式或预算，程序再用 Pydantic 校验合并值。

## 双层任务与数据流

浏览器得到 Agent jobId，用它读取状态与最终结果。空间工作流通过 MCP 调用 `activity_space` 向桥接提交计算，再调用 `job_status` 查询桥接 jobId。状态来自真实桥接节点，没有估算百分比。浏览器地点或参数变化时递增 revision，忽略旧请求的任何后续响应。旧的上游任务可自然完成，Agent 限制同时运行的任务为两个。

桥接的完整结果含路线坐标、范围面和 POI 点。它经 MCP、任务结果和本机 HTTP 送到 MapLibre。模型解读请求只收到当轮决策依据与必要摘要。直达或设施复核调用 `plan_chain` 和 `budget`，同一空档最多两个设施，优先挑选几何距离代理较近者，再按实际线路时长、停留和碳预算筛选。直线或方式回退不进入已验证推荐。

`iatp_runtime.py` 用桌面包 Python 启动原 Flask，用 Agent 虚拟环境启动原桥接的本机副本。它将可写缓存和历史数据放在独立目录，原 GIS 数据保持原位。Demo 的样例、实时活动空间、缓存结果、路线回退有各自的前端来源字段。
