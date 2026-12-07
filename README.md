# 企业差旅费用智能审计 Agent (Enterprise Field Inspection Agent)

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white" alt="Python 3.10+" />
  <img src="https://img.shields.io/badge/LangGraph-DAG%20%2B%20Reflection-1C3C3C" alt="LangGraph" />
  <img src="https://img.shields.io/badge/Flask-SSE%20Streaming-000000?logo=flask&logoColor=white" alt="Flask" />
  <img src="https://img.shields.io/badge/MCP-Amap%20Geo%20Service-009688" alt="MCP" />
  <img src="https://img.shields.io/badge/Tests-56%20Passing-2EA44F" alt="Tests 56 Passing" />
  <img src="https://img.shields.io/badge/License-MIT-blue" alt="MIT License" />
</p>

> 面向企业外勤台账、出差报表与行程文档的智能核验 Agent 系统：集成本地多模态文档解析、高德地理算力（REST + MCP 降级）、LangGraph 显式状态有向无环图（DAG）、ChromaDB 离线 RAG 与反思自修复闭环，支持 SSE 流式输出与前端实时流程画布可视化。

<p align="center">
  <a href="#界面预览">界面预览</a> •
  <a href="#系统架构与执行链路">系统架构</a> •
  <a href="#核心工程亮点">工程亮点</a> •
  <a href="#技术栈">技术栈</a> •
  <a href="#快速开始">快速开始</a> •
  <a href="#自动化测试">自动化测试</a> •
  <a href="#api-文档">API 文档</a>
</p>

---

## 🖥️ 界面预览

系统内置 **控制面板 + 实时工作流画布（Live Workflow Canvas）**，可实时展示请求路由、LangGraph 并行异常检测分支、反思修复节点与真实步骤耗时：

![企业外勤核验智能Agent界面与实时流程画布](design-qa-implementation.png)

---

## 🏗️ 系统架构与执行链路

系统采用 **上下文语义路由 + LangGraph 显式状态工作流（DAG）** 双层架构，将“对话问答/结果解释”与“高成本核验流水线”严格解耦：

```mermaid
flowchart TD
    U["用户输入 / 上传文档 (Word / Excel / CSV / PDF / 图片 / PPTX)"] --> R["上下文语义路由 (agents/router.py)"]
    R -->|"普通咨询"| CHAT["LLM 直接对话"]
    R -->|"已有报告追问"| QA["审查结果解读 (audit_qa.py)"]
    R -->|"摘要 / 翻译问答"| DOC["文档问答服务 (document_qa.py)"]
    R -->|"意图模糊 / 疑问句 / 否定指令"| CLARIFY["安全澄清确认 (不误触发审查)"]
    R -->|"明确授权审查 + 有效文档"| P1["1. 解析并规范化文档 (parse_document)"]

    P1 -->|"无有效记录"| END_FAIL["终止并返回业务提示"]
    P1 -->|"提取结构化行程"| P2["2. 高德地理与里程核验 (8线程并行 · LRU -> REST -> MCP)"]

    P2 --> B1["3a. 历史出行模式检测"]
    P2 --> B2["3b. 确定性规则引擎检测"]
    P2 --> B3["3c. LLM 批量复核检测"]

    B1 --> M["4. 异常去重融合 (merge_anomalies)"]
    B2 --> M
    B3 --> M

    M --> REP["5. 确定性生成审计报告 (report_generation)"]
    REP --> REV["6. 反思复核证据与覆盖率 (review_report)"]
    REV -->|"发现覆盖缺失或越界"| REPAIR["确定性修复报告 (repair_report)"]
    REPAIR --> REV
    REV -->|"复核通过"| OUT["落盘报告 & SSE 交付前端"]
```

---

## ✨ 核心工程亮点

### 1. 上下文语义路由与执行安全门禁 (`agents/router.py`, `agents/output_safety.py`)
- **防误执行机制**：结合最近对话上下文识别完整审查、结果解释、文档问答、普通咨询与澄清模式；包含执行词的疑问句（如“是否需要重新审查？”）、否定指令（“先不要审查”）以及意图模型不可用时，均安全降级为 `clarify`，绝不擅自触发审查任务。
- **追问不重跑**：针对已生成报告的原因追问自动路由至 `audit_qa`，直接依据既有报告与证据链路回答，不重复消耗解析与地图配额。
- **信息安全脱敏**：公共能力接口与回复过滤层自动隐藏内部 `@tool` 函数名、参数结构及服务器绝对路径。

### 2. 多模态文档解析与容错回退 (`agents/document_parser.py`, `agents/trip_document_parser.py`)
- 统一支持 **Word (`.docx`)、Excel (`.xlsx`)、CSV、PDF、图片、PPTX、JSON、TXT**。
- **空文字层智能回退**：带文字层 PDF 直接提取，扫描件/空白文字层 PDF 与图片自动转入 `RapidOCR`；非标准表格结构自动保留文本预览并触发 LLM JSON 回退提取。

### 3. 三级可追溯地理降级链与证据门禁 (`agents/geo.py`, `agents/evidence.py`)
- **可追溯降级链**：地理编码按 **`本地 LRU 缓存 → 高德 REST（含 QPS 限流单次重试） → 高德 MCP`** 顺序执行，兼顾响应速度与高可用性。
- **严防幻觉推断**：未成功取得高德路线证据的记录显式标记为 `unverified`，严禁推算偏差百分比；结论持久化前经证据门禁校验，含未核验地理依据的异常禁止写入长期记忆。

### 4. 三路并行异常检测与反思自修复闭环 (`agents/audit_workflow.py`, `agents/anomaly.py`, `agents/report.py`)
- **三路并行检测**：
  - `history_anomaly_detection`：基于员工历史出行的常访地点（`>= 3` 次）与历史均值统计。
  - `deterministic_anomaly_detection`：里程偏差三级阈值（`<=5%` 绿色、`5%-15%` 黄色、`>15%` 红色）、跨行程时间冲突（间隔 `< 30` 分钟）与单日超长里程检测。
  - `llm_anomaly_detection`：模型批量复核复杂语义异常，并校验未验证结论不得带入报告。
- **反思复核（Reflection Loop）**：`review_report` 节点校验每条记录的覆盖完整性与证据边界，不通过时进入 `repair_report` 确定性重建并再次复核。

### 5. 零成本离线 RAG 与模块化扩展 (`agents/rag.py`, `agents/skills.py`, `agents/tools.py`)
- **离线向量检索**：基于 `ChromaDB + 本地哈希向量` 实现规则知识库（`data/knowledge.md`）与对话记忆检索，无需调用第三方 Embedding API。
- **解耦工具与技能**：内置 **12 个专用 `@tool` 工具**与 **7 个 Markdown Skill**（支持热更新与链路编排），覆盖外勤解析、高德 MCP/REST、RAG 检索、批注输出全链路。

---

## 🛠️ 技术栈

| 分类 | 技术 | 说明 |
|------|------|------|
| Web 后端 | Flask + Flask-CORS | 轻量级服务与 SSE (Server-Sent Events) 流式推送 |
| 前端交互 | 原生 HTML / CSS / JS | 流式对话交互 + LangGraph 实时流程画布 |
| Agent 编排 | LangChain + LangGraph | 显式状态 DAG、并行分支、反思修复闭环 |
| 大模型接入 | DeepSeek / MiniMax | OpenAI 兼容接口（默认 `deepseek-chat`）或 MiniMax |
| 向量检索 | ChromaDB + 本地哈希向量 | 离线 RAG 检索，零外部 Embedding 额度消耗 |
| MCP 协议 | `langchain-mcp-adapters` | 高德地图地理编码与路线规划 MCP 服务集成 |
| 文档解析 | `python-docx` / `openpyxl` / `PyMuPDF` / `RapidOCR` | Word、Excel、PDF、扫描件图片、PPTX 统一解析 |

---

## 🚀 快速开始

### 环境要求

- Python 3.10+
- pip 22.0+

### 安装步骤

```bash
# 1. 克隆项目
git clone https://github.com/Qyff1/Enterprise-Field-Inspection-Agent.git
cd Enterprise-Field-Inspection-Agent

# 2. 配置环境变量
cp .env.example .env
# 默认使用 DeepSeek（OpenAI 兼容接口），填入 API_KEY 与 AMAP_API_KEY 即可

# 3. 初始化对话记忆（可选，使用示例数据）
cp data/memory.example.md data/memory.md

# 4. 安装依赖
pip install -r requirements.txt

# 5. 启动服务
python app.py
```

启动成功后访问：`http://localhost:5000`

---

## 🔑 模型与 API 配置

编辑 `.env` 文件，填入以下密钥：

| 配置 | 必填 | 说明 | 获取地址 |
|------|------|------|----------|
| `MODEL_PROVIDER` | ✅ 是 | `openai-compatible`（默认）或 `minimax` | 本地配置 |
| `API_KEY` | ✅ 是 | DeepSeek API Key | [DeepSeek 开放平台](https://platform.deepseek.com/) |
| `BASE_URL` | ✅ 是 | `https://api.deepseek.com` | 本地配置 |
| `MODEL_NAME` | ✅ 是 | `deepseek-chat` | 本地配置 |
| `AMAP_API_KEY` | ✅ 是 | 高德地图 API | [高德开放平台](https://lbs.amap.com/) |
| `BOCHA_API_KEY` | ❌ 否 | Bocha 网页搜索 API | [Bocha API](https://api.bochaai.com/) |

> **说明**：
> - `MODEL_PROVIDER` 非 `minimax` 时读取 `API_KEY/BASE_URL/MODEL_NAME`，可切换任意 OpenAI 兼容服务。
> - `MODEL_ENV_FILE` 为可选共享配置文件路径，当前项目 `.env` 同名变量优先。
> - RAG Embedding 完全在本地计算，无需配置任何 Embedding API Key。

<details>
<summary>查看 .env 配置示例</summary>

```env
# DeepSeek 模型配置 - 必填
MODEL_PROVIDER=openai-compatible
MODEL_ENV_FILE=
API_KEY=sk-your-deepseek-api-key-here
BASE_URL=https://api.deepseek.com
MODEL_NAME=deepseek-chat
MAX_TOKENS=4096
TIMEOUT=60
TEMPERATURE=0

# Bocha Web Search API - 可选
BOCHA_API_KEY=sk-your-bocha-api-key-here

# 高德地图 API - 外勤核验必填
AMAP_API_KEY=your-amap-api-key-here
```

</details>

---

## 🧪 自动化测试

项目内置 **56 项 `unittest` 自动化测试**，覆盖工作流路由、降级门禁、三路异常融合、反思自修复、多格式解析（含 OCR 回退）及输出脱敏安全校验：

```bash
python -m unittest discover -s tests -v
```

| 测试文件 | 覆盖范围 |
|---|---|
| `tests/test_audit_workflow.py` | 语义路由授权与安全降级、地理 REST/MCP 降级与限流重试、三路并行 SSE 事件、反思修复闭环 |
| `tests/test_core.py` | 历史统计精确匹配、本地哈希 RAG 检索、MiniMax/通用密钥隔离、未核验结论持久化门禁 |
| `tests/test_document_parser.py` | PDF 文字层 vs OCR 回退、损坏 Word 安全报错、GB18030 CSV、多 Sheet Excel、PPTX/JSON 解析 |
| `tests/test_output_safety.py` | 工具调用标记脱敏、服务器绝对路径替换、正常代码块保留 |

实测结果：`Ran 56 tests in ~3.0s — OK`；单次 30 条混合外勤行程报表端到端核验可在 30 秒内完成并输出分级风险与证据链报告。

---

## 📡 API 文档

### 会话与对话

| 接口 | 方法 | 说明 |
|------|------|------|
| `/api/create_session` | POST | 创建新会话 |
| `/api/clear_session` | POST | 清空会话 |
| `/api/chat` | POST | 普通聊天 |
| `/api/chat/stream` | POST | 流式聊天与工作流节点状态推送 (SSE) |

### 能力、图谱与知识库

| 接口 | 方法 | 说明 |
|------|------|------|
| `/api/tools` | GET | 业务能力列表 |
| `/api/mcp_services` | GET | MCP 服务列表 |
| `/api/skills` | GET | 技能列表 |
| `/api/model_info` | GET | 运行状态与配置摘要 |
| `/api/workflow_graph` | GET | 获取实时流程画布的节点与执行边 |
| `/api/knowledge` | GET | 知识库条目 |
| `/api/knowledge/reindex` | POST | 重建本地向量索引 |

### 文件与报告

| 接口 | 方法 | 说明 |
|------|------|------|
| `/api/upload_file` | POST | 文件上传（≤50MB） |
| `/api/reports/<filename>` | GET | 下载已生成的 Markdown 审计报告 |
| `/api/save_conversation` | POST | 保存对话 |

---

## 📂 项目结构

```text
Enterprise-Field-Inspection-Agent/
├── app.py                          # Flask 主入口与 SSE 接口
├── config.py                       # 配置与核验阈值加载
├── requirements.txt                # Python 依赖
├── .env.example                    # 环境变量模板
├── agents/                         # Agent 核心模块
│   ├── router.py                   # 上下文语义路由与安全降级
│   ├── audit_workflow.py           # LangGraph 显式状态审计 DAG 与反思闭环
│   ├── audit_service.py            # 同步结果与 SSE 事件适配
│   ├── workflow_view.py            # 前端流程画布真实节点与边元数据
│   ├── geo.py                      # 地理 LRU 缓存、REST/MCP 降级与限流
│   ├── anomaly.py                  # 三路异常检测与去重融合
│   ├── report.py                   # 确定性报告生成与反思复核
│   ├── history.py                  # 历史出行模式统计
│   ├── evidence.py                 # 结论持久化证据门禁
│   ├── output_safety.py            # 内部工具与路径脱敏过滤
│   ├── document_parser.py          # 多格式解析与 RapidOCR 回退
│   ├── trip_document_parser.py     # 行程结构化提取
│   ├── tools.py                    # 12 个 LangChain 专用工具
│   ├── skills.py                   # Skill 加载与热更新
│   ├── rag.py                      # ChromaDB + 本地哈希向量检索
│   └── mcp_services.py             # 高德 MCP 服务注册
├── skills/                         # 7 个 Markdown 技能定义 (.md)
├── tests/                          # 56 项自动化单元测试
├── data/                           # 企业规则知识库与测试样本
├── static/                         # 原生前端界面（实时流程画布 + 对话）
└── storage/                        # 运行时上传、报告与向量库（不提交）
```

---

## 🚀 生产部署

```bash
pip install gunicorn
gunicorn --workers=4 --bind=0.0.0.0:5000 app:app
```

---

## 📜 License

MIT
