# 企业差旅费用智能审计Agent

> 🚀 基于 LangGraph + MCP 的企业级差旅审计系统，集成多工具调度、MCP 服务、RAG 知识库和外勤行程核验等能力

<p align="center">
  <a href="#功能特性">功能特性</a> •
  <a href="#技术栈">技术栈</a> •
  <a href="#快速开始">快速开始</a> •
  <a href="#外勤核验流程">外勤核验流程</a> •
  <a href="#API文档">API 文档</a>
</p>

---

## ✨ 功能特性

### 核心能力
- **🔍 多工具调度**: 集成网页搜索、高德地图（地理编码 + 路线规划）、文件读写等 12 个工具
- **📋 外勤行程核验**: 四阶段审计流水线（文档解析 → 地理校验 → 异常检测 → 报告生成）
- **🔗 MCP 协议**: 通过 Model Context Protocol 连接高德地图 MCP 服务
- **📚 RAG 知识库**: 基于 ChromaDB 与本地哈希向量的离线检索，不消耗外部 embedding 额度
- **⚡ Skills 技能系统**: 可扩展的 Markdown 技能定义，按需触发
- **💬 流式对话**: SSE (Server-Sent Events) 实时推送 Agent 思考与工具调用过程
- **实时流程画布**: 真实展示路由、LangGraph 并行分支、反思修复与交付节点，包含当前步骤和实际耗时

### 外勤核验特色
- **上下文语义路由**: 结合最近对话判断完整审查、结果解释、文档问答、普通咨询或先澄清；疑问句不会被当作执行授权
- **审查结果智能解读**: 围绕已有报告解释风险原因、证据和处置建议，不重复执行解析、地图与报告生成
- **自动化解析**: 支持 Word/Excel/CSV/Text 多种格式的外勤报告
- **地理编码**: 本地 LRU → 高德 REST → 高德 MCP 的可追溯降级链
- **里程校验**: 申报里程与真实路线自动比对
- **异常检测**: 历史、确定性规则、LLM 批量复核三路并行并去重融合
- **历史分析**: 基于员工历史出行模式的智能判断
- **专业报告**: 确定性报告生成，并通过反思节点复核/修复后落盘

---

## 🛠️ 技术栈

| 分类 | 技术 | 说明 |
|------|------|------|
| Web 框架 | Flask + Flask-CORS | 轻量级后端服务 |
| LLM | MiniMax | 复用 `ai-logistics-agent-demo` 的 OpenAI 兼容配置 |
| Agent 框架 | LangChain + LangGraph | 智能体编排与状态管理 |
| 向量数据库 | ChromaDB + 本地哈希向量 | 离线 RAG 检索，不调用第三方 embedding API |
| MCP 协议 | langchain-mcp-adapters | 高德地图服务集成 |
| 文档解析 | python-docx + openpyxl + PyMuPDF + RapidOCR | Word、Excel、PDF、图片、PPT 与文本报告处理 |
| 前端 | 原生 HTML/CSS/JS | 简洁的流式交互界面 |

---

## 🚀 快速开始

### 环境要求

- Python 3.10+
- pip 22.0+

### 安装步骤

```bash
# 1. 克隆项目
git clone <your-repo-url>
cd Enterprise-Field-Inspection-Agent

# 2. 配置环境变量
cp .env.example .env
# 默认从 D:\ai-logistics-agent-demo\.env 读取 MiniMax 配置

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
| `MODEL_ENV_FILE` | ✅ 是 | MiniMax 共享配置文件路径 | 本地配置 |
| `MINIMAX_API_KEY` | 条件必填 | 共享文件未提供时直接配置 | [MiniMax 开放平台](https://platform.minimaxi.com/) |
| `AMAP_API_KEY` | ✅ 是 | 高德地图 API | [高德开放平台](https://lbs.amap.com/) |
| `BOCHA_API_KEY` | ❌ 否 | Bocha 网页搜索 API | [Bocha API](https://api.bochaai.com/) |

> **说明**：
> - MiniMax 配置：对话与智能核验必需，默认复用 `D:\ai-logistics-agent-demo\.env`
> - `AMAP_API_KEY`：外勤核验核心功能必需（地理编码、路线规划、里程校验）
> - `BOCHA_API_KEY`：仅用于网络搜索，本地知识库优先
> - RAG embedding 完全在本地计算，无需配置任何 embedding API Key

### 配置示例
```env
# MiniMax 共享配置 - 必填
MODEL_ENV_FILE=D:\ai-logistics-agent-demo\.env
MODEL_PROVIDER=minimax
MAX_TOKENS=2048
TIMEOUT=120
TEMPERATURE=0

# Bocha Web Search API - 可选
BOCHA_API_KEY=sk-your-bocha-api-key-here

# 高德地图 API - 外勤核验必填
AMAP_API_KEY=your-amap-api-key-here
```

---

## 📋 外勤核验流程

### 四阶段审计流水线与反思闭环

```
┌─────────────────────────────────────────────────────────┐
│  1. 文档解析                                             │
│     - 解析 Word/Excel/CSV/Text 文档                      │
│     - 提取结构化行程记录（员工、日期、路线、里程等）    │
└────────────────────┬────────────────────────────────────┘
                     │
                     ▼
┌─────────────────────────────────────────────────────────┐
│  2. 地理校验                                             │
│     - 地址标准化（高德地图 API）                          │
│     - 坐标转换与经纬度计算                                │
│     - 规划路线并获取真实里程                              │
└────────────────────┬────────────────────────────────────┘
                     │
                     ▼
┌─────────────────────────────────────────────────────────┐
│  3. 异常检测                                             │
│     - 里程偏差分析（绿色/黄色/红色阈值）                  │
│     - 时间冲突检测（同一天重叠行程）                      │
│     - 历史模式对比（常规地点判定）                        │
└────────────────────┬────────────────────────────────────┘
                     │
                     ▼
┌─────────────────────────────────────────────────────────┐
│  4. 报告生成                                             │
│     - 结构化审计报告                                      │
│     - 风险等级评定                                        │
│     - 详细异常说明与建议                                  │
└────────────────────┬────────────────────────────────────┘
                     │
                     ▼
┌─────────────────────────────────────────────────────────┐
│  5. 反思复核                                             │
│     - 记录覆盖与证据边界检查                              │
│     - 失败时确定性重建报告并再次复核                      │
└─────────────────────────────────────────────────────────┘
```

### 企业规则配置

项目内置了通用的企业外勤核验规则（`data/knowledge.md`），包括：

- 里程偏差阈值（绿色≤5%、黄色5%-15%、红色>15%）
- 时间冲突判定（间隔<30分钟）
- 常规地点判定（≥3次历史访问）
- 常用城市间里程参考

企业可根据自身需求修改 `data/knowledge.md` 自定义规则。

---

## 📡 API 文档

### 会话管理

| 接口 | 方法 | 说明 |
|------|------|------|
| `/api/create_session` | POST | 创建新会话 |
| `/api/clear_session` | POST | 清空会话 |

### 聊天

| 接口 | 方法 | 说明 |
|------|------|------|
| `/api/chat` | POST | 普通聊天 |
| `/api/chat/stream` | POST | 流式聊天 (SSE) |

### 信息查询

| 接口 | 方法 | 说明 |
|------|------|------|
| `/api/tools` | GET | 工具列表 |
| `/api/mcp_services` | GET | MCP 服务列表 |
| `/api/skills` | GET | 技能列表 |
| `/api/model_info` | GET | 模型配置 |
| `/api/workflow_graph` | GET | 获取真实流程画布的节点与执行边 |
| `/api/knowledge` | GET | 知识库条目 |
| `/api/knowledge/reindex` | POST | 重建索引 |

### 其他

| 接口 | 方法 | 说明 |
|------|------|------|
| `/api/upload_file` | POST | 文件上传 (≤50MB) |
| `/api/reports/<filename>` | GET | 下载已生成的 Markdown 审计报告 |
| `/api/save_conversation` | POST | 保存对话 |

---

## 📂 项目结构

```
企业外勤核查agent/
├── app.py                  # Flask 主入口
├── config.py               # 配置加载
├── requirements.txt        # Python 依赖
├── .env.example            # 环境变量模板
├── .gitignore              # Git 忽略文件
├── agents/                 # Agent 核心模块
│   ├── model.py            # LLM 初始化
│   ├── chat.py             # 多会话管理器
│   ├── router.py           # 上下文语义路由与安全降级
│   ├── audit_qa.py         # 已有审查结果的解释与追问
│   ├── context_response_service.py # 解释、文档问答和澄清事件服务
│   ├── document_qa.py      # 非审查类文档总结、翻译与问答
│   ├── llm_client.py       # 不依赖工具初始化的基础模型客户端
│   ├── audit_workflow.py   # LangGraph 显式状态审计 DAG
│   ├── audit_service.py    # 同步结果与 SSE 事件适配
│   ├── workflow_view.py    # 流程画布的真实节点和执行边元数据
│   ├── geo.py              # 地理缓存、REST/MCP 降级与限流
│   ├── anomaly.py          # 三路异常检测与融合
│   ├── report.py           # 确定性报告与反思复核
│   ├── history.py          # 结构化历史模式统计
│   ├── evidence.py         # 结论持久化证据门禁
│   ├── tools.py            # 工具定义（12+ 工具）
│   ├── prompt.py           # 系统提示词
│   ├── rag.py              # RAG 知识库（ChromaDB）
│   ├── skills.py           # 技能系统
│   └── mcp_services.py     # MCP 服务注册
├── skills/                 # 技能定义文件 (.md)
│   ├── document-parser.md  # 文档解析技能
│   ├── geo-verifier.md     # 地理校验技能
│   ├── anomaly-detector.md # 异常检测技能
│   └── ...
├── data/                   # 知识库与记忆（示例）
│   ├── knowledge.md        # 企业规则知识库
│   ├── memory.example.md   # 对话记忆模板
│   └── test_trip_report.docx # 测试文档
├── static/                 # 前端静态资源
│   ├── index.html
│   ├── css/style.css
│   └── js/app.js
└── storage/                # 运行时数据（不提交）
    ├── uploads/            # 上传文件
    ├── outputs/            # 输出报告
    └── chromadb/           # 向量数据库
```

---

## 🔧 扩展开发

### 添加新工具

在 `agents/tools.py` 中：

```python
from langchain.tools import tool

@tool
def my_tool(param: str) -> str:
    """工具描述（这会被 Agent 看到）"""
    # 工具实现逻辑
    return "结果"

# 添加到工具列表
TOOLS.append(my_tool)
```

### 添加新技能

在 `skills/` 目录下创建 `.md` 文件，定义触发词和功能说明。示例格式见 `skills/` 目录。

### 添加 MCP 服务

在 `agents/mcp_services.py` 的 `MCP_SERVICES` 列表中添加配置。

---

## 🚀 部署

### 开发环境
```bash
python app.py
```

### 生产环境 (Gunicorn)
```bash
pip install gunicorn
gunicorn --workers=4 --bind=0.0.0.0:5000 app:app
```

### Docker 部署（可选）
建议创建 Dockerfile 实现容器化部署。

---

## ❓ 常见问题

### 启动问题
- **启动失败**: 确认已安装所有依赖 `pip install -r requirements.txt`
- **模块缺失**: Python 版本低于 3.10 会导致部分模块不可用

### API 问题
- **模型调用失败**: 检查 `MODEL_ENV_FILE` 指向的 MiniMax 配置及其额度
- **地理编码失败**: 检查 AMAP_API_KEY 是否正确配置

### 功能问题
- **文件上传失败**: 确认文件类型在白名单内，大小不超过 50MB
- **知识库检索无结果**: 调用 `/api/knowledge/reindex` 重建索引
- **MCP 服务不可用**: 降级到 REST API 模式，不影响核心功能

---

## 📜 License

MIT

---

## 🤝 贡献

欢迎提交 Issue 和 Pull Request！

---

## 🙏 致谢

- [MiniMax 开放平台](https://platform.minimaxi.com/) - 大模型服务
- [高德开放平台](https://lbs.amap.com/) - 地图服务
- [LangChain](https://www.langchain.com/) - Agent 框架
- [ChromaDB](https://www.trychroma.com/) - 向量数据库

